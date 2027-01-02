"""Dziennik zdarzeń tylko do dopisywania (SQLite).

- Baza odrzuca zmianę i usunięcie wpisu; poprawka to nowe zdarzenie.
- Każdy wpis zawiera skrót poprzedniego, więc zmiana albo usunięcie wpisu ze środka wychodzi
  w :meth:`Ledger.verify`. Ucięcia samego końca łańcuch nie wykryje: do tego służy kopia
  zapasowa i porównanie z giełdą.
- Zdarzenie ma klucz (np. identyfikator wykonania). Ponowny zapis po awarii niczego nie
  dubluje, a inna treść pod tym samym kluczem jest błędem.

Osobno od zdarzeń leży ``state``: bieżące punkty odniesienia bota, które się nadpisuje.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Self

from aurex_bots.core import Clock, ensure_utc
from aurex_bots.core.errors import AurexBotsError

_GENESIS = "0" * 64

_SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,
    key TEXT NOT NULL,
    bot_id TEXT NOT NULL,
    occurred_at TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    body TEXT NOT NULL,
    previous TEXT NOT NULL,
    digest TEXT NOT NULL,
    UNIQUE (bot_id, kind, key)
);
CREATE INDEX IF NOT EXISTS events_by_time ON events (bot_id, kind, occurred_at);
CREATE TRIGGER IF NOT EXISTS events_no_update BEFORE UPDATE ON events
BEGIN SELECT RAISE(ABORT, 'dziennik jest tylko do dopisywania'); END;
CREATE TRIGGER IF NOT EXISTS events_no_delete BEFORE DELETE ON events
BEGIN SELECT RAISE(ABORT, 'dziennik jest tylko do dopisywania'); END;
CREATE TABLE IF NOT EXISTS state (
    bot_id TEXT PRIMARY KEY,
    body TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


class LedgerError(AurexBotsError):
    """Dziennik jest niespójny albo próbowano zapisać sprzeczne zdarzenie."""


class EventKind(StrEnum):
    BOT_STARTED = "bot_started"
    BOT_STOPPED = "bot_stopped"
    DAY_STARTED = "day_started"
    DECISION = "decision"
    ORDER = "order"
    FILL = "fill"
    KILL_SWITCH = "kill_switch"
    EQUITY = "equity"
    MISMATCH = "mismatch"
    COMMAND = "command"
    #: Decyzje sesji giełdowej są wykonane; bot na akcje nie podejmuje ich drugi raz.
    SESSION = "session"
    ALERT = "alert"
    #: Logowanie albo prośba w konsoli właściciela.
    AUDIT = "audit"


@dataclass(frozen=True, slots=True)
class LedgerEvent:
    seq: int
    kind: EventKind
    key: str
    bot_id: str
    occurred_at: datetime
    recorded_at: datetime
    body: dict[str, Any]
    previous: str
    digest: str


def _iso(ts: datetime) -> str:
    """Stała długość zapisu, żeby porównania tekstu zgadzały się z kolejnością w czasie."""
    return ensure_utc(ts).isoformat(timespec="microseconds")


def _digest(previous: str, fields: list[str | int]) -> str:
    text = json.dumps([previous, *fields], ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()


def _event(row: tuple[Any, ...]) -> LedgerEvent:
    return LedgerEvent(
        seq=row[0],
        kind=EventKind(row[1]),
        key=row[2],
        bot_id=row[3],
        occurred_at=datetime.fromisoformat(row[4]),
        recorded_at=datetime.fromisoformat(row[5]),
        body=json.loads(row[6]),
        previous=row[7],
        digest=row[8],
    )


class Ledger:
    def __init__(self, path: str | Path, clock: Clock) -> None:
        self._clock = clock
        self._db = sqlite3.connect(str(path), isolation_level=None)
        try:
            self._db.executescript(_SCHEMA)
        except sqlite3.DatabaseError as exc:
            self._db.close()
            msg = f"Nie można otworzyć dziennika {path}: {exc}"
            raise LedgerError(msg) from exc

    @classmethod
    def open_copy(cls, path: Path, clock: Clock) -> Self:
        """Kopia dziennika tylko do odczytu, także z dysku bez prawa zapisu."""
        if not path.is_file():
            msg = f"Nie ma dziennika {path}"
            raise LedgerError(msg)
        opened = cls.__new__(cls)
        opened._clock = clock
        address = f"{path.resolve().as_uri()}?mode=ro&immutable=1"
        opened._db = sqlite3.connect(address, uri=True, isolation_level=None)
        return opened

    def close(self) -> None:
        self._db.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    # --- zdarzenia -----------------------------------------------------------------------

    def append(
        self,
        kind: EventKind,
        *,
        key: str,
        bot_id: str,
        occurred_at: datetime,
        body: Mapping[str, Any],
    ) -> bool:
        """Dopisuje zdarzenie; ``False``, gdy identyczne już jest."""
        text = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        self._db.execute("BEGIN IMMEDIATE")
        try:
            row = self._db.execute(
                "SELECT body FROM events WHERE bot_id = ? AND kind = ? AND key = ?",
                [bot_id, kind.value, key],
            ).fetchone()
            if row is not None:
                if row[0] != text:
                    msg = f"Zdarzenie {kind.value} {key} jest już w dzienniku z inną treścią"
                    raise LedgerError(msg)
                self._db.execute("COMMIT")
                return False
            last = self._db.execute(
                "SELECT seq, digest FROM events ORDER BY seq DESC LIMIT 1"
            ).fetchone()
            seq, previous = (last[0] + 1, last[1]) if last else (1, _GENESIS)
            fields: list[str | int] = [
                seq,
                kind.value,
                key,
                bot_id,
                _iso(occurred_at),
                _iso(self._clock.now()),
                text,
            ]
            self._db.execute(
                "INSERT INTO events VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [*fields, previous, _digest(previous, fields)],
            )
            self._db.execute("COMMIT")
        except BaseException:
            # Po pełnym dysku baza potrafi wycofać zapis sama i drugi raz odmawia.
            if self._db.in_transaction:
                self._db.execute("ROLLBACK")
            raise
        return True

    def has(self, kind: EventKind, *, key: str, bot_id: str) -> bool:
        row = self._db.execute(
            "SELECT 1 FROM events WHERE bot_id = ? AND kind = ? AND key = ?",
            [bot_id, kind.value, key],
        ).fetchone()
        return row is not None

    def events(
        self,
        *kinds: EventKind,
        bot_id: str | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
        after: int = 0,
    ) -> Iterator[LedgerEvent]:
        """Zdarzenia w kolejności zapisu, z ``since <= occurred_at < until`` i ``seq > after``."""
        where, params = ["seq > ?"], list[str | int]([after])
        if kinds:
            where.append(f"kind IN ({', '.join('?' * len(kinds))})")
            params += [k.value for k in kinds]
        for column, value in (
            ("bot_id = ?", bot_id),
            ("occurred_at >= ?", None if since is None else _iso(since)),
            ("occurred_at < ?", None if until is None else _iso(until)),
        ):
            if value is not None:
                where.append(column)
                params.append(value)
        rows = self._db.execute(
            f"SELECT * FROM events WHERE {' AND '.join(where)} ORDER BY seq",  # noqa: S608
            params,
        )
        for row in rows:
            yield _event(row)

    def latest(self, kind: EventKind, *, bot_id: str, limit: int) -> list[LedgerEvent]:
        """Ostatnie zdarzenia jednego rodzaju, od najnowszego."""
        rows = self._db.execute(
            "SELECT * FROM events WHERE bot_id = ? AND kind = ? ORDER BY seq DESC LIMIT ?",
            [bot_id, kind.value, limit],
        )
        return [_event(row) for row in rows]

    def last_seq(self, *, before: datetime) -> int:
        """Numer ostatniego zdarzenia zapisanego przed podaną chwilą; 0, gdy takiego nie ma."""
        row = self._db.execute(
            "SELECT COALESCE(MAX(seq), 0) FROM events WHERE recorded_at < ?", [_iso(before)]
        ).fetchone()
        return int(row[0])

    def bots(self) -> list[str]:
        rows = self._db.execute("SELECT DISTINCT bot_id FROM events ORDER BY bot_id")
        return [str(r[0]) for r in rows]

    def verify(self) -> int:
        """Sprawdza cały łańcuch skrótów i zwraca liczbę zdarzeń."""
        previous, count = _GENESIS, 0
        for row in self._db.execute("SELECT * FROM events ORDER BY seq"):
            count += 1
            if row[0] != count or row[7] != previous or row[8] != _digest(previous, list(row[:7])):
                msg = f"Dziennik został zmieniony przy zdarzeniu {row[0]}"
                raise LedgerError(msg)
            previous = row[8]
        return count

    def verify_contains(self, copy: Ledger) -> int:
        """Sprawdza, że dziennik zaczyna się dokładnie tak jak kopia; zwraca długość kopii.

        Tylko tak wychodzi na jaw ucięcie końca, bo krótszy łańcuch sam w sobie jest poprawny.
        """
        query = "SELECT seq, digest FROM events"
        last = copy._db.execute(f"{query} ORDER BY seq DESC LIMIT 1").fetchone()
        if last is None:
            return 0
        if self._db.execute(f"{query} WHERE seq = ?", [last[0]]).fetchone() != last:
            msg = f"W dzienniku brakuje wpisów z kopii albo różnią się od niej (do nr {last[0]})"
            raise LedgerError(msg)
        return int(last[0])

    # --- bieżący stan bota ---------------------------------------------------------------

    def save_state(self, bot_id: str, body: Mapping[str, Any]) -> None:
        self._db.execute(
            """INSERT INTO state VALUES (?, ?, ?)
            ON CONFLICT (bot_id) DO UPDATE SET body = excluded.body,
                updated_at = excluded.updated_at""",
            [bot_id, json.dumps(body, sort_keys=True), _iso(self._clock.now())],
        )

    def load_state(self, bot_id: str) -> dict[str, Any] | None:
        row = self._db.execute("SELECT body FROM state WHERE bot_id = ?", [bot_id]).fetchone()
        return None if row is None else dict(json.loads(row[0]))


__all__ = ["EventKind", "Ledger", "LedgerError", "LedgerEvent"]
