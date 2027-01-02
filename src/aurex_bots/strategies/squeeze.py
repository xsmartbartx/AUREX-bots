"""Wybicie w górę z wąskiego zakresu (spot: pozycja długa albo gotówka).

Hipoteza, reguły i warianty: ``docs/strategies/squeeze-breakout.md``. Zmiana reguł lub
wartości domyślnych oznacza nową wersję strategii.
"""

from __future__ import annotations

from collections import deque
from decimal import Decimal

from pydantic import Field

from aurex_bots.core import Candle
from aurex_bots.core.models import DomainModel
from aurex_bots.core.types import Fraction, PositiveAmount
from aurex_bots.strategies.base import Proposal, StrategyContext
from aurex_bots.strategies.daily import DailyStrategy


class SqueezeParams(DomainModel):
    range_days: int = Field(default=20, ge=2)
    #: Konsolidacja: szerokość zakresu w tej części najniższych z ``squeeze_window`` dni.
    squeeze_quantile: Fraction = Decimal("0.25")
    squeeze_window: int = Field(default=180, ge=2)
    exit_days: int = Field(default=10, ge=1)
    atr_days: int = Field(default=20, ge=1)
    stop_atr: PositiveAmount = Decimal(2)


class SqueezeBreakout(DailyStrategy):
    name = "squeeze_breakout"
    version = "0.1.0"

    def __init__(self, params: SqueezeParams | None = None) -> None:
        self.params = params or SqueezeParams()
        super().__init__(
            # Najpierw range_days świec na pierwszą szerokość, potem okno szerokości, a na
            # końcu świeca wybicia, której własna szerokość nie bierze udziału w decyzji.
            warmup=max(
                self.params.range_days + self.params.squeeze_window,
                self.params.exit_days + 1,
                self.params.atr_days + 1,
            ),
            atr_days=self.params.atr_days,
            stop_atr=self.params.stop_atr,
        )
        #: Szerokości zakresu do dnia poprzedzającego dzisiejszą świecę.
        self._widths: deque[Decimal] = deque(maxlen=self.params.squeeze_window)
        self._today: Decimal | None = None

    def observe(self, context: StrategyContext) -> None:  # noqa: ARG002 - liczy się każda świeca
        if self._today is not None:
            self._widths.append(self._today)
        days = self.params.range_days
        if len(self._candles) >= days:
            window = tuple(self._candles)[-days:]
            spread = max(c.high for c in window) - min(c.low for c in window)
            self._today = spread * days / sum((c.close for c in window), start=Decimal(0))

    def _squeezed(self) -> bool:
        latest = self._widths[-1]
        lower = sum(w < latest for w in self._widths)
        return lower < self.params.squeeze_quantile * len(self._widths)

    def decide(self, candles: tuple[Candle, ...], context: StrategyContext) -> Proposal | None:
        close = candles[-1].close
        if context.position_open:
            if close < min(c.low for c in candles[-1 - self.params.exit_days : -1]):
                return self._close(f"poniżej minimum z {self.params.exit_days} dni")
            return None
        top = max(c.high for c in candles[-1 - self.params.range_days : -1])
        if close <= top or not self._squeezed():
            return None
        return self._open(candles, f"wybicie z wąskiego zakresu {self.params.range_days} dni")


__all__ = ["SqueezeBreakout", "SqueezeParams"]
