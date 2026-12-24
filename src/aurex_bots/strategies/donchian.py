"""Podążanie za trendem na kanale Donchiana: na spocie tylko w górę, na perpetualach w obie strony.

Hipotezy, reguły i warianty: ``docs/strategies/donchian-trend.md`` i
``docs/strategies/perpetual-study-2026-12.md``. Zmiana reguł lub wartości domyślnych oznacza
nową wersję strategii.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Self

from pydantic import Field, model_validator

from aurex_bots.core import Candle, Direction
from aurex_bots.core.models import DomainModel
from aurex_bots.core.types import PositiveAmount
from aurex_bots.strategies.base import Proposal, StrategyContext
from aurex_bots.strategies.daily import DailyStrategy


class DonchianParams(DomainModel):
    #: Wejście na zamknięciu wyższym niż wszystkie z tylu poprzednich dni.
    entry_days: int = Field(default=50, ge=2)
    atr_days: int = Field(default=20, ge=1)
    stop_atr: PositiveAmount = Decimal(3)

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.entry_days % 2:
            msg = "Kanał wyjścia to połowa kanału wejścia, więc entry_days musi być parzyste"
            raise ValueError(msg)
        return self

    @property
    def exit_days(self) -> int:
        return self.entry_days // 2


class DonchianTrend(DailyStrategy):
    name = "donchian_trend"
    version = "0.1.0"

    def __init__(self, params: DonchianParams | None = None) -> None:
        self.params = params or DonchianParams()
        super().__init__(
            warmup=max(self.params.entry_days, self.params.atr_days) + 1,
            atr_days=self.params.atr_days,
            stop_atr=self.params.stop_atr,
        )

    def decide(self, candles: tuple[Candle, ...], context: StrategyContext) -> Proposal | None:
        close = candles[-1].close
        if context.position_open:
            floor = min(c.close for c in candles[-1 - self.params.exit_days : -1])
            if close < floor:
                return self._close(f"najniższe zamknięcie od {self.params.exit_days} dni")
            return None
        ceiling = max(c.close for c in candles[-1 - self.params.entry_days : -1])
        if close <= ceiling:
            return None
        return self._open(candles, f"najwyższe zamknięcie od {self.params.entry_days} dni")


class DonchianLongShort(DonchianTrend):
    """Te same kanały i lustrzane reguły dla spadków. Najwyżej jedna decyzja dziennie, więc
    odwrócenie pozycji wymaga nowego sygnału co najmniej dzień po wyjściu."""

    name = "donchian_long_short"
    version = "0.1.0"

    def decide(self, candles: tuple[Candle, ...], context: StrategyContext) -> Proposal | None:
        close = candles[-1].close
        if context.position_open and context.direction is Direction.SHORT:
            ceiling = max(c.close for c in candles[-1 - self.params.exit_days : -1])
            if close > ceiling:
                return self._close(f"najwyższe zamknięcie od {self.params.exit_days} dni")
            return None
        proposal = super().decide(candles, context)
        if proposal is not None or context.position_open:
            return proposal
        floor = min(c.close for c in candles[-1 - self.params.entry_days : -1])
        if close >= floor:
            return None
        return self._open(
            candles, f"najniższe zamknięcie od {self.params.entry_days} dni", Direction.SHORT
        )


__all__ = ["DonchianLongShort", "DonchianParams", "DonchianTrend"]
