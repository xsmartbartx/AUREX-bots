"""Raport dzienny i eksport na dzienniku o znanych kwotach."""

from __future__ import annotations

import csv
import io
from collections.abc import Iterator
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from aurex_bots.core import FixedClock
from aurex_bots.ledger import Ledger, build_daily_report, export_fills
from tests.unit.ledger.helpers import BOT, DAY, NEXT, write_two_days


@pytest.fixture
def ledger(tmp_path: Path) -> Iterator[Ledger]:
    write_two_days(tmp_path / "ledger.sqlite")
    with Ledger(tmp_path / "ledger.sqlite", FixedClock(NEXT)) as opened:
        yield opened


def test_full_day(ledger: Ledger) -> None:
    report = build_daily_report(ledger, BOT, DAY.date(), quote_currency="USD")
    assert (report.opening, report.closing, report.change) == (100_000, 101_920, 1_920)
    assert (report.realized, report.fees, report.revaluation) == (0, 80, 2_000)
    assert [item.fill.fill_id for item in report.fills] == ["f1"]
    assert (report.accepted, report.rejected) == (1, 1)
    assert report.rejections == (("stop_loss_side", 1),)
    assert report.failed_orders == (("stop", "za mały nominał"),)
    text = report.to_markdown()
    assert "**Wynik dnia: +1 920.00 USD (+1.92%)**" in text
    assert "| Opłaty | -80.00 USD |" in text
    assert "| Pozycja na koniec dnia | 0.2 po średnio 100 000.00 USD |" in text
    assert "| 23:59:59 | kupno, wejście | 0.2 | 100 000.00 USD | 80.00 USD |" in text
    assert "- stop-loss: za mały nominał" in text
    assert "Kill switch" not in text


def test_day_in_progress(ledger: Ledger) -> None:
    report = build_daily_report(ledger, BOT, NEXT.date(), quote_currency="USD")
    assert (report.opening, report.closing, report.change) == (101_920, None, None)
    # Sprzedana połowa: 0,1 x (110 000 - 100 000); opłaty tylko z tego dnia.
    assert (report.realized, report.fees, report.revaluation) == (1_000, 44, None)
    assert report.total.quantity == Decimal("0.1")
    text = report.to_markdown()
    assert "Dzień jeszcze trwa albo bot stanął przed jego końcem." in text
    assert "| Kapitał na koniec dnia | brak danych |" in text
    assert "| Zysk ze sprzedaży od startu, po opłatach | +876.00 USD |" in text
    assert "10:00:00 blokada: konto wstrzymane (strata), do 2026-01-02 10:00" in text
    assert "giełda ma 0.1, zapis 0.2" in text
    assert "znów zgodna" in text
    assert "Bot był uruchamiany 2 razy." in text


def test_day_without_the_bot(ledger: Ledger) -> None:
    day = (NEXT + timedelta(days=5)).date()
    text = build_daily_report(ledger, BOT, day, quote_currency="USD").to_markdown()
    assert "Bot tego dnia nie działał." in text
    assert "Tego dnia nie było transakcji." in text


def test_export_splits_years_by_exchange_time(ledger: Ledger) -> None:
    def rows(year: int | None) -> list[dict[str, str]]:
        out = io.StringIO()
        count = export_fills(ledger, out, year=year)
        parsed = list(csv.DictReader(io.StringIO(out.getvalue())))
        assert len(parsed) == count
        return parsed

    assert [r["id_wykonania"] for r in rows(None)] == ["f1", "f2"]
    (row,) = rows(2025)
    assert row == {
        "czas_utc": "2025-12-31T23:59:59+00:00",
        "bot": BOT,
        "instrument": "BTCUSD.KRAKEN",
        "strona": "buy",
        "ilosc": "0.2",
        "cena": "100000",
        "wartosc": "20000.0",
        "oplata": "80",
        "waluta": "USD",
        "id_wykonania": "f1",
        "id_zlecenia": "o-f1",
    }
    assert [r["id_wykonania"] for r in rows(2026)] == ["f2"]
    assert rows(2024) == []
