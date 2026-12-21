"""Migawka stanu, na której silnik ryzyka podejmuje decyzję.

Silnik ryzyka niczego nie pobiera sam: dostaje kompletną migawkę stanu konta,
bota i rynku. Dzięki temu jest deterministyczny i testowalny, a ta sama decyzja
zapada w backteście, paper tradingu i na żywo.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Self

from pydantic import model_validator

from aurex_bots.core.enums import KillSwitchLevel, OrderSide
from aurex_bots.core.models import DomainModel
from aurex_bots.core.money import ZERO
from aurex_bots.core.types import (
    Amount,
    Identifier,
    InstrumentId,
    PositiveAmount,
    UtcDatetime,
)

_TWO = Decimal(2)


class MarketSnapshot(DomainModel):
    instrument_id: InstrumentId
    bid: PositiveAmount
    ask: PositiveAmount
    ts: UtcDatetime
    stream_healthy: bool = True

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.bid > self.ask:
            msg = "bid nie może być wyższy niż ask"
            raise ValueError(msg)
        return self

    @property
    def mid(self) -> Decimal:
        return (self.bid + self.ask) / _TWO


class PositionState(DomainModel):
    instrument_id: InstrumentId
    quantity: Amount
    mark_price: PositiveAmount
    multiplier: PositiveAmount = Decimal(1)

    @property
    def notional(self) -> Decimal:
        return abs(self.quantity) * self.mark_price * self.multiplier


class OpenOrderState(DomainModel):
    bot_id: Identifier
    instrument_id: InstrumentId
    side: OrderSide
    price: PositiveAmount
    quantity: PositiveAmount
    multiplier: PositiveAmount = Decimal(1)
    reduce_only: bool = False

    @property
    def notional(self) -> Decimal:
        return self.quantity * self.price * self.multiplier


class BotRiskState(DomainModel):
    bot_id: Identifier
    equity: Amount
    day_start_equity: PositiveAmount
    peak_equity: PositiveAmount
    paused: bool = False
    recent_order_times: tuple[UtcDatetime, ...] = ()


class AccountRiskState(DomainModel):
    account_id: Identifier
    equity: Amount
    day_start_equity: PositiveAmount
    peak_equity: PositiveAmount
    kill_level: KillSwitchLevel = KillSwitchLevel.NONE
    positions: tuple[PositionState, ...] = ()
    open_orders: tuple[OpenOrderState, ...] = ()
    reconciliation_mismatch_since: UtcDatetime | None = None

    @model_validator(mode="after")
    def _check(self) -> Self:
        ids = [p.instrument_id for p in self.positions]
        if len(ids) != len(set(ids)):
            msg = "Jedna pozycja netto na instrument"
            raise ValueError(msg)
        return self

    def position_quantity(self, instrument_id: str) -> Decimal:
        for position in self.positions:
            if position.instrument_id == instrument_id:
                return position.quantity
        return ZERO

    def exposure(self, instrument_ids: tuple[str, ...]) -> Decimal:
        """Nominał pozycji i zleceń otwierających w podanych instrumentach."""
        members = set(instrument_ids)
        positions = sum(
            (p.notional for p in self.positions if p.instrument_id in members), start=ZERO
        )
        orders = sum(
            (
                o.notional
                for o in self.open_orders
                if o.instrument_id in members and not o.reduce_only
            ),
            start=ZERO,
        )
        return positions + orders

    @property
    def gross_exposure(self) -> Decimal:
        """Nominał brutto wszystkich pozycji i zleceń otwierających."""
        positions = sum((p.notional for p in self.positions), start=ZERO)
        orders = sum((o.notional for o in self.open_orders if not o.reduce_only), start=ZERO)
        return positions + orders
