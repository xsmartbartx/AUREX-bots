"""Składa wykonania w transakcje (wejście → wyjście) i liczy ich wynik w R."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal

from aurex_bots.core.enums import Direction, OrderSide
from aurex_bots.core.money import ZERO
from aurex_bots.strategy_runtime.fills import RecordedFill


@dataclass(frozen=True, slots=True)
class Trade:
    """Pozycja od otwarcia do pełnego zamknięcia (albo wciąż otwarta)."""

    opened_at: datetime
    closed_at: datetime | None
    quantity: Decimal
    entry_price: Decimal
    exit_price: Decimal | None
    #: Pełny koszt wykonań: opłata, spread i poślizg.
    costs: Decimal
    #: Planowana strata przy stop-lossie razem z opłatami, czyli 1 R.
    planned_risk: Decimal
    exit_kind: str | None
    direction: Direction = Direction.LONG
    #: Finansowanie perpetuala: dodatnie zapłacone, ujemne otrzymane.
    funding: Decimal = ZERO

    @property
    def net_pnl(self) -> Decimal:
        if self.exit_price is None:
            msg = "Transakcja jest jeszcze otwarta"
            raise ValueError(msg)
        change = self.exit_price - self.entry_price
        gross = change if self.direction is Direction.LONG else -change
        return gross * self.quantity - self.costs - self.funding

    @property
    def r_multiple(self) -> Decimal:
        return self.net_pnl / self.planned_risk

    @property
    def net_return(self) -> Decimal:
        """Wynik netto jako ułamek zainwestowanej kwoty."""
        return self.net_pnl / (self.entry_price * self.quantity)


@dataclass(slots=True)
class _Building:
    opened_at: datetime
    stop: Decimal
    planned_entry: Decimal | None
    side: OrderSide
    opened: Decimal = ZERO
    opened_value: Decimal = ZERO
    closed: Decimal = ZERO
    closed_value: Decimal = ZERO
    costs: Decimal = ZERO
    funding: Decimal = ZERO
    closed_at: datetime | None = None
    kinds: list[str] = field(default_factory=list)

    def finish(self, fee_rate: Decimal) -> Trade:
        entry = self.opened_value / self.opened
        planned = entry if self.planned_entry is None else self.planned_entry
        long = self.side is OrderSide.BUY
        distance = planned - self.stop if long else self.stop - planned
        closed = self.closed == self.opened
        return Trade(
            opened_at=self.opened_at,
            closed_at=self.closed_at if closed else None,
            quantity=self.opened,
            entry_price=entry,
            exit_price=self.closed_value / self.closed if closed else None,
            costs=self.costs,
            planned_risk=self.opened * (distance + fee_rate * (planned + self.stop)),
            exit_kind=self.kinds[-1] if closed else None,
            direction=Direction.LONG if long else Direction.SHORT,
            funding=self.funding,
        )


def build_trades(
    fills: Iterable[RecordedFill], *, fee_rate: Decimal
) -> tuple[tuple[Trade, ...], Trade | None]:
    """Zwraca transakcje zamknięte i ewentualną otwartą na końcu okresu."""
    closed: list[Trade] = []
    current: _Building | None = None
    for item in fills:
        fill = item.fill
        if item.kind == "entry":
            if current is None:
                if item.planned_stop is None:
                    msg = f"Wejście {fill.client_order_id} bez planowanego stop-lossa"
                    raise ValueError(msg)
                current = _Building(
                    opened_at=fill.exchange_ts,
                    stop=item.planned_stop,
                    planned_entry=item.planned_entry,
                    side=fill.side,
                )
            elif fill.side is not current.side:
                msg = f"Wejście {fill.client_order_id} przeciw otwartej pozycji"
                raise ValueError(msg)
            current.opened += fill.quantity
            current.opened_value += fill.quantity * fill.price
        else:
            if (
                current is None
                or fill.side is current.side
                or current.closed + fill.quantity > current.opened
            ):
                msg = f"Zamknięcie {fill.client_order_id} bez pokrycia w pozycji"
                raise ValueError(msg)
            current.closed += fill.quantity
            current.closed_value += fill.quantity * fill.price
            current.closed_at = fill.exchange_ts
            current.kinds.append(item.kind)
        current.costs += fill.fee
        current.funding += item.funding
        if current.closed == current.opened:
            closed.append(current.finish(fee_rate))
            current = None
    return tuple(closed), current.finish(fee_rate) if current else None


__all__ = ["Trade", "build_trades"]
