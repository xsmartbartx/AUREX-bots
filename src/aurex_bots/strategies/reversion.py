"""Powrót do średniej w reżimie bocznym (spot: pozycja długa albo gotówka).

Hipoteza, reguły i warianty: ``docs/strategies/range-reversion.md``. Zmiana reguł lub
wartości domyślnych oznacza nową wersję strategii.
"""

from __future__ import annotations

from decimal import Decimal

from pydantic import Field

from aurex_bots.core import Candle
from aurex_bots.core.models import DomainModel
from aurex_bots.core.types import Fraction, PositiveAmount
from aurex_bots.processing.indicators import efficiency_ratio, mean_and_deviation
from aurex_bots.strategies.base import Proposal, StrategyContext
from aurex_bots.strategies.daily import DailyStrategy


class ReversionParams(DomainModel):
    mean_days: int = Field(default=20, ge=2)
    regime_days: int = Field(default=60, ge=2)
    #: Reżim boczny: współczynnik efektywności najwyżej taki.
    max_efficiency: Fraction = Decimal("0.10")
    #: Ile odchyleń poniżej średniej musi zamknąć się dzień.
    entry_sigma: PositiveAmount = Decimal(2)
    max_holding_days: int = Field(default=10, ge=1)
    atr_days: int = Field(default=20, ge=1)
    stop_atr: PositiveAmount = Decimal(3)


class RangeReversion(DailyStrategy):
    name = "range_reversion"
    version = "0.1.0"

    def __init__(self, params: ReversionParams | None = None) -> None:
        self.params = params or ReversionParams()
        super().__init__(
            warmup=max(
                self.params.mean_days, self.params.regime_days + 1, self.params.atr_days + 1
            ),
            atr_days=self.params.atr_days,
            stop_atr=self.params.stop_atr,
        )
        self._held_days = 0
        #: Po stop-lossie wejście jest zablokowane do powrotu ceny do średniej.
        self._entry_blocked = False

    def observe(self, context: StrategyContext) -> None:
        self._held_days = self._held_days + 1 if context.position_open else 0
        if context.stopped_out:
            self._entry_blocked = True

    def decide(self, candles: tuple[Candle, ...], context: StrategyContext) -> Proposal | None:
        closes = [c.close for c in candles]
        close = closes[-1]
        mean, deviation = mean_and_deviation(closes[-self.params.mean_days :])
        if close >= mean:
            self._entry_blocked = False
        if context.position_open:
            return self._exit(close, mean)
        limit = mean - self.params.entry_sigma * deviation
        if self._entry_blocked or deviation == 0 or close > limit:
            return None
        if efficiency_ratio(closes[-1 - self.params.regime_days :]) > self.params.max_efficiency:
            return None
        return self._open(candles, f"{self.params.entry_sigma} odchylenia poniżej średniej")

    def _exit(self, close: Decimal, mean: Decimal) -> Proposal | None:
        if close >= mean:
            return self._close(f"powrót do średniej z {self.params.mean_days} dni")
        if self._held_days >= self.params.max_holding_days:
            return self._close(f"brak powrotu przez {self.params.max_holding_days} dni")
        return None


__all__ = ["RangeReversion", "ReversionParams"]
