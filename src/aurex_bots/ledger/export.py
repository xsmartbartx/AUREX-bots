"""Eksport transakcji do rozliczeń: jeden wiersz na wykonanie, bez żadnych przeliczeń.

Kwoty są w walucie transakcji. Przeliczenie na złote (kurs NBP) i sposób rozliczenia ustala
doradca podatkowy; plik daje mu komplet surowych danych.
"""

from __future__ import annotations

import csv
from datetime import UTC, datetime
from typing import TextIO

from aurex_bots.ledger.bot import load_fills
from aurex_bots.ledger.store import Ledger

HEADER = (
    "czas_utc",
    "bot",
    "instrument",
    "strona",
    "ilosc",
    "cena",
    "wartosc",
    "oplata",
    "waluta",
    "id_wykonania",
    "id_zlecenia",
)


def export_fills(ledger: Ledger, out: TextIO, *, year: int | None = None) -> int:
    """Zapisuje CSV i zwraca liczbę transakcji. Rok liczy się według UTC."""
    since = until = None
    if year is not None:
        since = datetime(year, 1, 1, tzinfo=UTC)
        until = datetime(year + 1, 1, 1, tzinfo=UTC)
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(HEADER)
    rows = [
        (item.fill, bot_id)
        for bot_id in ledger.bots()
        for item in load_fills(ledger, bot_id, since=since, until=until)
    ]
    rows.sort(key=lambda row: (row[0].exchange_ts, row[1], row[0].fill_id))
    for fill, bot_id in rows:
        writer.writerow(
            [
                fill.exchange_ts.isoformat(),
                bot_id,
                fill.instrument_id,
                fill.side.value,
                f"{fill.quantity:f}",
                f"{fill.price:f}",
                f"{fill.quantity * fill.price:f}",
                f"{fill.fee:f}",
                fill.fee_currency,
                fill.fill_id,
                fill.client_order_id,
            ]
        )
    return len(rows)


__all__ = ["HEADER", "export_fills"]
