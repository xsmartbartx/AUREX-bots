"""Podążanie za trendem z kilku horyzontów (spot: pozycja długa albo gotówka).

Hipoteza, reguły i kryteria oceny: ``docs/strategies/time-series-momentum.md``. Zmiana
reguł lub wartości domyślnych oznacza nową wersję strategii.
"""

from __future__ import annotations

from collections import deque
from decimal import Decimal
from typing import Self

from pydantic import Field, model_validator

from aurex_bots.core import Candle, IntentAction
from aurex_bots.core.models import DomainModel
from aurex_bots.core.types import PositiveAmount
from aurex_bots.processing.indicators import average_true_range
from aurex_bots.strategies.base import Proposal, StrategyContext

_DAY = 86_400


class MomentumParams(DomainModel):
    horizons_days: tuple[int, ...] = Field(default=(30, 90, 180), min_length=1)
    #: Ile horyzontów musi potwierdzać trend, żeby wejść.
    enter_votes: int = Field(default=3, ge=1)
    #: Pozycja jest zamykana, gdy głosów jest najwyżej tyle.
    exit_votes: int = Field(default=1, ge=0)
    atr_days: int = Field(default=20, ge=1)
    stop_atr: PositiveAmount = Decimal(3)

    @model_validator(mode="after")
    def _check(self) -> Self:
        if any(h < 1 for h in self.horizons_days) or len(set(self.horizons_days)) != len(
            self.horizons_days
        ):
            msg = "Horyzonty muszą być dodatnie i różne"
            raise ValueError(msg)
        if not self.exit_votes < self.enter_votes <= len(self.horizons_days):
            msg = "Wymagane: exit_votes < enter_votes <= liczba horyzontów"
            raise ValueError(msg)
        return self


class TimeSeriesMomentum:
    name: str = "time_series_momentum"
    version: str = "0.1.0"
    interval: int = _DAY

    def __init__(self, params: MomentumParams | None = None) -> None:
        self.params = params or MomentumParams()
        self.warmup = max(*self.params.horizons_days, self.params.atr_days) + 1
        self._candles: deque[Candle] = deque(maxlen=self.warmup)
        #: Po stop-lossie wejście jest zablokowane do dnia bez pełnej zgody horyzontów.
        self._entry_blocked = False

    def votes(self) -> int:
        """Liczba horyzontów, w których cena jest wyższa niż na ich początku."""
        close = self._candles[-1].close
        return sum(close > self._candles[-1 - h].close for h in self.params.horizons_days)

    def on_candle(self, candle: Candle, context: StrategyContext) -> Proposal | None:
        if candle.interval != self.interval:
            msg = f"Strategia działa na świecach {self.interval} s, dostała {candle.interval} s"
            raise ValueError(msg)
        if self._candles and candle.start <= self._candles[-1].start:
            msg = f"Świece muszą przychodzić po kolei: {candle.start.isoformat()}"
            raise ValueError(msg)
        self._candles.append(candle)
        if context.stopped_out:
            self._entry_blocked = True
        if len(self._candles) < self.warmup:
            return None

        votes = self.votes()
        total = len(self.params.horizons_days)
        if votes < self.params.enter_votes:
            self._entry_blocked = False
        if context.position_open:
            if votes <= self.params.exit_votes:
                return Proposal(
                    action=IntentAction.CLOSE,
                    rationale=f"trend wygasł: {votes} z {total} horyzontów na plusie",
                )
            return None
        if votes < self.params.enter_votes or self._entry_blocked:
            return None

        atr = average_true_range(tuple(self._candles), self.params.atr_days)
        stop = candle.close - self.params.stop_atr * atr
        if stop <= 0:
            return None  # zmienność tak duża, że sensownego stopu nie ma
        return Proposal(
            action=IntentAction.OPEN,
            stop_loss=stop,
            rationale=(
                f"trend: {votes} z {total} horyzontów na plusie, "
                f"stop {self.params.stop_atr} x ATR({self.params.atr_days})"
            ),
        )


__all__ = ["MomentumParams", "TimeSeriesMomentum"]
