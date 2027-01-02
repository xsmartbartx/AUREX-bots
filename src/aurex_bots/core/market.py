"""Modele danych rynkowych: kwotowania, świece, transakcje publiczne i migawka rynku."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Self

from pydantic import Field, model_validator

from aurex_bots.core.enums import OrderSide
from aurex_bots.core.models import DomainModel
from aurex_bots.core.types import (
    Amount,
    InstrumentId,
    NonNegativeAmount,
    PositiveAmount,
    UtcDatetime,
)

_TWO = Decimal(2)


class MarketSnapshot(DomainModel):
    """Najlepsza cena kupna i sprzedaży w chwili decyzji (wejście silnika ryzyka)."""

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


class Quote(DomainModel):
    """Kwotowanie z giełdy. ``received_at`` to czas z naszego zegara."""

    instrument_id: InstrumentId
    bid: PositiveAmount
    bid_size: NonNegativeAmount
    ask: PositiveAmount
    ask_size: NonNegativeAmount
    received_at: UtcDatetime
    exchange_ts: UtcDatetime | None = None

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.bid > self.ask:
            msg = "bid nie może być wyższy niż ask"
            raise ValueError(msg)
        return self

    @property
    def mid(self) -> Decimal:
        return (self.bid + self.ask) / _TWO

    @property
    def half_spread_bps(self) -> Decimal:
        return (self.ask - self.bid) / _TWO / self.mid * Decimal(10_000)


class Candle(DomainModel):
    """Świeca OHLCV. ``start`` jest wyrównany do interwału (w sekundach) od epoki UNIX."""

    instrument_id: InstrumentId
    interval: int = Field(gt=0, description="Długość świecy w sekundach")
    start: UtcDatetime
    open: PositiveAmount
    high: PositiveAmount
    low: PositiveAmount
    close: PositiveAmount
    volume: NonNegativeAmount
    vwap: PositiveAmount | None = None
    trades: int = Field(default=0, ge=0)

    @model_validator(mode="after")
    def _check(self) -> Self:
        if not (self.low <= min(self.open, self.close) and max(self.open, self.close) <= self.high):
            msg = f"Niespójna świeca OHLC o {self.start.isoformat()}"
            raise ValueError(msg)
        if int(self.start.timestamp()) % self.interval != 0 or self.start.microsecond:
            msg = f"Początek świecy {self.start.isoformat()} nie jest wyrównany do interwału"
            raise ValueError(msg)
        return self

    @property
    def end(self) -> datetime:
        return self.start + timedelta(seconds=self.interval)


class FundingRate(DomainModel):
    """Opłata między stronami perpetuala za okres od ``start``. Dodatnia: long płaci shortowi."""

    instrument_id: InstrumentId
    start: UtcDatetime
    #: W walucie kwotowanej za jedną sztukę monety.
    rate: Amount
    #: Ułamek ceny spot.
    relative_rate: Amount


class PublicTrade(DomainModel):
    """Transakcja z publicznego strumienia giełdy (strona = strona agresora)."""

    instrument_id: InstrumentId
    trade_id: int = Field(ge=0)
    price: PositiveAmount
    quantity: PositiveAmount
    side: OrderSide
    ts: UtcDatetime
