"""Składa wykonania w transakcje (wejście → wyjście) i liczy ich wynik w R."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal

from aurex_bots.core.enums import OrderSide
from aurex_bots.core.money import ZERO
from aurex_bots.strategy_runtime.fills import RecordedFill


@dataclass(frozen=True, slots=True)
class Trade:
    """Pozycja długa od otwarcia do pełnego zamknięcia (albo wciąż otwarta)."""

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

    @property
    def net_pnl(self) -> Decimal:
        if self.exit_price is None:
            msg = "Transakcja jest jeszcze otwarta"
            raise ValueError(msg)
        return (self.exit_price - self.entry_price) * self.quantity - self.costs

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
    bought: Decimal = ZERO
    bought_value: Decimal = ZERO
    sold: Decimal = ZERO
    sold_value: Decimal = ZERO
    costs: Decimal = ZERO
    closed_at: datetime | None = None
    kinds: list[str] = field(default_factory=list)

    def finish(self, fee_rate: Decimal) -> Trade:
        entry = self.bought_value / self.bought
        planned = entry if self.planned_entry is None else self.planned_entry
        loss_per_unit = planned - self.stop + fee_rate * (planned + self.stop)
        closed = self.sold == self.bought
        return Trade(
            opened_at=self.opened_at,
            closed_at=self.closed_at if closed else None,
            quantity=self.bought,
            entry_price=entry,
            exit_price=self.sold_value / self.sold if closed else None,
            costs=self.costs,
            planned_risk=self.bought * loss_per_unit,
            exit_kind=self.kinds[-1] if closed else None,
        )


def build_trades(
    fills: Iterable[RecordedFill], *, fee_rate: Decimal
) -> tuple[tuple[Trade, ...], Trade | None]:
    """Zwraca transakcje zamknięte i ewentualną otwartą na końcu okresu."""
    closed: list[Trade] = []
    current: _Building | None = None
    for item in fills:
        fill = item.fill
        if fill.side is OrderSide.BUY:
            if current is None:
                if item.planned_stop is None:
                    msg = f"Wejście {fill.client_order_id} bez planowanego stop-lossa"
                    raise ValueError(msg)
                current = _Building(
                    opened_at=fill.exchange_ts,
                    stop=item.planned_stop,
                    planned_entry=item.planned_entry,
                )
            current.bought += fill.quantity
            current.bought_value += fill.quantity * fill.price
        else:
            if current is None or current.sold + fill.quantity > current.bought:
                msg = f"Sprzedaż {fill.client_order_id} bez pokrycia w pozycji"
                raise ValueError(msg)
            current.sold += fill.quantity
            current.sold_value += fill.quantity * fill.price
            current.closed_at = fill.exchange_ts
            current.kinds.append(item.kind)
        current.costs += fill.fee
        if current.sold == current.bought:
            closed.append(current.finish(fee_rate))
            current = None
    return tuple(closed), current.finish(fee_rate) if current else None


__all__ = ["Trade", "build_trades"]
