from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx
import pytest

from aurex_bots.integration.kraken import (
    KrakenApiError,
    KrakenFuturesClient,
    KrakenParseError,
    KrakenTransportError,
)

PERP = "BTC/USD-PERP.KRAKEN"
START = datetime(2024, 1, 1, tzinfo=UTC)
HOUR = timedelta(hours=1)

# Kształt z dokumentacji https://docs.kraken.com/api-reference/historical-funding-rates.
FUNDING = b"""{"result": "success", "serverTime": "2024-01-02T00:00:00.000Z", "rates": [
  {"timestamp": "2024-01-01T01:00:00Z", "fundingRate": -0.25, "relativeFundingRate": -5.9E-6},
  {"timestamp": "2024-01-01T00:00:00Z", "fundingRate": 1.2345678901234567,
   "relativeFundingRate": 0.000029}]}"""


def client(handler: Callable[[httpx.Request], httpx.Response]) -> KrakenFuturesClient:
    return KrakenFuturesClient(
        transport=httpx.MockTransport(handler), sleep=lambda _: None, max_retries=1
    )


def candles(first: datetime, count: int) -> list[dict[str, object]]:
    return [
        {
            "time": int((first + n * HOUR).timestamp()) * 1000,
            "open": "42000.5",
            "high": "42100",
            "low": "41900",
            "close": "42050",
            "volume": 0,
        }
        for n in range(count)
    ]


def test_funding_is_exact_and_sorted() -> None:
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, content=FUNDING)

    with client(handle) as kraken:
        rates = kraken.funding("PF_XBTUSD", PERP)
    assert [r.start for r in rates] == [START, START + HOUR]
    assert rates[0].rate == Decimal("1.2345678901234567")
    assert rates[1].relative_rate == Decimal("-0.0000059")
    assert {r.instrument_id for r in rates} == {PERP}
    assert seen[0].url.path == "/derivatives/api/v3/historical-funding-rates"
    assert dict(seen[0].url.params) == {"symbol": "PF_XBTUSD"}


def test_candles_are_fetched_page_by_page_without_overlap() -> None:
    asked: list[tuple[int, int]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        since, until = (int(request.url.params[k]) for k in ("from", "to"))
        asked.append((since, until))
        assert request.url.path == "/api/charts/v1/mark/PF_XBTUSD/1h"
        first = datetime.fromtimestamp(since, tz=UTC)
        wanted = (until - since) // 3600 + 1
        # Giełda oddaje najwyżej 600 świec i jedną ponad zakres.
        rows = candles(first, min(wanted, 600) + (wanted <= 600))
        return httpx.Response(200, json={"candles": rows, "more_candles": wanted > 600})

    end = START + 1500 * HOUR
    with client(handle) as kraken:
        pages = list(kraken.mark_candles("PF_XBTUSD", PERP, start=START, end=end))
    found = [c.start for page in pages for c in page]
    assert found == [START + n * HOUR for n in range(1500)]
    assert max(until for _, until in asked) == int((end - HOUR).timestamp())
    assert pages[0][0].open == Decimal("42000.5")


def test_promised_but_empty_page_is_an_error() -> None:
    reply = httpx.Response(200, json={"candles": [], "more_candles": True})
    with client(lambda _: reply) as kraken, pytest.raises(KrakenParseError, match="pusta"):
        list(kraken.mark_candles("PF_XBTUSD", PERP, start=START, end=START + HOUR))


@pytest.mark.parametrize(
    ("body", "error"),
    [
        ({"result": "error", "error": "invalidArgument: symbol"}, KrakenApiError),
        ({"result": "success"}, KrakenParseError),
        ({"result": "success", "rates": [{"timestamp": "2024-01-01T00:00:00Z"}]}, KrakenParseError),
        ([], KrakenParseError),
    ],
)
def test_bad_answers_are_reported(body: object, error: type[Exception]) -> None:
    reply = httpx.Response(200, content=json.dumps(body))
    with client(lambda _: reply) as kraken, pytest.raises(error):
        kraken.funding("PF_XBTUSD", PERP)


def test_broken_candle_is_reported() -> None:
    row = {**candles(START, 1)[0], "high": "1"}
    reply = httpx.Response(200, json={"candles": [row], "more_candles": False})
    with client(lambda _: reply) as kraken, pytest.raises(KrakenParseError, match="świec"):
        list(kraken.mark_candles("PF_XBTUSD", PERP, start=START, end=START + HOUR))


def test_server_errors_are_retried_then_reported() -> None:
    calls: list[int] = []

    def handle(_: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(503)

    with client(handle) as kraken, pytest.raises(KrakenTransportError, match="2 próbach"):
        kraken.funding("PF_XBTUSD", PERP)
    assert len(calls) == 2
