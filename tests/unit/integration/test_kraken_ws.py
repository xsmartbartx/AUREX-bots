from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest
from websockets.asyncio.server import ServerConnection, serve

from aurex_bots.core import FixedClock, OrderSide
from aurex_bots.integration.kraken import (
    Connected,
    Disconnected,
    KrakenParseError,
    KrakenTransportError,
    KrakenWsClient,
    Subscription,
)
from aurex_bots.integration.kraken.ws import StreamEvent
from aurex_bots.integration.kraken.ws_messages import (
    Heartbeat,
    OhlcEvent,
    StatusUpdate,
    SubscriptionResult,
    TickerEvent,
    TradeEvent,
    UnknownMessage,
    parse_rfc3339,
    parse_ws_message,
)
from tests.unit.integration.conftest import FIXTURES

NOW = datetime(2026, 12, 21, 12, 0, 1, tzinfo=UTC)
MESSAGES = (FIXTURES / "ws_v2_messages.jsonl").read_text(encoding="utf-8").splitlines()


def parse(raw: str) -> Any:
    return parse_ws_message(raw, received_at=NOW)


class TestMessages:
    def test_subscription_message(self) -> None:
        sub = Subscription("ohlc", ("BTC/USD", "ETH/USD"), {"interval": 1})
        assert json.loads(sub.message(7)) == {
            "method": "subscribe",
            "params": {"channel": "ohlc", "symbol": ["BTC/USD", "ETH/USD"], "interval": 1},
            "req_id": 7,
        }
        assert "req_id" not in json.loads(Subscription("ticker", ("BTC/USD",)).message())

    @pytest.mark.parametrize(
        ("channel", "symbols", "params"),
        [("ticker", (), {}), ("ohlc", ("BTC/USD",), {"interval": 2})],
    )
    def test_subscription_validation(
        self, channel: str, symbols: tuple[str, ...], params: dict[str, Any]
    ) -> None:
        with pytest.raises(ValueError, match=r"symbol|interval"):
            Subscription(channel, symbols, params)

    def test_fixture_messages(self) -> None:
        events = [parse(line) for line in MESSAGES]
        status, ok, failed, beat, ticker, ohlc, trade, unknown = events
        assert isinstance(status, StatusUpdate)
        assert status.system == "online"
        assert isinstance(ok, SubscriptionResult)
        assert ok.success
        assert ok.symbol == "BTC/USD"
        assert isinstance(failed, SubscriptionResult)
        assert not failed.success
        assert failed.error == "Currency pair not supported"
        assert isinstance(beat, Heartbeat)

        assert isinstance(ticker, TickerEvent)
        assert ticker.snapshot
        (update,) = ticker.updates
        assert update.quote.instrument_id == "BTC/USD.KRAKEN"
        assert update.quote.bid == Decimal("100510.0")
        assert update.quote.ask_size == Decimal("1.25")
        assert update.quote.received_at == NOW
        assert update.quote.exchange_ts == datetime(2026, 12, 21, 12, 0, 0, 123456, tzinfo=UTC)
        assert update.last == Decimal("100510.0")

        assert isinstance(ohlc, OhlcEvent)
        (candle,) = ohlc.candles
        assert candle.interval == 60
        assert candle.start == datetime(2026, 12, 21, 12, 0, tzinfo=UTC)
        assert candle.trades == 12

        assert isinstance(trade, TradeEvent)
        assert trade.trades[0].side is OrderSide.BUY
        assert trade.trades[0].trade_id == 80000010
        assert isinstance(unknown, UnknownMessage)

    @pytest.mark.parametrize(
        "raw",
        [
            "not json",
            "[1, 2]",
            '{"channel": "ticker", "data": {}}',
            '{"channel": "ticker", "data": [{"symbol": "BTC/USD"}]}',
            '{"channel": "ticker", "data": ["BTC/USD"]}',
            '{"channel": "status", "data": []}',
            '{"channel": "status", "data": ["online"]}',
            '{"method": "subscribe", "result": ["ticker"], "success": true}',
        ],
    )
    def test_bad_messages(self, raw: str) -> None:
        with pytest.raises(KrakenParseError):
            parse(raw)

    def test_rejected_subscription_keeps_its_symbol(self) -> None:
        recorded = (FIXTURES / "recorded" / "ws_v2_messages.jsonl").read_text(encoding="utf-8")
        rejected = [
            event
            for event in map(parse, recorded.splitlines())
            if isinstance(event, SubscriptionResult) and not event.success
        ]
        assert [(r.symbol, bool(r.error)) for r in rejected] == [("FOO/BAR", True)]

    def test_rfc3339(self) -> None:
        assert parse_rfc3339("2026-12-21T12:00:00Z") == datetime(2026, 12, 21, 12, tzinfo=UTC)
        assert parse_rfc3339("2026-12-21T13:00:00.5+01:00") == datetime(
            2026, 12, 21, 12, 0, 0, 500000, tzinfo=UTC
        )


