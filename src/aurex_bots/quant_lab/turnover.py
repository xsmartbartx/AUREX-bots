"""Średni obrót dzienny znany w chwili transakcji, potrzebny modelowi poślizgu."""

from __future__ import annotations

import itertools
from bisect import bisect_left
from collections.abc import Sequence
from datetime import datetime, timedelta
from decimal import Decimal

from aurex_bots.core import Candle

ADV_DAYS = 30


class DailyTurnover:
    def __init__(self, daily: Sequence[Candle]) -> None:
        self._ends = [c.end for c in daily]
        turnover = [c.close * c.volume for c in daily]
        self._cumulative = list(itertools.accumulate(turnover, initial=Decimal(0)))

    def average(self, at: datetime) -> Decimal:
        """Średni obrót z 30 ostatnich dób zamkniętych do chwili ``at``."""
        index = bisect_left(self._ends, at + timedelta(microseconds=1))
        first = max(0, index - ADV_DAYS)
        if index == first:
            msg = f"Brak historii obrotu przed {at.isoformat()}"
            raise ValueError(msg)
        return (self._cumulative[index] - self._cumulative[first]) / (index - first)


__all__ = ["ADV_DAYS", "DailyTurnover"]
