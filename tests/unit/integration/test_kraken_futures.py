from __future__ import annotations

import json
import zipfile
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from aurex_bots.core import InstrumentType
from aurex_bots.integration.kraken import (
    KrakenApiError,
    KrakenFuturesClient,
    KrakenParseError,
    KrakenTransportError,
)
from aurex_bots.integration.kraken.futures import (
    funding_archive_symbols,
    parse_funding_csv,
    parse_futures_instruments,
    perpetual_id,
    read_funding_archive,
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
        pages = list(kraken.candles("mark", "PF_XBTUSD", PERP, 3600, start=START, end=end))
    found = [c.start for page in pages for c in page]
    assert found == [START + n * HOUR for n in range(1500)]
    assert max(until for _, until in asked) == int((end - HOUR).timestamp())
    assert pages[0][0].open == Decimal("42000.5")


def test_promised_but_empty_page_is_an_error() -> None:
    reply = httpx.Response(200, json={"candles": [], "more_candles": True})
    with client(lambda _: reply) as kraken, pytest.raises(KrakenParseError, match="pusta"):
        list(kraken.candles("mark", "PF_XBTUSD", PERP, 3600, start=START, end=START + HOUR))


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
        list(kraken.candles("mark", "PF_XBTUSD", PERP, 3600, start=START, end=START + HOUR))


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


def test_archive_lists_perpetuals_also_withdrawn_ones(tmp_path: Path) -> None:
    path = tmp_path / "funding.zip"
    with zipfile.ZipFile(path, "w") as archive:
        for name in ("PF_XBTUSD", "PI_XBTUSD", "PF_LUNAUSD"):
            archive.writestr(f"exports/{name}.csv", ARCHIVE)
        archive.writestr("README.txt", "")
    assert funding_archive_symbols(path) == ["PF_LUNAUSD", "PF_XBTUSD"]
    with pytest.raises(KrakenParseError, match="archiwum"):
        funding_archive_symbols(tmp_path / "missing.zip")


def test_contract_names() -> None:
    assert perpetual_id("PF_XBTUSD") == PERP
    assert perpetual_id("PF_1INCHUSD") == "1INCH/USD-PERP.KRAKEN"
    for symbol in ("PI_XBTUSD", "PF_XBTEUR", "PF_USD"):
        with pytest.raises(KrakenParseError, match="nie jest kontraktem"):
            perpetual_id(symbol)


def test_contract_rules_come_from_the_exchange_list() -> None:
    row = {
        "symbol": "PF_XBTUSD",
        "tickSize": 0.5,
        "contractSize": 1,
        "contractValueTradePrecision": 4,
    }
    cheap = row | {"symbol": "PF_PEPEUSD", "tickSize": "1E-10", "contractValueTradePrecision": -3}
    listing = {"result": "success", "instruments": [row, cheap, {"symbol": "PI_XBTUSD"}]}
    reply = httpx.Response(200, json=listing)
    with client(lambda _: reply) as kraken:
        found = parse_futures_instruments(kraken.instruments(), Decimal("0.0005"))
    bitcoin, pepe = found[PERP], found["PEPE/USD-PERP.KRAKEN"]
    assert len(found) == 2
    assert bitcoin.type is InstrumentType.PERPETUAL
    assert (bitcoin.price_increment, bitcoin.min_quantity) == (Decimal("0.5"), Decimal("0.0001"))
    assert bitcoin.taker_fee_rate == Decimal("0.0005")
    assert (pepe.price_increment, pepe.size_increment) == (Decimal("1E-10"), 1000)
    with pytest.raises(KrakenParseError, match="listy kontraktów"):
        parse_futures_instruments({"instruments": [{"symbol": "PF_XBTUSD"}]}, Decimal(0))


def test_daily_trade_candles_use_their_own_path() -> None:
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"candles": [], "more_candles": False})

    end = START + timedelta(days=3)
    with client(handle) as kraken:
        assert list(kraken.candles("trade", "PF_XBTUSD", PERP, 86_400, start=START, end=end)) == [
            []
        ]
    assert seen[0].url.path == "/api/charts/v1/trade/PF_XBTUSD/1d"
    assert int(seen[0].url.params["to"]) == int((end - timedelta(days=1)).timestamp())
