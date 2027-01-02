"""Strażnik jednego bota: niezależny od niego pomiar i ostatnia linia obrony.

Strażnik nie ufa botowi. Kapitał, pozycję i stop-lossy czyta sam z giełdy, cenę bierze z
własnego strumienia, a ciszę mierzy własnym zegarem. Od bota przyjmuje tylko puls.

Reakcja ma dwa etapy. Najpierw strażnik podnosi poziom kill switcha i wysyła polecenie
botowi. Jeśli bot nie żyje albo nie wykonał zamknięcia na czas, strażnik sam anuluje
zlecenia i zamyka pozycję. Blokada zostaje, dopóki nie zdejmie jej właściciel.

Pełny dysk strażnika nie zatrzymuje: najpierw działa, a nieudany zapis zgłasza i ponawia.
"""

from __future__ import annotations

import sqlite3
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

from pydantic import Field

from aurex_bots.core import (
    Clock,
    Initiator,
    Instrument,
    KillSwitchEvent,
    KillSwitchLevel,
    Quote,
    Severity,
)
from aurex_bots.core.config import load_yaml
from aurex_bots.core.models import DomainModel
from aurex_bots.core.money import ZERO
from aurex_bots.core.types import PositiveAmount
from aurex_bots.ledger import BufferedBotLedger
from aurex_bots.risk import KillSwitch
from aurex_bots.watchdog.channel import (
    UNREADABLE,
    Channel,
    Command,
    Pulse,
    new_unreadable,
    note_unreadable,
    send_blocks,
)
from aurex_bots.watchdog.guard import (
    AccountCloser,
    AccountGuard,
    AccountView,
    GuardUnavailableError,
)

_HUNDRED = Decimal(100)
WATCHDOG_DRAWDOWN = "obsunięcie konta ponad próg strażnika"


class WatchdogLimits(DomainModel):
    """Progi strażnika. Limity strat są luźniejsze niż w polityce ryzyka: strażnik wkracza
    dopiero wtedy, gdy własne limity bota nie zadziałały."""

    #: Cisza, po której konto jest wstrzymane.
    pulse_timeout_seconds: int = Field(ge=10)
    #: Cisza, po której strażnik zamyka pozycję, choć chroni ją stop-loss.
    takeover_seconds: int = Field(ge=10)
    #: Tyle pozycja może być bez pełnego stop-lossa.
    unprotected_seconds: int = Field(ge=10)
    #: Tyle ma żywy bot na zamknięcie pozycji, zanim zrobi to strażnik.
    compliance_seconds: int = Field(ge=10)
    #: Tyle ma bot na potwierdzenie w pulsie, że zamyka; potem strażnik nie czeka na resztę
    #: ``compliance_seconds``. ``None``: strażnik czeka zawsze tyle samo.
    acknowledge_seconds: int | None = Field(default=None, ge=10)
    #: Co tyle strażnik ponawia niewykonane zamknięcie.
    close_retry_seconds: int = Field(ge=5)
    max_rejections_in_row: int = Field(ge=1)
    max_exposure_pct: PositiveAmount
    max_daily_loss_pct: PositiveAmount
    max_drawdown_pct: PositiveAmount


class WatchdogConfig(WatchdogLimits):
    """Progi strażnika, który sam wycenia pozycję z własnego strumienia cen."""

    max_quote_age_seconds: int = Field(ge=1)


def load_watchdog_config(path: Path) -> WatchdogConfig:
    return WatchdogConfig.model_validate(load_yaml(path, what="strażnika"))


@dataclass(frozen=True, slots=True)
class Alert:
    severity: Severity
    event: str
    message: str


@dataclass(frozen=True, slots=True)
class Situation:
    """To, co strażnik ocenia, niezależnie od giełdy i liczby instrumentów."""

    open_position: bool
    #: Otwarte zlecenia kupna.
    entries: int
    #: Instrumenty z pozycją, której stop-loss nie obejmuje w całości.
    unprotected: frozenset[str]
    #: ``None``, gdy strażnik nie umie teraz wycenić konta.
    equity: Decimal | None
    exposure: Decimal | None


