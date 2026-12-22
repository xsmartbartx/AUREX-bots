"""Wykonanie zlecenia z kontekstem decyzji, z której powstało."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from aurex_bots.core import Fill


@dataclass(frozen=True, slots=True)
class RecordedFill:
    fill: Fill
    #: ``entry``, ``signal`` (wyjście na sygnał), ``stop`` (stop-loss) albo ``kill_switch``.
    kind: str
    decision_id: str
    planned_stop: Decimal | None
    #: Cena, od której liczono ryzyko decyzji; ``None`` oznacza cenę wykonania.
    planned_entry: Decimal | None = None


__all__ = ["RecordedFill"]
