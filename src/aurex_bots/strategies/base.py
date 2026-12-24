"""Kontrakt strategii: zamknięta świeca na wejściu, propozycja na wyjściu.

Strategia nie zna giełdy, konta ani wielkości pozycji i nie składa zleceń. Ten sam obiekt
działa w backteście, paper tradingu i na żywo; różni się tylko to, co podaje mu świece.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol

from aurex_bots.core import Candle, Direction, IntentAction


@dataclass(frozen=True, slots=True)
class StrategyContext:
    """To, co strategia wie o swojej pozycji w chwili decyzji."""

    position_open: bool = False
    #: Od poprzedniej decyzji pozycję zamknął stop-loss.
    stopped_out: bool = False
    #: Kierunek pozycji otwartej albo właśnie zamkniętej przez stop-loss.
    direction: Direction = Direction.LONG


@dataclass(frozen=True, slots=True)
class Proposal:
    """Czego chce strategia. Wielkość ustala ``risk``, zlecenie składa ``execution``."""

    action: IntentAction
    rationale: str
    stop_loss: Decimal | None = None
    #: Kierunek otwieranej pozycji. Przy zamknięciu bez znaczenia: host zamyka to, co jest.
    direction: Direction = Direction.LONG

    def __post_init__(self) -> None:
        if (self.action is IntentAction.OPEN) != (self.stop_loss is not None):
            msg = "Stop-loss jest wymagany przy otwarciu i niedozwolony przy zamknięciu"
            raise ValueError(msg)


class Strategy(Protocol):
    name: str
    version: str
    #: Długość świecy decyzyjnej w sekundach.
    interval: int
    #: Ile świec potrzeba przed pierwszą decyzją.
    warmup: int

    def on_candle(self, candle: Candle, context: StrategyContext) -> Proposal | None:
        """Wywoływane po każdej zamkniętej świecy, po kolei, także w okresie rozbiegu."""
        ...


__all__ = ["Proposal", "Strategy", "StrategyContext"]
