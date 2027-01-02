"""Kolejne identyfikatory zamiast losowych: ten sam backtest daje ten sam zapis."""

from __future__ import annotations

import itertools


class SequentialIds:
    def __init__(self) -> None:
        self._counter = itertools.count(1)

    def __call__(self, prefix: str) -> str:
        return f"{prefix}-{next(self._counter):08d}"


__all__ = ["SequentialIds"]
