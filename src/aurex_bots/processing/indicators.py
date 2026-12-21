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


__all__ = ["average_true_range", "true_range"]