class BaseWatchdog(ABC):
    """Puls, limity, polecenia i awaryjne zamknięcie. Stan konta mierzy klasa pochodna."""

    def __init__(
        self,
        *,
        bot_id: str,
        config: WatchdogLimits,
        guard: AccountCloser,
        channel: Channel,
        journal: BufferedBotLedger,
        clock: Clock,
        alert: Callable[[Alert], None],
    ) -> None:
        """``journal``: własny dziennik strażnika, osobny plik niż dziennik bota."""
        self._bot_id = bot_id
        self._config = config
        self._guard = guard
        self._channel = channel
        self._journal = journal
        self._clock = clock
        self._alert = alert
        self.kill_switch = KillSwitch.restore(
            journal.kill_switch_events(), clock, on_event=journal.record_kill_switch
        )
        #: Ostatni puls i chwila, w której strażnik go zobaczył. Zegar bota się nie liczy.
        self._pulse: Pulse | None = None
        self._heard_at = self._started_at = clock.now()
        self._unprotected_since: dict[str, datetime] = {}
        self._conditions: set[str] = set()

    # --- wejście -------------------------------------------------------------------------

    def silence(self) -> timedelta:
        """Od kiedy bot milczy. Zatrzymany planowo nie milczy."""
        self._listen()
        if self._pulse is not None and self._pulse.stopped:
            return timedelta(0)
        return self._clock.now() - self._heard_at

    def bot_works(self) -> bool:
        """Czy bot jest w stanie wykonać polecenie."""
        return self._pulse is not None and not self._is_silent() and not self.bot_is_off()

    def bot_is_off(self) -> bool:
        """Czy bot nie działa, bo tak chce właściciel."""
        if self._is_silent() or self._pulse is None:
            return False
        return self._pulse.stopped or self._pulse.waiting

    def _is_silent(self) -> bool:
        return self.silence() >= timedelta(seconds=self._config.pulse_timeout_seconds)

    def step(self) -> None:
        """Jeden przebieg kontroli."""
        now = self._clock.now()
        self._listen()
        self._obey()
        situation = self._look(now)
        findings = self._check_bot(situation)
        if situation is not None:
            findings += [*self._check_stops(situation, now), *self._check_losses(situation, now)]
        for level, trigger in sorted(findings, key=lambda f: f[0], reverse=True):
            if level > self.kill_switch.account_level:
                self.kill_switch.engage_account(
                    level, trigger=trigger, initiator=Initiator.WATCHDOG
                )
                self._alert(Alert(Severity.ERROR, "kill_switch", f"{level.name}: {trigger}"))
        if situation is not None:
            self._enforce(situation, now)
        with self._file_trouble("channel_write", "strażnik nie może wysłać blokady botowi"):
            send_blocks(self._channel, self._bot_id, self.kill_switch)
        problem = self._journal.flush()
        self._condition(
            "journal",
            f"strażnik nie może pisać w dzienniku ({problem}), pilnuje konta dalej",
            active=problem is not None,
            ended="zaległe wpisy strażnika są już w dzienniku",
        )

    @contextmanager
    def _file_trouble(self, name: str, message: str) -> Iterator[None]:
        """Kłopot ze wspólnym plikiem to alarm, a nie koniec pracy."""
        try:
            yield
        except (sqlite3.Error, OSError) as exc:
            self._condition(name, f"{message}: {exc}", active=True)
        else:
            self._condition(name, message, active=False)

    def _obey(self) -> None:
        """Przejmuje polecenia właściciela, żeby dopilnować ich także przy martwym bocie.

        Nieczytelny wpis strażnik tylko zgłasza: wstrzymuje się przez niego sam bot.
        """
        with self._file_trouble("channel", "strażnik nie może czytać poleceń i pulsu bota"):
            for number in new_unreadable(self._channel, self._bot_id, self._journal):
                note_unreadable(self._journal, number)
                self._alert(Alert(Severity.ERROR, "channel", f"{UNREADABLE}, wpis {number}"))
            for command in self._channel.commands(self._bot_id):
                if self._journal.has_command(command.command_id):
                    continue
                self._engage(command)
                self._journal.record_command(
                    command.command_id, command.issued_at, command.model_dump(mode="json")
                )

    def _engage(self, command: Command) -> None:
        wanted = command.level
        if wanted >= KillSwitchLevel.PAUSE_ACCOUNT and wanted > self.kill_switch.account_level:
            self.kill_switch.engage_account(
                wanted, trigger=command.trigger, initiator=command.initiator
            )

    # --- kontrole ------------------------------------------------------------------------

    @abstractmethod
    def _measure(self, now: datetime) -> Situation:
        """Stan konta prosto z giełdy; :class:`GuardUnavailableError`, gdy nie odpowiada."""

    def _unprotected_level(self) -> KillSwitchLevel:
        """Reakcja na pozycję, która za długo nie ma stop-lossa."""
        return KillSwitchLevel.FLATTEN

    def _listen(self) -> None:
        try:
            pulse = self._channel.last_pulse(self._bot_id)
        except (sqlite3.Error, OSError):
            return  # bez pulsu liczy się cisza, a kłopot z plikiem zgłasza ``_obey``
        if pulse != self._pulse:
            self._pulse = pulse
            self._heard_at = self._clock.now()

    def _look(self, now: datetime) -> Situation | None:
        try:
            situation = self._measure(now)
        except GuardUnavailableError as exc:
            self._condition("venue", str(exc), active=True)
            return None
        self._condition("venue", "giełda nie odpowiada strażnikowi", active=False)
        return situation

    def _check_bot(self, situation: Situation | None) -> list[tuple[KillSwitchLevel, str]]:
        found = []
        silence = self.silence()
        silent = self._is_silent()
        self._condition("pulse", "brak pulsu bota", active=silent)
        if silent:
            found.append((KillSwitchLevel.PAUSE_ACCOUNT, "brak pulsu bota"))
        exposed = situation is not None and situation.open_position
        if exposed and silence >= timedelta(seconds=self._config.takeover_seconds):
            found.append((KillSwitchLevel.FLATTEN, "bot nie wrócił, a pozycja jest otwarta"))
        rejections = self._pulse.rejections_in_row if self._pulse is not None else 0
        if rejections >= self._config.max_rejections_in_row:
            found.append((KillSwitchLevel.PAUSE_ACCOUNT, "seria zleceń odrzuconych przez giełdę"))
        return found

    def _check_stops(
        self, situation: Situation, now: datetime
    ) -> list[tuple[KillSwitchLevel, str]]:
        """Czas liczy się dla każdej pozycji osobno, bo inaczej sumowałyby się krótkie przerwy."""
        since = self._unprotected_since
        self._unprotected_since = {n: since.get(n, now) for n in situation.unprotected}
        limit = timedelta(seconds=self._config.unprotected_seconds)
        late = sorted(n for n, start in self._unprotected_since.items() if now - start >= limit)
        return [(self._unprotected_level(), self._no_stop(late))] if late else []

    def _no_stop(self, names: Sequence[str]) -> str:  # noqa: ARG002 - nazwy podaje portfel
        return "pozycja bez pełnego stop-lossa"

    def _check_losses(
        self, situation: Situation, now: datetime
    ) -> list[tuple[KillSwitchLevel, str]]:
        equity, exposure = situation.equity, situation.exposure
        if equity is None or exposure is None:
            return []
        day_start, peak = self._baseline(now, equity)
        if equity <= ZERO:
            return [(KillSwitchLevel.FLATTEN, "konto puste")]
        found = []
        if (peak - equity) / peak * _HUNDRED >= self._config.max_drawdown_pct:
            found.append((KillSwitchLevel.FLATTEN, WATCHDOG_DRAWDOWN))
        if (day_start - equity) / day_start * _HUNDRED >= self._config.max_daily_loss_pct:
            found.append((KillSwitchLevel.PAUSE_ACCOUNT, "dzienna strata ponad próg strażnika"))
        if exposure / equity * _HUNDRED >= self._config.max_exposure_pct:
            found.append((KillSwitchLevel.PAUSE_ACCOUNT, "ekspozycja ponad próg strażnika"))
        return found

    def _baseline(self, now: datetime, equity: Decimal) -> tuple[Decimal, Decimal]:
        """Kapitał z początku dnia i szczyt według strażnika, a nie według bota."""
        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
        known = self._journal.baseline()
        if known is not None and known.day == midnight and equity <= known.peak:
            return known.day_start_equity, known.peak
        new_day = known is None or known.day != midnight
        day_start = equity if new_day or known is None else known.day_start_equity
        peak = equity if known is None else max(known.peak, equity)
        self._journal.save_baseline(midnight, day_start, peak)
        return day_start, peak

    # --- działanie -----------------------------------------------------------------------

    def _enforce(self, situation: Situation, now: datetime) -> None:
        level = self.kill_switch.account_level
        if level < KillSwitchLevel.PAUSE_ACCOUNT:
            return
        works = self.bot_works()
        try:
            if level is KillSwitchLevel.PAUSE_ACCOUNT:
                if not works and situation.entries:
                    self._guard.cancel_entries()
                return
            ordered_at = self._flatten_event().occurred_at
            open_position = situation.open_position
            self._condition(
                "position",
                "pozycja czeka na zamknięcie",
                active=open_position,
                ended="pozycja zamknięta",
            )
            if not open_position and not situation.entries:
                return
            waited = now - ordered_at
            if works and waited < timedelta(seconds=self._patience()):
                return
            attempt = waited // timedelta(seconds=self._config.close_retry_seconds)
            self._guard.close_position(f"{self._flatten_event().event_id}:{attempt}")
        except GuardUnavailableError as exc:
            self._condition("venue", str(exc), active=True)

    def _patience(self) -> int:
        """Ile sekund czekać na bota, zanim strażnik sam zamknie pozycje."""
        acknowledged = self._pulse is not None and self._pulse.level is KillSwitchLevel.FLATTEN
        if acknowledged or self._config.acknowledge_seconds is None:
            return self._config.compliance_seconds
        return min(self._config.acknowledge_seconds, self._config.compliance_seconds)

    def _flatten_event(self) -> KillSwitchEvent:
        return next(
            e for e in reversed(self.kill_switch.events) if e.level is KillSwitchLevel.FLATTEN
        )

    def _condition(
        self, name: str, message: str, *, active: bool, ended: str | None = None
    ) -> None:
        """Alarmuje raz na początku i raz na końcu problemu."""
        if active and name not in self._conditions:
            self._conditions.add(name)
            self._report(Severity.WARN, name, message)
        elif not active and name in self._conditions:
            self._conditions.discard(name)
            self._report(Severity.INFO, name, ended or f"koniec: {message}")

    def _report(self, severity: Severity, name: str, message: str) -> None:
        self._journal.record_alert(name, severity, message)
        self._alert(Alert(severity, name, message))


