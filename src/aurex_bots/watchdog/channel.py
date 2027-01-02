"""Łącze bota ze strażnikiem: bot wysyła puls, a strażnik i właściciel polecenia.

Polecenie może tylko podnieść poziom kill switcha. Zdjęcie blokady nie ma tu nawet formatu,
więc przejęcie tego kanału nie pozwala zwiększyć ryzyka.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Protocol, Self

from pydantic import Field, ValidationError, model_validator

from aurex_bots.core import Initiator, KillSwitchLevel, Severity
from aurex_bots.core.models import DomainModel
from aurex_bots.core.types import Identifier, UtcDatetime
from aurex_bots.ledger import BotLedger
from aurex_bots.risk import KillSwitch

UNREADABLE = "nieczytelne polecenie w kanale"


class Pulse(DomainModel):
    """Znak życia bota z jego własnym obrazem sytuacji."""

    bot_id: Identifier
    sent_at: UtcDatetime
    level: KillSwitchLevel
    #: Zlecenia odrzucone przez giełdę jedno po drugim, licząc od ostatniego przyjętego.
    rejections_in_row: int = Field(default=0, ge=0)
    mismatches: tuple[str, ...] = ()
    #: Bot zatrzymany planowo: brak kolejnych pulsów nie jest awarią.
    stopped: bool = False
    #: Bot wyłączony przez właściciela, ale jego program działa i wysyła pulsy dalej. Ich brak jest
    #: awarią programu, więc ``stopped``, które wyłącza liczenie ciszy, tu nie wystarcza.
    waiting: bool = False


class Command(DomainModel):
    command_id: Identifier
    bot_id: Identifier
    level: KillSwitchLevel
    trigger: str = Field(min_length=1)
    initiator: Initiator = Initiator.WATCHDOG
    issued_at: UtcDatetime

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.level is KillSwitchLevel.NONE:
            msg = "Kanał przyjmuje tylko polecenia blokady, bez jej zdejmowania"
            raise ValueError(msg)
        return self


class Channel(Protocol):
    def send_pulse(self, pulse: Pulse) -> None: ...

    def last_pulse(self, bot_id: str) -> Pulse | None: ...

    def send_command(self, command: Command) -> None:
        """Ponowne wysłanie tego samego polecenia niczego nie zmienia."""
        ...

    def commands(self, bot_id: str) -> tuple[Command, ...]:
        """Czytelne polecenia, od najstarszego."""
        ...

    def unreadable(self, bot_id: str) -> tuple[int, ...]:
        """Numery wpisów, których nie da się odczytać. Każdy z nich też był blokadą."""
        ...


class SqliteChannel:
    """Wspólny plik dla procesów na jednym komputerze. Na dwa serwery potrzeba sieci."""

    def __init__(self, path: str | Path, *, timeout_s: float = 5.0) -> None:
        """``timeout_s``: jak długo czekać, gdy plik zajmuje inny program."""
        self._db = sqlite3.connect(str(path), isolation_level=None, timeout=timeout_s)
        self._db.executescript(
            """
            CREATE TABLE IF NOT EXISTS pulses (bot_id TEXT PRIMARY KEY, body TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS commands (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                command_id TEXT NOT NULL UNIQUE,
                bot_id TEXT NOT NULL,
                body TEXT NOT NULL
            );
            """
        )

    def close(self) -> None:
        self._db.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def send_pulse(self, pulse: Pulse) -> None:
        self._db.execute(
            """INSERT INTO pulses VALUES (?, ?)
            ON CONFLICT (bot_id) DO UPDATE SET body = excluded.body""",
            [pulse.bot_id, pulse.model_dump_json()],
        )

    def last_pulse(self, bot_id: str) -> Pulse | None:
        """Nieczytelny puls to brak pulsu: strażnik potraktuje go jak ciszę."""
        row = self._db.execute("SELECT body FROM pulses WHERE bot_id = ?", [bot_id]).fetchone()
        if row is None:
            return None
        try:
            return Pulse.model_validate_json(row[0])
        except ValidationError:
            return None

    def send_command(self, command: Command) -> None:
        self._db.execute(
            """INSERT INTO commands (command_id, bot_id, body) VALUES (?, ?, ?)
            ON CONFLICT (command_id) DO NOTHING""",
            [command.command_id, command.bot_id, command.model_dump_json()],
        )

    def commands(self, bot_id: str) -> tuple[Command, ...]:
        return tuple(c for _, c in self._entries(bot_id) if c is not None)

    def unreadable(self, bot_id: str) -> tuple[int, ...]:
        return tuple(seq for seq, c in self._entries(bot_id) if c is None)

    def _entries(self, bot_id: str) -> list[tuple[int, Command | None]]:
        rows = self._db.execute(
            "SELECT seq, body FROM commands WHERE bot_id = ? ORDER BY seq", [bot_id]
        )
        found: list[tuple[int, Command | None]] = []
        for seq, body in rows:
            try:
                found.append((int(seq), Command.model_validate_json(body)))
            except ValidationError:
                found.append((int(seq), None))
        return found


def obey(channel: Channel, bot_id: str, kill_switch: KillSwitch, journal: BotLedger) -> None:
    """Wykonuje nowe polecenia blokady, każde raz, także po restarcie bota.

    Kanał przenosi tylko blokady, więc wpis, którego nie da się odczytać, wstrzymuje bota.
    """
    for number in new_unreadable(channel, bot_id, journal):
        kill_switch.pause_bot(bot_id, trigger=UNREADABLE, initiator=Initiator.RISK_ENGINE)
        note_unreadable(journal, number)
    for command in channel.commands(bot_id):
        if journal.has_command(command.command_id):
            continue
        if command.level is KillSwitchLevel.PAUSE_BOT:
            kill_switch.pause_bot(bot_id, trigger=command.trigger, initiator=command.initiator)
        elif command.level > kill_switch.account_level:
            kill_switch.engage_account(
                command.level, trigger=command.trigger, initiator=command.initiator
            )
        journal.record_command(
            command.command_id, command.issued_at, command.model_dump(mode="json")
        )


def new_unreadable(channel: Channel, bot_id: str, journal: BotLedger) -> list[int]:
    """Nieczytelne wpisy, których ten program jeszcze nie zgłosił."""
    return [n for n in channel.unreadable(bot_id) if not journal.has_command(f"unreadable-{n}")]


def note_unreadable(journal: BotLedger, number: int) -> None:
    """Jeden alarm na wpis; ślad w dzienniku pilnuje, żeby nie wracał po restarcie."""
    journal.record_alert("nieczytelne polecenie", Severity.ERROR, f"{UNREADABLE}, wpis {number}")
    journal.record_command(f"unreadable-{number}", journal.now(), {"unreadable": number})


def send_blocks(channel: Channel, bot_id: str, kill_switch: KillSwitch) -> None:
    """Wysyła botowi blokady strażnika, także te, których poprzedni proces nie zdążył wysłać."""
    for event in kill_switch.events:
        if event.level >= KillSwitchLevel.PAUSE_ACCOUNT and not event.reauthenticated:
            channel.send_command(
                Command(
                    command_id=event.event_id,
                    bot_id=bot_id,
                    level=event.level,
                    trigger=event.trigger,
                    initiator=event.initiator,
                    issued_at=event.occurred_at,
                )
            )


__all__ = [
    "UNREADABLE",
    "Channel",
    "Command",
    "Pulse",
    "SqliteChannel",
    "new_unreadable",
    "note_unreadable",
    "obey",
    "send_blocks",
]
