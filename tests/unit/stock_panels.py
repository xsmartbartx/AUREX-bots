"""Małe tablice cen akcji do testów: każdą spółkę opisuje lista zamknięć albo świec."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, timedelta

import numpy as np

from aurex_bots.processing.stock_panel import StockPanel

#: Poniedziałek.
FIRST = date(2024, 1, 1)
Bar = float | tuple[float, float, float, float] | None


def sessions(count: int, first: date = FIRST) -> tuple[date, ...]:
    """Kolejne dni robocze; świąt w testach nie ma."""
    days = (first + timedelta(days=i) for i in range(count * 2))
    return tuple([d for d in days if d.weekday() < 5][:count])


def panel(
    prices: Mapping[str, Sequence[Bar]],
    *,
    volume: float | Mapping[str, float] = 1_000_000.0,
    splits: Mapping[tuple[str, int], float] | None = None,
    dividends: Mapping[tuple[str, int], float] | None = None,
    market: Sequence[float] | None = None,
) -> StockPanel:
    """Liczba oznacza dzień bez zmian ceny, czwórka to OHLC, a ``None`` sesję bez handlu."""
    symbols = tuple(prices)
    count = len(next(iter(prices.values())))
    bars = np.full((4, count, len(symbols)), np.nan)
    for column, symbol in enumerate(symbols):
        for row, bar in enumerate(prices[symbol]):
            if bar is not None:
                bars[:, row, column] = bar
    sizes = [volume[s] if isinstance(volume, Mapping) else volume for s in symbols]
    split, dividend = np.ones((count, len(symbols))), np.zeros((count, len(symbols)))
    for (symbol, row), ratio in (splits or {}).items():
        split[row, symbols.index(symbol)] = ratio
    for (symbol, row), amount in (dividends or {}).items():
        dividend[row, symbols.index(symbol)] = amount
    rising = np.linspace(100, 200, count)
    return StockPanel(
        days=sessions(count),
        symbols=symbols,
        open=bars[0],
        high=bars[1],
        low=bars[2],
        close=bars[3],
        volume=np.where(np.isnan(bars[3]), np.nan, np.array(sizes, dtype=float)),
        split=split,
        dividend=dividend,
        market=rising if market is None else np.array(market, dtype=float),
    )


__all__ = ["FIRST", "Bar", "panel", "sessions"]
