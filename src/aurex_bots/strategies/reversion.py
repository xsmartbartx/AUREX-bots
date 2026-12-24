"""Powrót do średniej w reżimie bocznym: na spocie po spadku, na perpetualach też po wzroście.

Hipotezy, reguły i warianty: ``docs/strategies/range-reversion.md`` i
``docs/strategies/perpetual-study-2026-12.md``. Zmiana reguł lub wartości domyślnych oznacza
nową wersję strategii.
"""

from __future__ import annotations

from decimal import Decimal
from typing import ClassVar

from pydantic import Field

from aurex_bots.core import Candle, Direction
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
    #: Ile odchyleń od średniej (na spocie: poniżej niej) musi zamknąć się dzień.
    entry_sigma: PositiveAmount = Decimal(2)
    max_holding_days: int = Field(default=10, ge=1)
    atr_days: int = Field(default=20, ge=1)
    stop_atr: PositiveAmount = Decimal(3)


class RangeReversion(DailyStrategy):
    name = "range_reversion"
    version = "0.1.0"
    #: Czy strategia sprzedaje też po gwałtownym wzroście.
    short_side: ClassVar[bool] = False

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
        #: Kierunek, w którym zadziałał stop-loss. Do powrotu ceny do średniej nie ma wejść.
        self._stopped_side: Direction | None = None

    def observe(self, context: StrategyContext) -> None:
        self._held_days = self._held_days + 1 if context.position_open else 0
        if context.stopped_out:
            self._stopped_side = context.direction

    def decide(self, candles: tuple[Candle, ...], context: StrategyContext) -> Proposal | None:
        closes = [c.close for c in candles]
        close = closes[-1]
        mean, deviation = mean_and_deviation(closes[-self.params.mean_days :])
        if self._stopped_side is not None and _back_at_mean(self._stopped_side, close, mean):
            self._stopped_side = None
        if context.position_open:
            return self._exit(context.direction, close, mean)
        distance = close - mean
        if (
            self._stopped_side is not None
            or deviation == 0
            or abs(distance) < self.params.entry_sigma * deviation
            or (distance > 0 and not self.short_side)
        ):
            return None
        if efficiency_ratio(closes[-1 - self.params.regime_days :]) > self.params.max_efficiency:
            return None
        where, direction = (
            ("powyżej", Direction.SHORT) if distance > 0 else ("poniżej", Direction.LONG)
        )
        rationale = f"{self.params.entry_sigma} odchylenia {where} średniej"
        return self._open(candles, rationale, direction)

    def _exit(self, direction: Direction, close: Decimal, mean: Decimal) -> Proposal | None:
        if _back_at_mean(direction, close, mean):
            return self._close(f"powrót do średniej z {self.params.mean_days} dni")
        if self._held_days >= self.params.max_holding_days:
            return self._close(f"brak powrotu przez {self.params.max_holding_days} dni")
        return None


class ReversionLongShort(RangeReversion):
    """Te same reguły i lustrzane wejście po wzroście."""

    name = "reversion_long_short"
    version = "0.1.0"
    short_side = True


def _back_at_mean(direction: Direction, close: Decimal, mean: Decimal) -> bool:
    return close >= mean if direction is Direction.LONG else close <= mean


__all__ = ["RangeReversion", "ReversionLongShort", "ReversionParams"]
