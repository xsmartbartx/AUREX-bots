"""Strażnik jednego bota: niezależny od niego pomiar i ostatnia linia obrony.

Strażnik nie ufa botowi. Kapitał, pozycję i stop-lossy czyta sam z giełdy, cenę bierze z
własnego strumienia, a ciszę mierzy własnym zegarem. Od bota przyjmuje tylko puls.

Reakcja ma dwa etapy. Najpierw strażnik podnosi poziom kill switcha i wysyła polecenie
botowi. Jeśli bot nie żyje albo nie wykonał zamknięcia na czas, strażnik sam anuluje
zlecenia i zamyka pozycję. Blokada zostaje, dopóki nie zdejmie jej właściciel.
"""

from __future__ import annotations

from collections.abc import Callable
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
from aurex_bots.ledger import BotLedger
from aurex_bots.risk import KillSwitch
from aurex_bots.watchdog.channel import Channel, Command, Pulse
from aurex_bots.watchdog.guard import AccountGuard, AccountView, GuardUnavailableError

_HUNDRED = Decimal(100)


class WatchdogConfig(DomainModel):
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
    #: Co tyle strażnik ponawia niewykonane zamknięcie.
    close_retry_seconds: int = Field(ge=5)
    max_quote_age_seconds: int = Field(ge=1)
    max_rejections_in_row: int = Field(ge=1)
    max_exposure_pct: PositiveAmount
    max_daily_loss_pct: PositiveAmount
    max_drawdown_pct: PositiveAmount


def load_watchdog_config(path: Path) -> WatchdogConfig:
    return WatchdogConfig.model_validate(load_yaml(path, what="strażnika"))


@dataclass(frozen=True, slots=True)
class Alert:
    severity: Severity
    event: str
    message: str


