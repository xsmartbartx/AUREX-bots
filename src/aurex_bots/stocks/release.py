"""Zdjęcie trwałej blokady z dziennika bota i z dziennika jego strażnika.

Kanał poleceń przenosi tylko blokady, więc zdjąć jej przez niego nie można. Robi to osobny
program, wprost w dziennikach i tylko wtedy, gdy bot i strażnik nie działają. Najpierw wykonuje
zaległe polecenia blokady: inaczej bot po starcie znalazłby stare polecenie i znów się zatrzymał.

Blokada po spadku od szczytu wymaga jeszcze nowego szczytu. Bez niego ``risk`` zatrzymałby bota
przy pierwszej cenie, bo spadek dalej przekracza limit.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Self

from aurex_bots.core import Clock, ConfigurationError, Initiator, KillSwitchEvent, KillSwitchLevel
from aurex_bots.core.money import ZERO
from aurex_bots.ledger import BotLedger, Ledger
from aurex_bots.risk import DRAWDOWN_REASONS, EXPIRY_REASON, KillSwitch
from aurex_bots.stocks.lock import BOT_LOCK, WATCHDOG_LOCK, ProcessLock
from aurex_bots.watchdog import WATCHDOG_DRAWDOWN, SqliteChannel, obey, send_blocks

CHANNEL_FILE = "channel.sqlite"
LEDGER_FILE = "ledger.sqlite"
WATCHDOG_FILE = "watchdog.sqlite"
_HUNDRED = Decimal(100)
_AFTER_DRAWDOWN = DRAWDOWN_REASONS | {WATCHDOG_DRAWDOWN}


@dataclass(frozen=True, slots=True)
class Blockade:
    """Co trzyma bota i ile kapitału ubyło od szczytu."""

    #: Blokady bez terminu, od najstarszej, bez powtórzeń z dziennika strażnika.
    events: tuple[KillSwitchEvent, ...]
    equity: Decimal
    peak: Decimal
    drawdown_pct: Decimal
    #: Spadek przekracza limit, więc zdjęcie blokady musi ustawić nowy szczyt.
    needs_new_peak: bool

    @property
    def after_drawdown(self) -> bool:
        """Czy zdjęcie blokady wymaga osobnej zgody na spadek."""
        return self.needs_new_peak or any(e.trigger in _AFTER_DRAWDOWN for e in self.events)

    @property
    def flattens(self) -> bool:
        return any(e.level is KillSwitchLevel.FLATTEN for e in self.events)


class _Side:
    """Dziennik jednego programu i jego kill switch."""

    def __init__(self, path: Path, bot_id: str, clock: Clock) -> None:
        self.ledger = Ledger(path, clock)
        self.journal = BotLedger(self.ledger, bot_id, clock)
        self.switch = KillSwitch.restore(
            self.journal.kill_switch_events(), clock, on_event=self.journal.record_kill_switch
        )

    def lasting(self) -> list[KillSwitchEvent]:
        """Blokady bez terminu, których nikt jeszcze nie zdjął."""
        active: list[KillSwitchEvent] = []
        for event in self.switch.events:
            if event.reauthenticated:
                active = [e for e in active if e.bot_id != event.bot_id or e.level <= event.level]
            elif event.expires_at is None and event.trigger != EXPIRY_REASON:
                active.append(event)
        return active


class BotRelease:
    """Dostęp do dzienników zatrzymanego bota. Drugi proces nie może ich w tym czasie otworzyć."""

    def __init__(self, directory: Path, bot_id: str, clock: Clock) -> None:
        if not (directory / LEDGER_FILE).is_file():
            msg = f"Bot {bot_id} nie był jeszcze uruchamiany w {directory}"
            raise ConfigurationError(msg)
        self._bot_id = bot_id
        self._locks: list[ProcessLock] = []
        self._sides: list[_Side] = []
        try:
            for name, program in ((BOT_LOCK, "bota"), (WATCHDOG_LOCK, "strażnika bota")):
                busy = f"Najpierw zatrzymaj {program} {bot_id}"
                self._locks.append(ProcessLock(directory / name, busy=busy))
            files = [LEDGER_FILE]
            if (directory / WATCHDOG_FILE).is_file():
                files.append(WATCHDOG_FILE)
            self._sides += [_Side(directory / name, bot_id, clock) for name in files]
            with SqliteChannel(directory / CHANNEL_FILE) as channel:
                self._catch_up(channel)
        except BaseException:
            self.close()
            raise

    def _catch_up(self, channel: SqliteChannel) -> None:
        bot, *watchdog = self._sides
        for side in watchdog:
            obey(channel, self._bot_id, side.switch, side.journal)
            send_blocks(channel, self._bot_id, side.switch)
            # Drugi raz, żeby strażnik uznał za wykonane także to, co przed chwilą wysłał.
            obey(channel, self._bot_id, side.switch, side.journal)
        obey(channel, self._bot_id, bot.switch, bot.journal)

    def blockade(self, equity: Decimal, *, max_drawdown_pct: Decimal) -> Blockade | None:
        """``None``, gdy nic nie trzyma bota na stałe. Pauza dzienna mija sama i się nie liczy."""
        found: dict[tuple[KillSwitchLevel, str], KillSwitchEvent] = {}
        for event in sorted(
            (e for side in self._sides for e in side.lasting()), key=lambda e: e.occurred_at
        ):
            found.setdefault((event.level, event.trigger), event)
        if not found:
            return None
        baselines = [b for side in self._sides if (b := side.journal.baseline()) is not None]
        peak = max((b.peak for b in baselines), default=equity)
        drawdown = max(ZERO, (peak - equity) / peak * _HUNDRED) if peak > ZERO else ZERO
        return Blockade(
            events=tuple(found.values()),
            equity=equity,
            peak=peak,
            drawdown_pct=drawdown,
            needs_new_peak=drawdown >= max_drawdown_pct,
        )

    def release(self, blockade: Blockade, *, reason: str) -> None:
        """Zdejmuje blokady w obu dziennikach; każde zdjęcie jest w nich osobnym zdarzeniem.

        Najpierw szczyt, potem blokada: po awarii w środku bot zostaje zatrzymany.
        """
        for side in self._sides:
            baseline = side.journal.baseline()
            if blockade.needs_new_peak and baseline is not None:
                side.journal.save_baseline(baseline.day, baseline.day_start_equity, blockade.equity)
            scopes = {e.bot_id for e in side.lasting()}
            if None in scopes:
                side.switch.release_account(
                    KillSwitchLevel.NONE,
                    initiator=Initiator.USER_CONSOLE,
                    reauthenticated=True,
                    reason=reason,
                )
            if self._bot_id in scopes:
                side.switch.resume_bot(
                    self._bot_id,
                    initiator=Initiator.USER_CONSOLE,
                    reauthenticated=True,
                    reason=reason,
                )

    def close(self) -> None:
        for side in self._sides:
            side.ledger.close()
        for lock in self._locks:
            lock.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


__all__ = ["CHANNEL_FILE", "LEDGER_FILE", "WATCHDOG_FILE", "Blockade", "BotRelease"]
