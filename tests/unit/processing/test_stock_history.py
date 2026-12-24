"""Splity i dywidendy odczytane z różnicy między ceną surową a skorygowaną."""

from __future__ import annotations

from collections.abc import Mapping

import numpy as np
import pytest

from aurex_bots.processing.stock_history import HistoryNotes, build_panel
from aurex_bots.processing.stock_panel import FloatArray, StockPanel
from tests.unit.stock_panels import sessions

COUNT = 40


def build(
    close: FloatArray,
    *,
    splits: Mapping[int, float] | None = None,
    dividends: Mapping[int, float] | None = None,
    later: float = 1.0,
    volume: float = 1_234_567.0,
) -> tuple[StockPanel, HistoryNotes]:
    """Trzy wersje świecy, jakie podałaby Alpaca, zaokrąglone do centa i sztuki.

    ``later`` to splity z przyszłości: zmieniają poziom korekty w całej historii.
    """
    count = len(close)
    shares, paid = np.ones(count), np.ones(count)
    for row, ratio in (splits or {}).items():
        shares[:row] *= ratio
    for row, amount in (dividends or {}).items():
        before = close[row - 1] / (splits or {}).get(row, 1.0)
        paid[:row] *= 1 - amount / before
    shares *= later
    raw = dict.fromkeys(("open", "high", "low", "close"), close[:, None])
    split = dict.fromkeys(("open", "high", "low", "close"), np.round(close / shares, 2)[:, None])
    volumes = np.where(np.isnan(close), np.nan, volume)
    return build_panel(
        sessions(count),
        ["AAA"],
        raw={**raw, "volume": volumes[:, None]},
        split={**split, "volume": np.round(volumes * shares)[:, None]},
        total_close=np.round(close / shares * paid, 2)[:, None],
        market=np.linspace(100, 110, count),
    )


def prices(level: float = 100.0) -> FloatArray:
    random = np.random.default_rng(2)
    return np.asarray(level * np.exp(np.cumsum(random.normal(0, 0.02, COUNT))), dtype=np.float64)


def test_quiet_company_has_no_events() -> None:
    result, notes = build(prices())

    assert (result.split == 1).all()
    assert (result.dividend == 0).all()
    assert notes == HistoryNotes(splits=0, dividends=0, repaired=0, dropped=0)


@pytest.mark.parametrize("ratio", [2.0, 1.5, 4.0, 10.0, 20.0, 0.1, 0.05, 0.125])
@pytest.mark.parametrize("later", [1.0, 40.0])
def test_split_is_exact_whatever_happens_later(ratio: float, later: float) -> None:
    close = prices(400.0)
    close[20:] /= ratio

    result, notes = build(close, splits={20: ratio}, later=later)

    assert result.split[20, 0] == pytest.approx(ratio, rel=1e-12)
    assert notes.splits == 1
    adjusted = result.adjusted().close[:, 0]
    assert adjusted[20] / adjusted[19] == pytest.approx(close[20] * ratio / close[19])


def test_dividend_is_in_dollars_of_that_day() -> None:
    close = prices(200.0)

    result, notes = build(close, dividends={10: 0.9, 30: 1.1}, later=2.0)

    assert notes.dividends == 2
    # Cena skorygowana jest zaokrąglona do centa, stąd tolerancja kilku centów.
    assert result.dividend[10, 0] == pytest.approx(0.9, abs=0.04)
    assert result.dividend[30, 0] == pytest.approx(1.1, abs=0.04)


def test_split_and_dividend_on_the_same_day() -> None:
    close = prices(300.0)
    close[15:] /= 3

    result, _ = build(close, splits={15: 3.0}, dividends={15: 1.0})

    assert result.split[15, 0] == 3
    assert result.dividend[15, 0] == pytest.approx(1.0, abs=0.03)


def test_event_during_a_halt_lands_on_the_next_traded_session() -> None:
    close = prices(200.0)
    close[20:] /= 2
    close[18:22] = np.nan

    result, _ = build(close, splits={20: 2.0})

    assert np.flatnonzero(result.split[:, 0] != 1).tolist() == [22]
    assert result.split[22, 0] == 2


def test_tiny_dividend_is_not_mistaken_for_rounding() -> None:
    result, _ = build(prices(5.0), dividends={10: 0.001})

    assert (result.dividend == 0).all()


def test_bad_bars_are_repaired_or_dropped() -> None:
    close = np.full((3, 1), 100.0)
    bars = {"open": close, "high": close.copy(), "low": close, "close": close}
    bars["high"][0, 0] = 99.0
    volume = np.array([[10.0], [0.0], [10.0]])
    result, notes = build_panel(
        sessions(3),
        ["AAA"],
        raw={**bars, "volume": volume},
        split={**bars, "volume": volume},
        total_close=close,
        market=np.array([1.0, 2.0, 3.0]),
    )

    assert result.high[0, 0] == 100
    assert np.isnan(result.close[1, 0])
    assert notes == HistoryNotes(splits=0, dividends=0, repaired=1, dropped=1)