class Watchdog(BaseWatchdog):
    """Strażnik jednego instrumentu; wycenia pozycję z własnego strumienia cen."""

    def __init__(
        self,
        *,
        bot_id: str,
        instrument: Instrument,
        config: WatchdogConfig,
        guard: AccountGuard,
        channel: Channel,
        journal: BufferedBotLedger,
        clock: Clock,
        alert: Callable[[Alert], None],
    ) -> None:
        super().__init__(
            bot_id=bot_id,
            config=config,
            guard=guard,
            channel=channel,
            journal=journal,
            clock=clock,
            alert=alert,
        )
        self._instrument = instrument
        self._account = guard
        self._max_quote_age = timedelta(seconds=config.max_quote_age_seconds)
        self._quote: Quote | None = None
        #: Ostatni odczyt konta z giełdy.
        self.last_view: AccountView | None = None

    def on_quote(self, quote: Quote) -> None:
        if quote.instrument_id == self._instrument.instrument_id:
            self._quote = quote

    def _measure(self, now: datetime) -> Situation:
        view = self._account.view()
        self.last_view = view
        minimum = self._instrument.min_quantity
        uncovered = view.position - view.protected >= minimum
        price = self._price(now)
        warming_up = self._quote is None and now - self._started_at < self._max_quote_age
        missing = price is None and not warming_up
        self._condition("quotes", "strażnik nie ma świeżych cen", active=missing)
        exposure = None if price is None else view.position * price
        return Situation(
            open_position=view.position >= minimum,
            entries=view.entries,
            unprotected=frozenset({self._instrument.instrument_id} if uncovered else ()),
            equity=None if exposure is None else view.cash + exposure,
            exposure=exposure,
        )

    def _price(self, now: datetime) -> Decimal | None:
        if self._quote is None:
            return None
        age = now - self._quote.received_at
        return self._quote.mid if age <= self._max_quote_age else None


__all__ = [
    "WATCHDOG_DRAWDOWN",
    "Alert",
    "BaseWatchdog",
    "Situation",
    "Watchdog",
    "WatchdogConfig",
    "WatchdogLimits",
    "load_watchdog_config",
]
