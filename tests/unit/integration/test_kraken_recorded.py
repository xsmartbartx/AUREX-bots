"""Test kontraktowy: parsery przyjmują prawdziwe odpowiedzi Krakena (nagranie 21.12.2026)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from aurex_bots.integration.kraken.parsers import (
    decode_json,
    parse_asset_pairs,
    parse_ohlc,
    parse_ticker,
    parse_trades,
    unwrap,
)
from aurex_bots.integration.kraken.ws_messages import UnknownMessage, parse_ws_message
from tests.unit.integration.conftest import FEES, FIXTURES

RECORDED = FIXTURES / "recorded"
BTC = "BTC/USD.KRAKEN"
AT = datetime(2026, 12, 21, 22, 0, tzinfo=UTC)


def result(name: str) -> Any:
    return unwrap(decode_json((RECORDED / name).read_bytes()))


def test_rest_recordings() -> None:
    pairs = parse_asset_pairs(result("asset_pairs.json"), fees=FEES)
    assert {p.instrument.instrument_id for p in pairs} == {BTC, "ETH/USD.KRAKEN"}
    assert all(p.instrument.taker_fee_rate > 0 for p in pairs)

    page = parse_ohlc(result("ohlc_60.json"), BTC, 60)
    assert page.candles
    assert page.partial is not None
    # Kursor last wskazuje ostatnią zamkniętą świecę.
    assert int(page.candles[-1].start.timestamp()) == page.last

    trades = parse_trades(result("trades.json"), BTC).trades
    ids = [t.trade_id for t in trades]
    assert ids == sorted(ids)
    assert [t.ts for t in trades] == sorted(t.ts for t in trades)

    quote = parse_ticker(result("ticker.json"), BTC, received_at=AT)
    assert 0 < quote.half_spread_bps < 10


def test_ws_recordings() -> None:
    lines = (RECORDED / "ws_v2_messages.jsonl").read_text(encoding="utf-8").splitlines()
    events = [parse_ws_message(line, received_at=AT) for line in lines]
    assert not any(isinstance(e, UnknownMessage) for e in events)
    assert {type(e).__name__ for e in events} == {
        "Heartbeat",
        "OhlcEvent",
        "StatusUpdate",
        "SubscriptionResult",
        "TickerEvent",
        "TradeEvent",
    }
