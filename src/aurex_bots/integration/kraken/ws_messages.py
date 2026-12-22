"""Wiadomości WebSocket v2 Krakena: budowanie subskrypcji i parsowanie zdarzeń.

Kształt wiadomości według https://docs.kraken.com/api/docs/websocket-v2/ (stan na
12.2026). Liczby w JSON dekodujemy jako ``Decimal``. Funkcje są czyste.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any

from aurex_bots.core import Candle, OrderSide, PublicTrade, Quote, ensure_utc, to_decimal
from aurex_bots.integration.kraken.errors import KrakenParseError
from aurex_bots.integration.kraken.parsers import OHLC_INTERVALS, decode_json
from aurex_bots.integration.kraken.symbols import instrument_id_for

WS_URL = "wss://ws.kraken.com/v2"
_FRACTION = re.compile(r"\.(\d+)")


@dataclass(frozen=True, slots=True)
class Subscription:
    """Subskrypcja kanału publicznego, np. ``ticker`` z ``event_trigger="bbo"``."""

    channel: str
    symbols: tuple[str, ...]
    params: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.symbols:
            msg = "Subskrypcja wymaga co najmniej jednego symbolu"
            raise ValueError(msg)
        if self.channel == "ohlc" and self.params.get("interval") not in OHLC_INTERVALS:
            msg = f"Kanał ohlc wymaga interval z {OHLC_INTERVALS}"
            raise ValueError(msg)

    def message(self, req_id: int | None = None) -> str:
        params: dict[str, Any] = {"channel": self.channel, "symbol": list(self.symbols)}
        params.update(self.params)
        payload: dict[str, Any] = {"method": "subscribe", "params": params}
        if req_id is not None:
            payload["req_id"] = req_id
        return json.dumps(payload)


# --- zdarzenia -------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Heartbeat:
    received_at: datetime


@dataclass(frozen=True, slots=True)
class StatusUpdate:
    system: str
    version: str
    received_at: datetime


@dataclass(frozen=True, slots=True)
class SubscriptionResult:
    channel: str
    symbol: str | None
    success: bool
    error: str | None
    received_at: datetime


@dataclass(frozen=True, slots=True)
class TickerUpdate:
    quote: Quote
    last: Decimal | None


@dataclass(frozen=True, slots=True)
class TickerEvent:
    updates: tuple[TickerUpdate, ...]
    snapshot: bool
    received_at: datetime


@dataclass(frozen=True, slots=True)
class OhlcEvent:
    """Świece z kanału ohlc. Świeca w toku przychodzi wielokrotnie (przy każdej transakcji)."""

    candles: tuple[Candle, ...]
    snapshot: bool
    received_at: datetime


@dataclass(frozen=True, slots=True)
class TradeEvent:
    trades: tuple[PublicTrade, ...]
    snapshot: bool
    received_at: datetime


@dataclass(frozen=True, slots=True)
class UnknownMessage:
    payload: Mapping[str, Any]
    received_at: datetime


WsEvent = (
    Heartbeat
    | StatusUpdate
    | SubscriptionResult
    | TickerEvent
    | OhlcEvent
    | TradeEvent
    | UnknownMessage
)


# --- parsowanie --------------------------------------------------------------------


def parse_rfc3339(value: str) -> datetime:
    """``2026-12-21T12:00:00.123456789Z`` → UTC (nadmiarowe cyfry ułamka są obcinane)."""
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    match = _FRACTION.search(text)
    if match:
        text = f"{text[: match.start()]}.{match[1][:6].ljust(6, '0')}{text[match.end() :]}"
    return ensure_utc(datetime.fromisoformat(text))


def _d(value: Any) -> Decimal:
    return to_decimal(str(value)) if isinstance(value, int) else to_decimal(value)


def _ticker(item: Mapping[str, Any], received_at: datetime) -> TickerUpdate:
    ts = item.get("timestamp")
    quote = Quote(
        instrument_id=instrument_id_for(str(item["symbol"])),
        bid=_d(item["bid"]),
        bid_size=_d(item["bid_qty"]),
        ask=_d(item["ask"]),
        ask_size=_d(item["ask_qty"]),
        received_at=received_at,
        exchange_ts=parse_rfc3339(ts) if ts else None,
    )
    last = item.get("last")
    return TickerUpdate(quote=quote, last=_d(last) if last is not None else None)


def _candle(item: Mapping[str, Any]) -> Candle:
    vwap = _d(item.get("vwap", 0))
    return Candle(
        instrument_id=instrument_id_for(str(item["symbol"])),
        interval=int(item["interval"]) * 60,
        start=parse_rfc3339(str(item["interval_begin"])),
        open=_d(item["open"]),
        high=_d(item["high"]),
        low=_d(item["low"]),
        close=_d(item["close"]),
        volume=_d(item["volume"]),
        vwap=vwap if vwap > 0 else None,
        trades=int(item.get("trades", 0)),
    )


def _trade(item: Mapping[str, Any]) -> PublicTrade:
    return PublicTrade(
        instrument_id=instrument_id_for(str(item["symbol"])),
        trade_id=int(item["trade_id"]),
        price=_d(item["price"]),
        quantity=_d(item["qty"]),
        side=OrderSide(str(item["side"])),
        ts=parse_rfc3339(str(item["timestamp"])),
    )


def _data(payload: Mapping[str, Any]) -> Sequence[Mapping[str, Any]]:
    data = payload.get("data")
    if not isinstance(data, list):
        msg = f"Kanał {payload.get('channel')} bez listy data"
        raise KrakenParseError(msg)
    if not all(isinstance(item, Mapping) for item in data):
        msg = f"Kanał {payload.get('channel')}: element data nie jest obiektem"
        raise KrakenParseError(msg)
    return data


def parse_ws_message(raw: str | bytes, *, received_at: datetime) -> WsEvent:
    """Jedna wiadomość tekstowa WebSocket v2 → zdarzenie. Nieznane wiadomości nie są błędem."""
    try:
        payload = decode_json(raw)
    except ValueError as exc:
        msg = "Wiadomość WebSocket nie jest poprawnym JSON"
        raise KrakenParseError(msg) from exc
    if not isinstance(payload, Mapping):
        msg = "Wiadomość WebSocket nie jest obiektem JSON"
        raise KrakenParseError(msg)
    try:
        return _dispatch(payload, received_at)
    except (KeyError, TypeError, ValueError) as exc:
        msg = f"Niepoprawna wiadomość kanału {payload.get('channel')}: {exc}"
        raise KrakenParseError(msg) from exc


def _subscription(payload: Mapping[str, Any], received_at: datetime) -> WsEvent:
    result = payload.get("result")
    if result is None:
        result = {}
    if not isinstance(result, Mapping):
        msg = "Potwierdzenie subskrypcji: result nie jest obiektem"
        raise KrakenParseError(msg)
    return SubscriptionResult(
        channel=str(result.get("channel", "")),
        # Odmowa nie ma pola result, a symbol podaje na najwyższym poziomie.
        symbol=result.get("symbol") or payload.get("symbol"),
        success=bool(payload.get("success")),
        error=payload.get("error"),
        received_at=received_at,
    )


def _status(payload: Mapping[str, Any], received_at: datetime) -> WsEvent:
    data = _data(payload)
    if not data:
        msg = "Kanał status bez danych"
        raise KrakenParseError(msg)
    info = data[0]
    return StatusUpdate(
        system=str(info.get("system", "")),
        version=str(info.get("version", "")),
        received_at=received_at,
    )


def _channel_event(payload: Mapping[str, Any], received_at: datetime) -> WsEvent:
    channel = payload.get("channel")
    snapshot = payload.get("type") == "snapshot"
    data = _data(payload)
    if channel == "ticker":
        updates = tuple(_ticker(item, received_at) for item in data)
        return TickerEvent(updates=updates, snapshot=snapshot, received_at=received_at)
    if channel == "ohlc":
        candles = tuple(_candle(item) for item in data)
        return OhlcEvent(candles=candles, snapshot=snapshot, received_at=received_at)
    trades = tuple(_trade(item) for item in data)
    return TradeEvent(trades=trades, snapshot=snapshot, received_at=received_at)


def _dispatch(payload: Mapping[str, Any], received_at: datetime) -> WsEvent:
    if payload.get("method") == "subscribe":
        return _subscription(payload, received_at)
    channel = payload.get("channel")
    if channel == "heartbeat":
        return Heartbeat(received_at=received_at)
    if channel == "status":
        return _status(payload, received_at)
    if channel in {"ticker", "ohlc", "trade"}:
        return _channel_event(payload, received_at)
    return UnknownMessage(payload=payload, received_at=received_at)


__all__ = [
    "WS_URL",
    "Heartbeat",
    "OhlcEvent",
    "StatusUpdate",
    "Subscription",
    "SubscriptionResult",
    "TickerEvent",
    "TickerUpdate",
    "TradeEvent",
    "UnknownMessage",
    "WsEvent",
    "parse_rfc3339",
    "parse_ws_message",
]
