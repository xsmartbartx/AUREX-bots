from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import httpx
import pytest

from aurex_bots.core import FixedClock
from aurex_bots.integration.kraken import (
    KrakenApiError,
    KrakenParseError,
    KrakenRestClient,
    KrakenTransportError,
)
from tests.unit.integration.conftest import FIXTURES

BTC = "BTC/USD.KRAKEN"
NOW = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)


class FakeTime:
    def __init__(self) -> None:
        self.now = 100.0
        self.sleeps: list[float] = []

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds

    def monotonic(self) -> float:
        return self.now


def fixture_handler(requests: list[httpx.Request]) -> Callable[[httpx.Request], httpx.Response]:
    files = {
        "AssetPairs": "asset_pairs.json",
        "OHLC": "ohlc_60.json",
        "Trades": "trades.json",
        "Ticker": "ticker.json",
    }

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        endpoint = request.url.path.rsplit("/", 1)[-1]
        if endpoint == "Time":
            return httpx.Response(200, json={"error": [], "result": {"unixtime": 1797854400}})
        return httpx.Response(200, content=(FIXTURES / files[endpoint]).read_bytes())

    return handle


def client(handler: Callable[[httpx.Request], httpx.Response], time: FakeTime) -> KrakenRestClient:
    return KrakenRestClient(
        transport=httpx.MockTransport(handler),
        clock=FixedClock(NOW),
        sleep=time.sleep,
        monotonic=time.monotonic,
        backoff_s=1.0,
        max_retries=2,
    )


def test_endpoints_use_altname_and_throttle() -> None:
    requests: list[httpx.Request] = []
    time = FakeTime()
    with client(fixture_handler(requests), time) as kraken:
        assert kraken.server_time() == NOW
        page = kraken.ohlc(BTC, 60, since=123)
        trades = kraken.trades(BTC, since="1797843600000000000")
        quote = kraken.ticker(BTC)
    assert len(page.candles) == 4
    assert len(trades.trades) == 3
    assert quote.received_at == NOW
    paths = [r.url.path for r in requests]
    assert paths == [
        "/0/public/Time",
        "/0/public/AssetPairs",
        "/0/public/OHLC",
        "/0/public/Trades",
        "/0/public/Ticker",
    ]
    assert requests[2].url.params["pair"] == "XBTUSD"
    assert requests[2].url.params["since"] == "123"
    assert requests[3].url.params["count"] == "1000"
    # Pięć zapytań bez upływu czasu = cztery odczekania po 1 s.
    assert time.sleeps == [1.0] * 4


def test_registered_pair_skips_asset_pairs() -> None:
    requests: list[httpx.Request] = []
    with client(fixture_handler(requests), FakeTime()) as kraken:
        kraken.register_pair(BTC, "XBTUSD")
        kraken.ohlc(BTC, 60)
    assert [r.url.path for r in requests] == ["/0/public/OHLC"]
    assert "since" not in requests[0].url.params


def test_unknown_instrument() -> None:
    with (
        client(fixture_handler([]), FakeTime()) as kraken,
        pytest.raises(KrakenParseError, match="nie zna"),
    ):
        kraken.ticker("FOO/BAR.KRAKEN")


def test_retries_rate_limit_then_succeeds() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(200, json={"error": ["EAPI:Rate limit exceeded"]})
        if calls == 2:
            return httpx.Response(503)
        return httpx.Response(200, json={"error": [], "result": {"unixtime": 1797854400}})

    time = FakeTime()
    with client(handler, time) as kraken:
        assert kraken.server_time() == NOW
    assert calls == 3
    assert 1.0 in time.sleeps
    assert 2.0 in time.sleeps


def test_non_retryable_api_error_raises_immediately() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json={"error": ["EQuery:Unknown asset pair"]})

    with client(handler, FakeTime()) as kraken, pytest.raises(KrakenApiError):
        kraken.public("Ticker", {"pair": "FOO"})
    assert calls == 1


def test_gives_up_after_retries() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom", request=request)

    with client(handler, FakeTime()) as kraken, pytest.raises(KrakenTransportError, match="3"):
        kraken.public("Time")


def test_rate_limit_exhausted_reraises_api_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"error": ["EAPI:Rate limit exceeded"]})

    with client(handler, FakeTime()) as kraken, pytest.raises(KrakenApiError):
        kraken.public("Time")


@pytest.mark.parametrize(
    ("response", "error", "match"),
    [
        (httpx.Response(404), KrakenTransportError, "404"),
        (httpx.Response(200, content=b"<html>"), KrakenParseError, "JSON"),
    ],
)
def test_bad_responses(response: httpx.Response, error: type[Exception], match: str) -> None:
    with client(lambda _: response, FakeTime()) as kraken, pytest.raises(error, match=match):
        kraken.public("Time")
