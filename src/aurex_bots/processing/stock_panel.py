"""Tablica cen dziennych akcji: sesje w wierszach, spółki w kolumnach.

Ceny są surowe, takie jak danego dnia na giełdzie, a splity i dywidendy osobno, w dniu, od
którego obowiązują. Dzięki temu bot widzi w historii dokładnie to, co widziałby wtedy, a zmiana
przyszłego kursu nie zmienia przeszłych decyzji. Do wskaźników służy :meth:`StockPanel.adjusted`:
ceny z doliczonymi splitami i dywidendami, liczone od przodu.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view
from numpy.typing import NDArray

FloatArray = NDArray[np.float64]
BoolArray = NDArray[np.bool_]


@dataclass(frozen=True, slots=True)
class AdjustedPrices:
    """Ceny porównywalne w czasie. Znaczenie mają tylko ich stosunki, nie poziom."""

    high: FloatArray
    low: FloatArray
    close: FloatArray


@dataclass(frozen=True, slots=True)
class StockPanel:
    """``NaN`` w cenach oznacza sesję, w której spółką nie handlowano."""

    days: tuple[date, ...]
    symbols: tuple[str, ...]
    open: FloatArray
    high: FloatArray
    low: FloatArray
    close: FloatArray
    #: Liczba sztuk; ``NaN`` tam, gdzie nie ma ceny.
    volume: FloatArray
    #: Ile nowych akcji zastępuje jedną starą od tej sesji; zwykle 1.
    split: FloatArray
    #: Dywidenda w USD na akcję (już po splicie z tego dnia); zwykle 0.
    dividend: FloatArray
    #: Zamknięcia szerokiego rynku z dywidendami, do filtru trendu.
    market: FloatArray

    def __post_init__(self) -> None:
        shape = (len(self.days), len(self.symbols))
        columns = (self.open, self.high, self.low, self.close, self.volume)
        if any(a.shape != shape for a in (*columns, self.split, self.dividend)):
            msg = f"Każda tablica musi mieć kształt {shape}"
            raise ValueError(msg)
        if self.market.shape != (shape[0],) or np.isnan(self.market).any():
            msg = "Indeks rynku musi mieć cenę w każdej sesji"
            raise ValueError(msg)
        if any(a >= b for a, b in zip(self.days, self.days[1:], strict=False)):
            msg = "Sesje muszą być uporządkowane i niepowtarzalne"
            raise ValueError(msg)
        if len(set(self.symbols)) != len(self.symbols):
            msg = "Spółki nie mogą się powtarzać"
            raise ValueError(msg)
        missing = np.isnan(self.close)
        if any(not np.array_equal(np.isnan(a), missing) for a in columns):
            msg = "Świeca musi mieć komplet wartości albo żadnej"
            raise ValueError(msg)
        quiet = missing & ((self.split != 1) | (self.dividend != 0))
        if quiet.any():
            msg = "Split i dywidenda muszą wypadać w sesji, w której spółką handlowano"
            raise ValueError(msg)
        wrong = (self.low > np.fmin(self.open, self.close)) | (
            self.high < np.fmax(self.open, self.close)
        )
        if wrong.any() or (self.low <= 0).any() or (self.split <= 0).any():
            msg = "Niespójne ceny albo split"
            raise ValueError(msg)

    def adjusted(self) -> AdjustedPrices:
        """Posiadacz jednej akcji z pierwszego dnia, który reinwestuje dywidendy."""
        with np.errstate(invalid="ignore"):
            step = self.split * (1 + self.dividend / self.close)
        factor = np.cumprod(np.where(np.isnan(step), 1.0, step), axis=0)
        return AdjustedPrices(self.high * factor, self.low * factor, self.close * factor)

    def turnover(self) -> FloatArray:
        """Obrót w USD."""
        return self.close * self.volume

    def until(self, day: date) -> StockPanel:
        """Sesje wcześniejsze niż ``day``."""
        rows = sum(d < day for d in self.days)
        return StockPanel(
            self.days[:rows],
            self.symbols,
            *(
                a[:rows]
                for a in (
                    self.open,
                    self.high,
                    self.low,
                    self.close,
                    self.volume,
                    self.split,
                    self.dividend,
                    self.market,
                )
            ),
        )


def rolling_mean(values: FloatArray, window: int) -> FloatArray:
    """Średnia z ``window`` ostatnich sesji razem z bieżącą; ``NaN``, gdy którejś brakuje."""
    if window < 1:
        msg = "Okno musi mieć co najmniej jedną sesję"
        raise ValueError(msg)
    result = np.full_like(values, np.nan)
    if len(values) < window:
        return result
    known = ~np.isnan(values)
    padding = [(1, 0), *[(0, 0)] * (values.ndim - 1)]
    sums = np.pad(np.cumsum(np.where(known, values, 0.0), axis=0), padding)
    counts = np.pad(np.cumsum(known, axis=0), padding)
    complete = counts[window:] - counts[:-window] == window
    result[window - 1 :] = np.where(complete, (sums[window:] - sums[:-window]) / window, np.nan)
    return result


def previous_extreme(values: FloatArray, window: int, *, highest: bool) -> FloatArray:
    """Najwyższa albo najniższa wartość z ``window`` sesji przed bieżącą."""
    result = np.full_like(values, np.nan)
    if len(values) > window:
        view = sliding_window_view(values[:-1], window, axis=0)
        result[window:] = view.max(axis=-1) if highest else view.min(axis=-1)
    return result


def rolling_extreme(values: FloatArray, window: int, *, highest: bool) -> FloatArray:
    """Najwyższa albo najniższa wartość z ``window`` ostatnich sesji razem z bieżącą."""
    result = np.full_like(values, np.nan)
    if len(values) >= window:
        view = sliding_window_view(values, window, axis=0)
        result[window - 1 :] = view.max(axis=-1) if highest else view.min(axis=-1)
    return result


def exponential_mean(values: FloatArray, window: int) -> FloatArray:
    """Średnia wykładnicza z wagą ``2 / (window + 1)``, od pierwszej znanej wartości.

    Sesja bez handlu nie zmienia średniej, a sama ma ``NaN``.
    """
    weight = 2 / (window + 1)
    result = np.full_like(values, np.nan)
    mean = np.full(values.shape[1:], np.nan)
    for row, now in enumerate(values):
        known = ~np.isnan(now)
        started = np.where(np.isnan(mean), now, mean + weight * (now - mean))
        mean = np.where(known, started, mean)
        result[row] = np.where(known, mean, np.nan)
    return result


def shifted(values: FloatArray, sessions: int) -> FloatArray:
    """Wartości sprzed ``sessions`` sesji."""
    result = np.full_like(values, np.nan)
    result[sessions:] = values[: len(values) - sessions]
    return result


def atr_share(prices: AdjustedPrices, window: int) -> FloatArray:
    """Średni prawdziwy zakres dnia jako ułamek ceny zamknięcia."""
    before = shifted(prices.close, 1)
    spread = np.maximum(
        prices.high - prices.low,
        np.maximum(np.abs(prices.high - before), np.abs(prices.low - before)),
    )
    return rolling_mean(spread, window) / prices.close


def relative_strength(close: FloatArray, window: int) -> FloatArray:
    """RSI ze zwykłych średnich, od 0 (same spadki) do 100 (same wzrosty)."""
    change = close - shifted(close, 1)
    missing = np.isnan(change)
    gains = rolling_mean(np.where(missing, np.nan, np.maximum(change, 0.0)), window)
    losses = rolling_mean(np.where(missing, np.nan, np.maximum(-change, 0.0)), window)
    total = gains + losses
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.where(total > 0, 100 * gains / total, np.where(np.isnan(total), np.nan, 50.0))


def column_index(symbols: Sequence[str]) -> dict[str, int]:
    return {symbol: i for i, symbol in enumerate(symbols)}


__all__ = [
    "AdjustedPrices",
    "BoolArray",
    "FloatArray",
    "StockPanel",
    "atr_share",
    "column_index",
    "exponential_mean",
    "previous_extreme",
    "relative_strength",
    "rolling_extreme",
    "rolling_mean",
    "shifted",
]
