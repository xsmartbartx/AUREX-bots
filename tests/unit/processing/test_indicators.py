from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from aurex_bots.core import Candle
from aurex_bots.processing.indicators import (
    average_true_range,
    efficiency_ratio,
    mean_and_deviation,
    true_range,
)


def candle(day: int, high: str, low: str, close: str) -> Candle:
    return Candle(
        instrument_id="BTC/USD.KRAKEN",
        interval=86_400,
        start=datetime(2024, 1, 1, tzinfo=UTC) + timedelta(days=day),
        open=Decimal(close),
        high=Decimal(high),
        low=Decimal(low),
        close=Decimal(close),
        volume=Decimal(1),
    )


def test_true_range_includes_gaps() -> None:
    c = candle(0, "110", "100", "105")
    assert true_range(c, Decimal(105)) == 10
    assert true_range(c, Decimal(90)) == 20
    assert true_range(c, Decimal(130)) == 30


def test_atr_is_mean_of_last_ranges_only() -> None:
    candles = [
        candle(0, "500", "1", "100"),  # poza oknem liczy się tylko zamknięcie
        candle(1, "110", "100", "105"),  # 10
        candle(2, "125", "105", "120"),  # 20
    ]
    assert average_true_range(candles, 2) == 15
    assert average_true_range(candles, 1) == 20


def test_atr_guards() -> None:
    with pytest.raises(ValueError, match="dodatni"):
        average_true_range([], 0)
    with pytest.raises(ValueError, match="wymaga 3"):
        average_true_range([candle(0, "2", "1", "1")], 2)


def test_mean_and_sample_deviation_by_hand() -> None:
    mean, deviation = mean_and_deviation([Decimal(v) for v in (2, 4, 4, 6)])
    assert mean == 4
    # Kwadraty odchyleń: 4 + 0 + 0 + 4 = 8, dzielone przez 3.
    assert deviation == (Decimal(8) / 3).sqrt()
    with pytest.raises(ValueError, match="co najmniej dwóch"):
        mean_and_deviation([Decimal(1)])


def test_efficiency_ratio_separates_trend_from_noise() -> None:
    def ratio(*closes: int) -> Decimal:
        return efficiency_ratio([Decimal(c) for c in closes])

    assert ratio(100, 101, 103, 110) == 1
    assert ratio(110, 105, 100) == 1
    assert ratio(100, 110, 100) == 0
    assert ratio(100, 110, 105) == Decimal(5) / 15
    assert ratio(100, 100) == 0
    with pytest.raises(ValueError, match="co najmniej dwóch"):
        ratio(100)
