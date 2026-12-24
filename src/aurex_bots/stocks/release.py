"""Zdjęcie trwałej blokady z dziennika bota i z dziennika jego strażnika.

Kanał poleceń przenosi tylko blokady, więc zdjąć jej przez niego nie można. Robi to osobny
program, wprost w dziennikach i tylko wtedy, gdy bot i strażnik nie działają. Najpierw wykonuje
zaległe polecenia blokady: inaczej bot po starcie znalazłby stare polecenie i znów się zatrzymał.

Blokada po spadku od szczytu wymaga jeszcze nowego szczytu. Bez niego ``risk`` zatrzymałby bota
przy pierwszej cenie, bo spadek dalej przekracza limit.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Self

from aurex_bots.core import Clock, ConfigurationError, Initiator, KillSwitchEvent, KillSwitchLevel
from aurex_bots.core.money import ZERO
from aurex_bots.ledger import Baseline, BotLedger, Ledger
from aurex_bots.risk import DRAWDOWN_REASONS, EXPIRY_REASON, KillSwitch
from aurex_bots.stocks.lock import BOT_LOCK, WATCHDOG_LOCK, ProcessLock
from aurex_bots.watchdog import WATCHDOG_DRAWDOWN, Command, SqliteChannel, obey, send_blocks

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


def lasting_blocks(events: Iterable[KillSwitchEvent]) -> list[KillSwitchEvent]:
    """Blokady bez terminu, których nikt jeszcze nie zdjął."""
    active: list[KillSwitchEvent] = []
    for event in events:
        if event.reauthenticated:
            active = [e for e in active if e.bot_id != event.bot_id or e.level <= event.level]
        elif event.expires_at is None and event.trigger != EXPIRY_REASON:
            active.append(event)
    return active


def last_release(directory: Path, bot_id: str, clock: Clock) -> datetime | None:
    """Kiedy właściciel ostatnio zdecydował o zdjęciu blokady, z dziennika bota albo strażnika."""
    found = []
    for name in (LEDGER_FILE, WATCHDOG_FILE):
        if (directory / name).is_file():
            with Ledger(directory / name, clock) as ledger:
                events = BotLedger(ledger, bot_id, clock).kill_switch_events()
            found += [e.decided_at or e.occurred_at for e in events if e.reauthenticated]
    return max(found, default=None)


def _timed_blocks(events: Iterable[KillSwitchEvent], now: datetime) -> list[KillSwitchEvent]:
    """Trwające pauzy z terminem, np. do końca dnia po limicie strat."""
    return [e for e in events if e.expires_at is not None and e.expires_at > now]


def _drawdown_pct(peak: Decimal, equity: Decimal) -> Decimal:
    return max(ZERO, (peak - equity) / peak * _HUNDRED) if peak > ZERO else ZERO


@dataclass(frozen=True, slots=True)
class Block:
    """Blokada do pokazania: skąd i do kiedy."""

    level: KillSwitchLevel
    trigger: str
    since: datetime
    until: datetime | None = None


@dataclass(frozen=True, slots=True)
class BotMemory:
    """Co bot i strażnik pamiętają na dysku, odczytane bez zatrzymywania ich."""

    blocks: tuple[Block, ...]
    day_start: Decimal
    peak: Decimal
    drawdown_pct: Decimal
    needs_consent: bool


def read_memory(
    directory: Path, bot_id: str, clock: Clock, equity: Decimal, *, max_drawdown_pct: Decimal
) -> BotMemory:
    """Tylko odczyt. Obejmuje też polecenia, których zatrzymany bot jeszcze nie wykonał."""
    now = clock.now()
    blocks: dict[tuple[KillSwitchLevel, str], Block] = {}
    baselines: list[Baseline] = []
    lasting: list[KillSwitchEvent] = []

    def add(level: KillSwitchLevel, trigger: str, since: datetime, until: datetime | None) -> None:
        blocks.setdefault((level, trigger), Block(level, trigger, since, until))

    for name in (LEDGER_FILE, WATCHDOG_FILE):
        if not (directory / name).is_file():
            continue
        with Ledger(directory / name, clock) as ledger:
            journal = BotLedger(ledger, bot_id, clock)
            events = journal.kill_switch_events()
            found = lasting_blocks(events)
            lasting += found
            for event in (*found, *_timed_blocks(events, now)):
                add(event.level, event.trigger, event.occurred_at, event.expires_at)
            if (baseline := journal.baseline()) is not None:
                baselines.append(baseline)
            if name == LEDGER_FILE and (directory / CHANNEL_FILE).is_file():
                with SqliteChannel(directory / CHANNEL_FILE) as channel:
                    for command in channel.commands(bot_id):
                        if not journal.has_command(command.command_id):
                            add(command.level, command.trigger, command.issued_at, None)
    peak = max((b.peak for b in baselines), default=equity)
    drawdown = _drawdown_pct(peak, equity)
    needs_new_peak = bool(lasting) and drawdown >= max_drawdown_pct
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return BotMemory(
        blocks=tuple(sorted(blocks.values(), key=lambda b: b.since)),
        day_start=next((b.day_start_equity for b in baselines if b.day == today), equity),
        peak=max(peak, equity),
        drawdown_pct=drawdown,
        needs_consent=needs_new_peak or any(e.trigger in _AFTER_DRAWDOWN for e in lasting),
    )


class _Side:
    """Dziennik jednego programu i jego kill switch."""

    def __init__(self, path: Path, bot_id: str, clock: Clock) -> None:
        self.ledger = Ledger(path, clock)
        self.journal = BotLedger(self.ledger, bot_id, clock)
        self.switch = KillSwitch.restore(
            self.journal.kill_switch_events(), clock, on_event=self.journal.record_kill_switch
        )

    def lasting(self) -> list[KillSwitchEvent]:
        return lasting_blocks(self.switch.events)


class BotRelease:
    """Dostęp do dzienników zatrzymanego bota. Drugi proces nie może ich w tym czasie otworzyć."""

    def __init__(self, directory: Path, bot_id: str, clock: Clock) -> None:
        if not (directory / LEDGER_FILE).is_file():
            msg = f"Bot {bot_id} nie był jeszcze uruchamiany w {directory}"
            raise ConfigurationError(msg)
        self._bot_id = bot_id
        self._locks: list[ProcessLock] = []
        self._sides: list[_Side] = []
        self._commands: tuple[Command, ...] = ()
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
                self._commands = channel.commands(bot_id)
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
        drawdown = _drawdown_pct(peak, equity)
        return Blockade(
            events=tuple(found.values()),
            equity=equity,
            peak=peak,
            drawdown_pct=drawdown,
            needs_new_peak=drawdown >= max_drawdown_pct,
        )

    def newer_block(self, since: datetime) -> str | None:
        """Powód blokady wysłanej po ``since``, czyli po decyzji o zdjęciu poprzednich.

        Strażnik przesyła botowi także cudze blokady, z własną godziną. Taka kopia starszej blokady
        nie jest nową.
        """
        copies = {e.event_id for side in self._sides for e in side.switch.events}
        older = {(c.level, c.trigger) for c in self._commands if c.issued_at <= since}
        for command in self._commands:
            copy = command.command_id in copies and (command.level, command.trigger) in older
            if command.issued_at > since and not copy:
                return command.trigger
        return None

    def release(self, blockade: Blockade, *, reason: str, decided_at: datetime) -> None:
        """Zdejmuje blokady w obu dziennikach; każde zdjęcie jest w nich osobnym zdarzeniem.

        Najpierw szczyt, potem blokada: po awarii w środku bot zostaje zatrzymany. Prośby
        o blokadę wysłane po ``decided_at`` pozostają ważne.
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
                    decided_at=decided_at,
                )
            if self._bot_id in scopes:
                side.switch.resume_bot(
                    self._bot_id,
                    initiator=Initiator.USER_CONSOLE,
                    reauthenticated=True,
                    reason=reason,
                    decided_at=decided_at,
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


__all__ = [
    "CHANNEL_FILE",
    "LEDGER_FILE",
    "WATCHDOG_FILE",
    "Block",
    "Blockade",
    "BotMemory",
    "BotRelease",
    "last_release",
    "lasting_blocks",
    "read_memory",
]
