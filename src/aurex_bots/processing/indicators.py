"""Wskaźniki techniczne na zamkniętych świecach. Czyste funkcje, tylko ``Decimal``."""

from __future__ import annotations

import itertools
from collections.abc import Sequence
from decimal import Decimal

from aurex_bots.core import Candle


def true_range(candle: Candle, previous_close: Decimal) -> Decimal:
    """Zakres ruchu świecy z uwzględnieniem luki od poprzedniego zamknięcia."""
    return max(
        candle.high - candle.low,
        abs(candle.high - previous_close),
        abs(candle.low - previous_close),
    )


def average_true_range(candles: Sequence[Candle], period: int) -> Decimal:
    """ATR jako zwykła średnia z ``period`` ostatnich świec (potrzeba ``period + 1``)."""
    if period < 1:
        msg = "Okres ATR musi być dodatni"
        raise ValueError(msg)
    if len(candles) < period + 1:
        msg = f"ATR({period}) wymaga {period + 1} świec, jest {len(candles)}"
        raise ValueError(msg)
    window = candles[-(period + 1) :]
    ranges = [
        true_range(current, previous.close) for previous, current in itertools.pairwise(window)
    ]
    return sum(ranges, start=Decimal(0)) / period


def mean_and_deviation(values: Sequence[Decimal]) -> tuple[Decimal, Decimal]:
    """Średnia i odchylenie standardowe z próby (``n - 1`` w mianowniku)."""
    if len(values) < 2:
        msg = "Odchylenie wymaga co najmniej dwóch wartości"
        raise ValueError(msg)
    mean = sum(values, start=Decimal(0)) / len(values)
    squares = sum(((v - mean) ** 2 for v in values), start=Decimal(0))
    return mean, (squares / (len(values) - 1)).sqrt()


def efficiency_ratio(closes: Sequence[Decimal]) -> Decimal:
    """Zmiana ceny za cały okres podzielona przez sumę zmian dziennych bez znaku.

    1 oznacza ruch w jedną stronę bez cofnięć, 0 powrót do punktu wyjścia. Cena, która
    ani drgnęła, nie ma trendu, więc też daje 0.
    """
    if len(closes) < 2:
        msg = "Współczynnik efektywności wymaga co najmniej dwóch cen"
        raise ValueError(msg)
    path = sum((abs(b - a) for a, b in itertools.pairwise(closes)), start=Decimal(0))
    return abs(closes[-1] - closes[0]) / path if path else Decimal(0)


__all__ = ["average_true_range", "efficiency_ratio", "mean_and_deviation", "true_range"]
