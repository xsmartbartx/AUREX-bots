"""Trend na branżach: kupno przy wybiciu z kanału, sprzedaż na linii, która tylko rośnie.

Reguły według kodu do pracy Zarattiniego i Antonacciego „A Century of Profitable Industry
Trends”. Kanał tworzą dwie pary linii: Donchiana (najwyższe i najniższe zamknięcie) i Keltnera
(średnia wykładnicza plus minus wielokrotność średniej zmiany). Liczy się ta bliższa ceny.

Strategia jest tylko w badaniu. Bot na koncie paper jej nie zna.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar

import numpy as np
from pydantic import Field

from aurex_bots.core.models import DomainModel
from aurex_bots.processing.stock_panel import (
    BoolArray,
    FloatArray,
    StockPanel,
    exponential_mean,
    rolling_extreme,
    rolling_mean,
    shifted,
)
from aurex_bots.strategies.stocks import EntryScan, StockDecision, StockEntry, StockHoldings

#: Stop-loss bliżej niż 1% to szum, a dalej niż 50% nie chroni przed niczym.
_STOP_RANGE = (0.01, 0.50)
#: Po trzech okresach waga pierwszej ceny w średniej wykładniczej spada do 0,25%.
_SETTLING = 3


class IndustryTrendParams(DomainModel):
    slots: int = Field(gt=0)
    entry_days: int = Field(gt=1)
    exit_days: int = Field(gt=1)
    #: Szerokość kanału Keltnera w średnich bezwzględnych zmianach zamknięcia.
    keltner_multiple: float = Field(gt=0)


@dataclass(frozen=True, slots=True)
class _IndustryTrendSignals:
    slots: int
    eligible: BoolArray
    close: FloatArray
    #: Dolna linia z tej samej sesji.
    lower: FloatArray
    #: Górna i dolna linia oraz średnia zmiana z poprzedniej sesji.
    upper_before: FloatArray
    lower_before: FloatArray
    change_before: FloatArray

    def decide(self, row: int, holdings: StockHoldings) -> StockDecision:
        close, lower = self.close[row], self.lower[row]
        exits = {}
        for c, sessions in sorted(holdings.held.items()):
            if np.isnan(close[c]):
                continue  # bez handlu nie ma ani sygnału, ani jak sprzedać
            # Od sesji sygnału, czyli tej przed kupnem; tam dolna linia zawsze jest znana.
            line = np.nanmax(self.lower[max(0, row - sessions) : row + 1, c])
            if close[c] <= line:
                exits[c] = "cena spadła do linii wyjścia"
        upper, change = self.upper_before[row], self.change_before[row]
        with np.errstate(invalid="ignore", divide="ignore"):
            broke = (close >= upper) & (upper > self.lower_before[row]) & (close > lower)
            allowed = broke & self.eligible[row] & (change > 0)
            strength = (close - upper) / change
        allowed[list(holdings.held)] = False
        columns = np.flatnonzero(allowed)
        # Filtru rynku tu nie ma, więc rynek zawsze pozwala kupować.
        scan = EntryScan(
            rising_market=True,
            basket=int(np.count_nonzero(self.eligible[row])),
            signals=tuple(columns.tolist()),
        )
        free = max(0, self.slots - (len(holdings.held) - len(exits)))
        best = columns[np.argsort(-strength[columns], kind="stable")][:free]
        entries = tuple(
            StockEntry(
                column=int(c),
                stop_share=float(np.clip(1 - lower[c] / close[c], *_STOP_RANGE)),
                rationale=f"wybicie {strength[c]:.4g}",
            )
            for c in best
        )
        return StockDecision(exits, entries, scan)


class IndustryTrend:
    """Kupuje branżę, która wybija się w górę, i trzyma ją, dopóki trend trwa."""

    name: ClassVar[str] = "etf_industry_trend"
    version: ClassVar[str] = "0.1.0"

    def __init__(self, params: IndustryTrendParams) -> None:
        self.params = params

    @property
    def warmup(self) -> int:
        return _SETTLING * max(self.params.entry_days, self.params.exit_days) + 1

    def prepare(self, panel: StockPanel, eligible: BoolArray) -> _IndustryTrendSignals:
        p = self.params
        close = panel.adjusted().close
        change = np.abs(close - shifted(close, 1))
        entry_change, exit_change = (rolling_mean(change, n) for n in (p.entry_days, p.exit_days))
        upper = np.minimum(
            rolling_extreme(close, p.entry_days, highest=True),
            exponential_mean(close, p.entry_days) + p.keltner_multiple * entry_change,
        )
        lower = np.maximum(
            rolling_extreme(close, p.exit_days, highest=False),
            exponential_mean(close, p.exit_days) - p.keltner_multiple * exit_change,
        )
        return _IndustryTrendSignals(
            slots=p.slots,
            eligible=eligible,
            close=close,
            lower=lower,
            upper_before=shifted(upper, 1),
            lower_before=shifted(lower, 1),
            change_before=shifted(entry_change, 1),
        )


__all__ = ["IndustryTrend", "IndustryTrendParams"]