async def _collect(client: KrakenWsClient, limit: int) -> list[StreamEvent]:
    events: list[StreamEvent] = []
    async for event in client.events():
        events.append(event)
        if len(events) >= limit:
            break
    return events


def _run_with_server(handler: Any, make_client: Any, limit: int) -> list[StreamEvent]:
    async def main() -> list[StreamEvent]:
        async with serve(handler, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            client = make_client(f"ws://127.0.0.1:{port}")
            client._backoff = lambda attempt: 0.0  # test bez czekania
            return await asyncio.wait_for(_collect(client, limit), timeout=10)

    return asyncio.run(main())


SUBS = (Subscription("ticker", ("BTC/USD",), {"event_trigger": "bbo"}),)


def test_client_subscribes_streams_and_reconnects() -> None:
    received: list[dict[str, Any]] = []
    connections = 0

    async def handler(ws: ServerConnection) -> None:
        nonlocal connections
        connections += 1
        received.append(json.loads(await ws.recv()))
        if connections == 1:
            await ws.send(MESSAGES[0])
            await ws.send(MESSAGES[4])
            await ws.send("garbage")
            await ws.send(MESSAGES[3])
        else:
            await ws.send(MESSAGES[3])
            await ws.wait_closed()

    clients: list[KrakenWsClient] = []

    def make(url: str) -> KrakenWsClient:
        client = KrakenWsClient(SUBS, url=url, clock=FixedClock(NOW))
        clients.append(client)
        return client

    events = _run_with_server(handler, make, limit=7)
    kinds = [type(e).__name__ for e in events]
    assert kinds == [
        "Connected",
        "StatusUpdate",
        "TickerEvent",
        "Heartbeat",
        "Disconnected",
        "Connected",
        "Heartbeat",
    ]
    assert received[0]["params"] == {
        "channel": "ticker",
        "symbol": ["BTC/USD"],
        "event_trigger": "bbo",
    }
    assert received[0]["req_id"] == 1
    assert clients[0].parse_errors == 1
    first = events[0]
    assert isinstance(first, Connected)
    assert first.at == NOW


def test_idle_stream_disconnects_and_gives_up() -> None:
    async def handler(ws: ServerConnection) -> None:
        await ws.recv()
        await ws.wait_closed()

    def make(url: str) -> KrakenWsClient:
        return KrakenWsClient(SUBS, url=url, idle_timeout_s=0.1, max_reconnects=1)

    with pytest.raises(KrakenTransportError, match="1 prób"):
        _run_with_server(handler, make, limit=100)


def test_unreachable_server_reports_disconnect() -> None:
    async def main() -> StreamEvent:
        client = KrakenWsClient(SUBS, url="ws://127.0.0.1:1", open_timeout_s=1)
        async for event in client.events():
            return event
        raise AssertionError

    event = asyncio.run(main())
    assert isinstance(event, Disconnected)
    assert event.attempt == 1


def test_backoff_survives_a_very_long_outage() -> None:
    client = KrakenWsClient([Subscription("ticker", ("BTC/USD",))], max_backoff_s=30)
    assert 0.25 <= client._backoff(1) <= 0.5
    assert 15 <= client._backoff(100_000) <= 30


def test_invalid_url_and_empty_subscriptions() -> None:
    with pytest.raises(ValueError, match="subskrypcję"):
        KrakenWsClient(())

    async def main() -> None:
        async for _ in KrakenWsClient(SUBS, url="http://bad").events():
            pass

    with pytest.raises(KrakenTransportError, match="adres"):
        asyncio.run(main())
