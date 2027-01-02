"""Kontrakt miejsca wykonania: to samo dla symulacji (paper) i prawdziwej giełdy."""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal
from typing import Protocol

from aurex_bots.core import Fill, Order, OrderSide, OrderStatus, OrderType
from aurex_bots.core.errors import AurexBotsError
from aurex_bots.core.models import DomainModel
from aurex_bots.core.types import (
    InstrumentId,
    NonNegativeAmount,
    PositiveAmount,
    UtcDatetime,
)

OPEN_STATUSES = frozenset(
    {OrderStatus.SUBMITTED, OrderStatus.ACCEPTED, OrderStatus.PARTIALLY_FILLED}
)


class VenueUnavailableError(AurexBotsError):
    """Brak odpowiedzi giełdy. Nie wiadomo, czy polecenie zostało wykonane."""


class VenueOrder(DomainModel):
    """Zlecenie widziane oczami giełdy."""

    client_order_id: str
    instrument_id: InstrumentId
    side: OrderSide
    type: OrderType
    quantity: PositiveAmount
    filled: NonNegativeAmount = Decimal(0)
    price: PositiveAmount | None = None
    stop_price: PositiveAmount | None = None
    reduce_only: bool = False
    status: OrderStatus
    reason: str = ""

    @property
    def is_open(self) -> bool:
        return self.status in OPEN_STATUSES

    @property
    def remaining(self) -> Decimal:
        return self.quantity - self.filled


class VenueState(DomainModel):
    """Stan subkonta po stronie giełdy: gotówka, monety i otwarte zlecenia."""

    as_of: UtcDatetime
    cash: NonNegativeAmount
    position: NonNegativeAmount
    open_orders: tuple[VenueOrder, ...] = ()


class Venue(Protocol):
    """Każda metoda może rzucić :class:`VenueUnavailableError`."""

    def submit(self, order: Order) -> None:
        """Składa zlecenie. Drugie z tym samym ``client_order_id`` niczego nie zmienia."""
        ...

    def cancel(self, client_order_id: str) -> None:
        """Anuluje resztę zlecenia. Nieznane lub zakończone zlecenie to nie błąd."""
        ...

    def order(self, client_order_id: str) -> VenueOrder | None: ...

    def state(self) -> VenueState: ...

    def fills(self, *, after: int) -> Sequence[Fill]:
        """Wykonania subkonta po kolei, z pominięciem pierwszych ``after``."""
        ...


__all__ = ["OPEN_STATUSES", "Venue", "VenueOrder", "VenueState", "VenueUnavailableError"]
