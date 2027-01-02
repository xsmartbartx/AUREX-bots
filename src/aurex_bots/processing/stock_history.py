"""Tablica cen akcji z trzech wersji tej samej świecy: surowej, po splitach i po dywidendach.

Splity i dywidendy odczytujemy ze zmiany stosunku tych wersji z dnia na dzień. Poziom korekty
zależy też od zdarzeń późniejszych niż badany okres, a jej zmiana tylko od zdarzenia z tego dnia,
więc nic z przyszłości tu nie wchodzi.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date

import numpy as np

from aurex_bots.processing.stock_panel import FloatArray, StockPanel

#: Alpaca zaokrągla ceny skorygowane; z tego bierze się szum w stosunkach.
_PRICE_ROUNDING = 0.005
#: Mniejszych zmian liczby akcji niż 1% nie uznajemy za split.
_SMALLEST_SPLIT = 0.01
_LARGEST_DENOMINATOR = 100


@dataclass(frozen=True, slots=True)
class HistoryNotes:
    """Co trzeba było poprawić albo pominąć przy budowie tablicy."""

    splits: int
    dividends: int
    #: Świece, w których najwyższa albo najniższa cena nie obejmowała otwarcia i zamknięcia.
    repaired: int
    #: Świece bez obrotu, z ceną zero albo bez wersji skorygowanej.
    dropped: int
    #: Spółki z cenami surowymi, ale bez skorygowanych; w tablicy nie mają żadnej ceny.
    gaps: tuple[str, ...] = ()


def _ratio(step: float, tolerance: float) -> float:
    """Najprostszy ułamek bliski ``step``, np. 3,9998 to 4, a 0,0333 to 1/30."""
    for denominator in range(1, _LARGEST_DENOMINATOR + 1):
        numerator = round(step * denominator)
        if numerator and abs(numerator / denominator / step - 1) <= tolerance:
            return numerator / denominator
    return step


def _splits(raw: Mapping[str, FloatArray], split: Mapping[str, FloatArray]) -> FloatArray:
    """Ile nowych akcji zastępuje jedną starą, w dniu, od którego obowiązuje podział."""
    result = np.ones_like(raw["close"])
    for column in range(result.shape[1]):
        rows = np.flatnonzero(~np.isnan(raw["close"][:, column]))
        if len(rows) < 2:
            continue
        close, volume = raw["close"][rows, column], raw["volume"][rows, column]
        new_close, new_volume = split["close"][rows, column], split["volume"][rows, column]
        # Obrót w sztukach jest dużą liczbą całkowitą, więc zwykle daje dokładniejszy stosunek.
        by_volume, by_price = volume / new_volume, new_close / close
        volume_noise = 1 / np.minimum(volume, new_volume)
        price_noise = _PRICE_ROUNDING / np.minimum(close, new_close)
        steps_volume = by_volume[1:] / by_volume[:-1]
        steps_price = by_price[1:] / by_price[:-1]
        noise_volume = volume_noise[1:] + volume_noise[:-1]
        noise_price = price_noise[1:] + price_noise[:-1]
        better = noise_volume <= noise_price
        step = np.where(better, steps_volume, steps_price)
        noise = np.where(better, noise_volume, noise_price)
        for i in np.flatnonzero(np.abs(step - 1) > _SMALLEST_SPLIT + 2 * noise):
            result[rows[i + 1], column] = _ratio(float(step[i]), max(1e-3, 2 * float(noise[i])))
    return result


def _dividends(
    close: FloatArray, split: FloatArray, split_close: FloatArray, total_close: FloatArray
) -> FloatArray:
    """Dywidendy i wartość wydzielonych spółek w USD na akcję, w dniu bez prawa do nich."""
    result = np.zeros_like(close)
    for column in range(result.shape[1]):
        rows = np.flatnonzero(~np.isnan(close[:, column]))
        if len(rows) < 2:
            continue
        priced, paid = split_close[rows, column], total_close[rows, column]
        level = paid / priced
        noise = _PRICE_ROUNDING / priced + _PRICE_ROUNDING / paid
        drop = 1 - level[:-1] / level[1:]
        found = np.flatnonzero(drop > 1.5 * (noise[1:] + noise[:-1]))
        before = close[rows[found], column]
        now = rows[found + 1]
        result[now, column] = before / split[now, column] * drop[found]
    return result


def build_panel(
    days: Sequence[date],
    symbols: Sequence[str],
    *,
    raw: Mapping[str, FloatArray],
    split: Mapping[str, FloatArray],
    total_close: FloatArray,
    market: FloatArray,
) -> tuple[StockPanel, HistoryNotes]:
    """Składa tablicę badania. ``market`` to indeks z dywidendami w każdej sesji."""
    present = ~np.isnan(raw["close"])
    with np.errstate(invalid="ignore"):
        usable = present & (raw["volume"] > 0) & (split["volume"] > 0) & (total_close > 0)
        for column in ("open", "high", "low", "close"):
            usable &= (raw[column] > 0) & (split[column] > 0)
    clean = {name: np.where(usable, values, np.nan) for name, values in raw.items()}
    adjusted = {name: np.where(usable, values, np.nan) for name, values in split.items()}
    total = np.where(usable, total_close, np.nan)
    high = np.fmax(clean["high"], np.fmax(clean["open"], clean["close"]))
    low = np.fmin(clean["low"], np.fmin(clean["open"], clean["close"]))
    repaired = usable & ((high != clean["high"]) | (low != clean["low"]))
    ratios = _splits(clean, adjusted)
    dividends = _dividends(clean["close"], ratios, adjusted["close"], total)
    panel = StockPanel(
        days=tuple(days),
        symbols=tuple(symbols),
        open=clean["open"],
        high=high,
        low=low,
        close=clean["close"],
        volume=clean["volume"],
        split=ratios,
        dividend=dividends,
        market=market,
    )
    notes = HistoryNotes(
        splits=int((ratios != 1).sum()),
        dividends=int((dividends > 0).sum()),
        repaired=int(repaired.sum()),
        dropped=int((present & ~usable).sum()),
    )
    return panel, notes


__all__ = ["HistoryNotes", "build_panel"]
