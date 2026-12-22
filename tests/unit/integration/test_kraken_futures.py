from __future__ import annotations

import json
import zipfile
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from aurex_bots.integration.kraken import (
    KrakenApiError,
    KrakenFuturesClient,
    KrakenParseError,
    KrakenTransportError,
)
from aurex_bots.integration.kraken.futures import parse_funding_csv, read_funding_archive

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


ARCHIVE = """timestamp,tradeable,absolute_rate,relative_rate
2022-09-29 08:00:00,PF_XBTUSD,0.40,0.00002
2022-09-29 12:00:00,PF_XBTUSD,-0.10,-1.17048958333E-7
2022-09-29 13:00:00,PF_XBTUSD,0.20,0.00001
2022-09-29 15:00:00,PF_XBTUSD,0.30,0.000015
"""


def test_archive_spreads_old_four_hour_periods_over_hours(tmp_path: Path) -> None:
    path = tmp_path / "funding.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("exports/PF_XBTUSD.csv", ARCHIVE)
    rates = read_funding_archive(path, "PF_XBTUSD", PERP)
    # Cztery godziny po 0,40, potem co godzinę; brakująca 14:00 zostaje luką.
    assert [(r.start.hour, r.rate) for r in rates] == [
        *((hour, Decimal("0.40")) for hour in (8, 9, 10, 11)),
        (12, Decimal("-0.10")),
        (13, Decimal("0.20")),
        (15, Decimal("0.30")),
    ]
    assert rates[4].relative_rate == Decimal("-1.17048958333E-7")


def test_damaged_archive_is_reported(tmp_path: Path) -> None:
    path = tmp_path / "funding.zip"
    with pytest.raises(KrakenParseError, match=r"PF_XBTUSD\.csv"):
        read_funding_archive(path, "PF_XBTUSD", PERP)
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("exports/OTHER.csv", ARCHIVE)
    with pytest.raises(KrakenParseError, match=r"PF_XBTUSD\.csv"):
        read_funding_archive(path, "PF_XBTUSD", PERP)
    with pytest.raises(KrakenParseError, match="archiwum"):
        parse_funding_csv("timestamp,other\n2024-01-01 00:00:00,1\n", PERP)