class Watchdog:
    def __init__(
        self,
        *,
        bot_id: str,
        instrument: Instrument,
        config: WatchdogConfig,
        guard: AccountGuard,
        channel: Channel,
        journal: BotLedger,
        clock: Clock,
        alert: Callable[[Alert], None],
    ) -> None:
        """``journal``: własny dziennik strażnika, osobny plik niż dziennik bota."""
        self._bot_id = bot_id
        self._instrument = instrument
        self._config = config
        self._max_quote_age = timedelta(seconds=config.max_quote_age_seconds)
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
        self._quote: Quote | None = None
        self._unprotected_since: datetime | None = None
        self._conditions: set[str] = set()
        #: Ostatni odczyt konta z giełdy.
        self.last_view: AccountView | None = None

    # --- wejście -------------------------------------------------------------------------

    def on_quote(self, quote: Quote) -> None:
        if quote.instrument_id == self._instrument.instrument_id:
            self._quote = quote

    def silence(self) -> timedelta:
        """Od kiedy bot milczy. Zatrzymany planowo nie milczy."""
        self._listen()
        if self._pulse is not None and self._pulse.stopped:
            return timedelta(0)
        return self._clock.now() - self._heard_at

    def bot_works(self) -> bool:
        """Czy bot jest w stanie wykonać polecenie."""
        silent = self.silence() >= timedelta(seconds=self._config.pulse_timeout_seconds)
        return not silent and self._pulse is not None and not self._pulse.stopped

    def step(self) -> None:
        """Jeden przebieg kontroli; wywoływany co sekundę."""
        now = self._clock.now()
        self._listen()
        self._obey()
        view = self._view()
        findings = [*self._check_bot(view), *self._check_account(view, now)]
        for level, trigger in sorted(findings, key=lambda f: f[0], reverse=True):
            if level > self.kill_switch.account_level:
                self.kill_switch.engage_account(
                    level, trigger=trigger, initiator=Initiator.WATCHDOG
                )
                self._alert(Alert(Severity.ERROR, "kill_switch", f"{level.name}: {trigger}"))
        self._send_commands()
        if view is not None:
            self._enforce(view, now)

    def _obey(self) -> None:
        """Przejmuje polecenia właściciela, żeby dopilnować ich także przy martwym bocie."""
        for command in self._channel.commands(self._bot_id):
            if self._journal.has_command(command.command_id):
                continue
            wanted = command.level
            if wanted >= KillSwitchLevel.PAUSE_ACCOUNT and wanted > self.kill_switch.account_level:
                self.kill_switch.engage_account(
                    command.level, trigger=command.trigger, initiator=command.initiator
                )
            self._journal.record_command(
                command.command_id, command.issued_at, command.model_dump(mode="json")
            )

    # --- kontrole ------------------------------------------------------------------------

    def _listen(self) -> None:
        pulse = self._channel.last_pulse(self._bot_id)
        if pulse != self._pulse:
            self._pulse = pulse
            self._heard_at = self._clock.now()

    def _view(self) -> AccountView | None:
        try:
            view = self._guard.view()
        except GuardUnavailableError as exc:
            self._condition("venue", str(exc), active=True)
            return None
        self.last_view = view
        self._condition("venue", "giełda nie odpowiada strażnikowi", active=False)
        return view

    def _check_bot(self, view: AccountView | None) -> list[tuple[KillSwitchLevel, str]]:
        found = []
        silence = self.silence()
        silent = silence >= timedelta(seconds=self._config.pulse_timeout_seconds)
        self._condition("pulse", "brak pulsu bota", active=silent)
        if silent:
            found.append((KillSwitchLevel.PAUSE_ACCOUNT, "brak pulsu bota"))
        exposed = view is not None and view.position >= self._instrument.min_quantity
        if exposed and silence >= timedelta(seconds=self._config.takeover_seconds):
            found.append((KillSwitchLevel.FLATTEN, "bot nie wrócił, a pozycja jest otwarta"))
        rejections = self._pulse.rejections_in_row if self._pulse is not None else 0
        if rejections >= self._config.max_rejections_in_row:
            found.append((KillSwitchLevel.PAUSE_ACCOUNT, "seria zleceń odrzuconych przez giełdę"))
        return found

    def _check_account(
        self, view: AccountView | None, now: datetime
    ) -> list[tuple[KillSwitchLevel, str]]:
        if view is None:
            return []
        found = []
        if view.position - view.protected < self._instrument.min_quantity:
            self._unprotected_since = None
        elif self._unprotected_since is None:
            self._unprotected_since = now
        elif now - self._unprotected_since >= timedelta(seconds=self._config.unprotected_seconds):
            found.append((KillSwitchLevel.FLATTEN, "pozycja bez pełnego stop-lossa"))

        price = self._price(now)
        warming_up = self._quote is None and now - self._started_at < self._max_quote_age
        missing = price is None and not warming_up
        self._condition("quotes", "strażnik nie ma świeżych cen", active=missing)
        if price is None:
            return found
        exposure = view.position * price
        equity = view.cash + exposure
        day_start, peak = self._baseline(now, equity)
        if equity <= ZERO:
            return [*found, (KillSwitchLevel.FLATTEN, "konto puste")]
        if (peak - equity) / peak * _HUNDRED >= self._config.max_drawdown_pct:
            found.append((KillSwitchLevel.FLATTEN, "obsunięcie konta ponad próg strażnika"))
        if (day_start - equity) / day_start * _HUNDRED >= self._config.max_daily_loss_pct:
            found.append((KillSwitchLevel.PAUSE_ACCOUNT, "dzienna strata ponad próg strażnika"))
        if exposure / equity * _HUNDRED >= self._config.max_exposure_pct:
            found.append((KillSwitchLevel.PAUSE_ACCOUNT, "ekspozycja ponad próg strażnika"))
        return found

    def _price(self, now: datetime) -> Decimal | None:
        if self._quote is None:
            return None
        age = now - self._quote.received_at
        return self._quote.mid if age <= self._max_quote_age else None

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

    def _send_commands(self) -> None:
        """Wysyła też polecenia, których poprzedni proces strażnika nie zdążył wysłać."""
        for event in self.kill_switch.events:
            if event.level >= KillSwitchLevel.PAUSE_ACCOUNT and not event.reauthenticated:
                self._channel.send_command(
                    Command(
                        command_id=event.event_id,
                        bot_id=self._bot_id,
                        level=event.level,
                        trigger=event.trigger,
                        initiator=event.initiator,
                        issued_at=event.occurred_at,
                    )
                )

    def _enforce(self, view: AccountView, now: datetime) -> None:
        level = self.kill_switch.account_level
        if level < KillSwitchLevel.PAUSE_ACCOUNT:
            return
        works = self.bot_works()
        try:
            if level is KillSwitchLevel.PAUSE_ACCOUNT:
                if not works and view.entries:
                    self._guard.cancel_entries()
                return
            ordered_at = self._flatten_event().occurred_at
            open_position = view.position >= self._instrument.min_quantity
            self._condition(
                "position",
                "pozycja czeka na zamknięcie",
                active=open_position,
                ended="pozycja zamknięta",
            )
            if not open_position and not view.entries:
                return
            waited = now - ordered_at
            if works and waited < timedelta(seconds=self._config.compliance_seconds):
                return
            attempt = waited // timedelta(seconds=self._config.close_retry_seconds)
            self._guard.close_position(f"{self._flatten_event().event_id}:{attempt}")
        except GuardUnavailableError as exc:
            self._condition("venue", str(exc), active=True)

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


__all__ = ["Alert", "Watchdog", "WatchdogConfig", "load_watchdog_config"]
