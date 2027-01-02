"""Dziennik audytu konsoli: kto, kiedy i co zrobił. Tylko do dopisywania, z łańcuchem skrótów."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from aurex_bots.core import AurexBotsError, Clock
from aurex_bots.core.types import new_id
from aurex_bots.ledger import EventKind, Ledger

ACTOR = "właściciel"


@dataclass(frozen=True, slots=True)
class AuditEntry:
    at: datetime
    actor: str
    action: str
    detail: str
    request_id: str | None


class AuditLog:
    """Każdy wpis otwiera plik na nowo, bo strony obsługują różne wątki."""

    def __init__(self, path: Path, bot_id: str, clock: Clock) -> None:
        self._path = path
        self._bot_id = bot_id
        self._clock = clock
        self._write_error = self._read_error = ""

    @property
    def trouble(self) -> str:
        """Dlaczego ostatni zapis albo odczyt się nie udał."""
        return self._write_error or self._read_error

    def record(
        self, action: str, detail: str = "", *, actor: str = ACTOR, request_id: str | None = None
    ) -> bool:
        """``False``, gdy wpisu nie udało się zapisać."""
        body = {"actor": actor, "action": action, "detail": detail, "request_id": request_id}
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with Ledger(self._path, self._clock) as ledger:
                ledger.append(
                    EventKind.AUDIT,
                    key=new_id("audit"),
                    bot_id=self._bot_id,
                    occurred_at=self._clock.now(),
                    body=body,
                )
        except (AurexBotsError, sqlite3.Error, OSError) as exc:
            self._write_error = str(exc)
            return False
        self._write_error = ""
        return True

    def entries(self, limit: int) -> list[AuditEntry]:
        """Od najnowszego; pusta lista, gdy pliku nie da się odczytać."""
        self._read_error = ""
        if not self._path.is_file():
            return []
        try:
            with Ledger(self._path, self._clock) as ledger:
                events = ledger.latest(EventKind.AUDIT, bot_id=self._bot_id, limit=limit)
        except (AurexBotsError, sqlite3.Error, OSError) as exc:
            self._read_error = str(exc)
            return []
        return [
            AuditEntry(
                e.occurred_at,
                e.body["actor"],
                e.body["action"],
                e.body["detail"],
                e.body["request_id"],
            )
            for e in events
        ]

    def problem(self) -> str | None:
        """Opis uszkodzenia; ``None``, gdy łańcuch wpisów jest cały."""
        if not self._path.is_file():
            return None
        try:
            with Ledger(self._path, self._clock) as ledger:
                ledger.verify()
        except (AurexBotsError, sqlite3.Error) as exc:
            return str(exc)
        return None


__all__ = ["ACTOR", "AuditEntry", "AuditLog"]
