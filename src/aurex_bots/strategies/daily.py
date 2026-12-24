"""Wspólna część strategii na świecach dziennych: historia, kolejność i stop-loss z ATR."""

from __future__ import annotations

from collections import deque
from decimal import Decimal

from aurex_bots.core import Candle, Direction, IntentAction
from aurex_bots.processing.indicators import average_true_range
from aurex_bots.strategies.base import Proposal, StrategyContext

DAY = 86_400


class DailyStrategy:
    """Pilnuje świec i rozbiegu; reguły są w :meth:`decide` konkretnej strategii."""

    name: str
    version: str
    interval: int = DAY

    def __init__(self, *, warmup: int, atr_days: int, stop_atr: Decimal) -> None:
        self.warmup = warmup
        self._atr_days = atr_days
        self._stop_atr = stop_atr
        self._candles: deque[Candle] = deque(maxlen=max(warmup, atr_days + 1))

    def on_candle(self, candle: Candle, context: StrategyContext) -> Proposal | None:
        if candle.interval != self.interval:
            msg = f"Strategia działa na świecach {self.interval} s, dostała {candle.interval} s"
            raise ValueError(msg)
        if self._candles and candle.start <= self._candles[-1].start:
            msg = f"Świece muszą przychodzić po kolei: {candle.start.isoformat()}"
            raise ValueError(msg)
        self._candles.append(candle)
        self.observe(context)
        if len(self._candles) < self.warmup:
            return None
        return self.decide(tuple(self._candles), context)

    def observe(self, context: StrategyContext) -> None:
        """Wywoływane po każdej świecy, także w rozbiegu, przed :meth:`decide`."""

    def decide(self, candles: tuple[Candle, ...], context: StrategyContext) -> Proposal | None:
        """Decyzja po ostatniej ze świec ``candles`` (co najmniej ``warmup`` sztuk)."""
        raise NotImplementedError

    def _open(
        self,
        candles: tuple[Candle, ...],
        rationale: str,
        direction: Direction = Direction.LONG,
    ) -> Proposal | None:
        """Wejście ze stop-lossem; ``None``, gdy zmienność nie zostawia miejsca na stop."""
        atr = average_true_range(candles, self._atr_days)
        side = 1 if direction is Direction.LONG else -1
        stop = candles[-1].close - side * self._stop_atr * atr
        if atr == 0 or stop <= 0:
            return None
        return Proposal(
            action=IntentAction.OPEN,
            stop_loss=stop,
            direction=direction,
            rationale=f"{rationale}, stop {self._stop_atr} x ATR({self._atr_days})",
        )

    @staticmethod
    def _close(rationale: str) -> Proposal:
        return Proposal(action=IntentAction.CLOSE, rationale=rationale)


__all__ = ["DailyStrategy"]
