"""Trwały zapis zleceń i wykonań po naszej stronie (SQLite).

Zlecenie jest zapisywane, zanim cokolwiek pójdzie na giełdę. Po awarii wiadomo więc, co
mogło zostać wysłane, a wykonanie o tym samym ``fill_id`` nigdy nie policzy się dwa razy.
"""

from __future__ import annotations

import sqlite3
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from typing import Self

from aurex_bots.core import Fill, Order, OrderSide, OrderStatus
from aurex_bots.core.models import DomainModel
from aurex_bots.core.money import ZERO
from aurex_bots.core.types import NonNegativeAmount
from aurex_bots.execution.venue import OPEN_STATUSES


class OrderKind(StrEnum):
    ENTRY = "entry"
    EXIT = "exit"
    STOP = "stop"


class TrackedOrder(DomainModel):
    """Zlecenie z naszą wiedzą o jego losie. ``status`` zlecenia źródłowego się nie zmienia."""

    order: Order
    kind: OrderKind
    status: OrderStatus
    filled: NonNegativeAmount = ZERO
    reason: str = ""
    #: Chcemy je anulować; prośba jest ponawiana, dopóki giełda nie potwierdzi.
    cancel_requested: bool = False

    @property
    def client_order_id(self) -> str:
        return self.order.client_order_id

    @property
    def is_open(self) -> bool:
        return self.status in OPEN_STATUSES

    @property
    def remaining(self) -> Decimal:
        return self.order.quantity - self.filled


class OrderStore:
    def __init__(self, path: str | Path = ":memory:") -> None:
        self._db = sqlite3.connect(str(path), isolation_level=None)
        self._db.executescript(
            """
            CREATE TABLE IF NOT EXISTS orders (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                client_order_id TEXT NOT NULL UNIQUE,
                body TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS fills (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                fill_id TEXT NOT NULL UNIQUE,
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

    def rejections_in_row(self) -> int:
        """Ile ostatnich zleceń giełda odrzuciła, licząc od ostatniego przyjętego."""
        count = 0
        for tracked in reversed(self.orders()):
            if tracked.status is OrderStatus.REJECTED:
                count += 1
            elif tracked.status is not OrderStatus.SUBMITTED:
                break
        return count

    def version(self) -> int:
        """Rośnie przy każdej zmianie zapisu w tym połączeniu."""
        return self._db.total_changes

    def add(self, tracked: TrackedOrder) -> bool:
        """Zapisuje nowe zlecenie; ``False``, gdy takie już jest."""
        cursor = self._db.execute(
            "INSERT INTO orders (client_order_id, body) VALUES (?, ?) ON CONFLICT DO NOTHING",
            [tracked.client_order_id, tracked.model_dump_json()],
        )
        return cursor.rowcount == 1

    def update(self, tracked: TrackedOrder) -> None:
        self._db.execute(
            "UPDATE orders SET body = ? WHERE client_order_id = ?",
            [tracked.model_dump_json(), tracked.client_order_id],
        )

    def get(self, client_order_id: str) -> TrackedOrder | None:
        row = self._db.execute(
            "SELECT body FROM orders WHERE client_order_id = ?", [client_order_id]
        ).fetchone()
        return None if row is None else TrackedOrder.model_validate_json(row[0])

    def orders(self) -> list[TrackedOrder]:
        rows = self._db.execute("SELECT body FROM orders ORDER BY seq").fetchall()
        return [TrackedOrder.model_validate_json(r[0]) for r in rows]

    def open_orders(self, *kinds: OrderKind) -> list[TrackedOrder]:
        return [o for o in self.orders() if o.is_open and (not kinds or o.kind in kinds)]

    def add_fill(self, fill: Fill) -> bool:
        """Zapisuje wykonanie; ``False``, gdy było już policzone."""
        cursor = self._db.execute(
            "INSERT INTO fills (fill_id, body) VALUES (?, ?) ON CONFLICT DO NOTHING",
            [fill.fill_id, fill.model_dump_json()],
        )
        return cursor.rowcount == 1

    def fills(self) -> list[Fill]:
        rows = self._db.execute("SELECT body FROM fills ORDER BY seq").fetchall()
        return [Fill.model_validate_json(r[0]) for r in rows]

    def filled(self, client_order_id: str) -> Decimal:
        """Ilość wykonana według naszych zapisów wykonań."""
        return sum(
            (f.quantity for f in self.fills() if f.client_order_id == client_order_id), start=ZERO
        )

    def fill_count(self) -> int:
        return int(self._db.execute("SELECT count(*) FROM fills").fetchone()[0])

    def position(self) -> Decimal:
        """Pozycja netto wyliczona z wykonań."""
        return sum(
            (f.quantity if f.side is OrderSide.BUY else -f.quantity for f in self.fills()),
            start=ZERO,
        )


__all__ = ["OrderKind", "OrderStore", "TrackedOrder"]
