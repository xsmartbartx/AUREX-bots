from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, date, datetime, time
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr, ValidationError

from aurex_bots.core import ConfigurationError
from aurex_bots.integration.alpaca import (
    DATA_URL,
    PAPER_URL,
    AlpacaApiError,
    AlpacaDataClient,
    AlpacaHttp,
    AlpacaKeys,
    AlpacaParseError,
    AlpacaTradingClient,
    AlpacaTransportError,
    OrderTicket,
    read_keys,
)

Handler = Callable[[httpx.Request], httpx.Response]

ORDER = {
    "id": "904837e3-3b76-47ec-b432-046db621571b",
    "client_order_id": "ax1",
    "symbol": "AAPL",
    "side": "buy",
    "type": "limit",
    "order_class": "oto",
    "time_in_force": "gtc",
    "status": "partially_filled",
    "qty": "10",
    "filled_qty": "4",
    "filled_avg_price": "101.5",
    "limit_price": "102",
    "stop_price": None,
    "submitted_at": "2026-12-23T14:31:00.123456789Z",
    "filled_at": None,
    "legs": None,
    "pole_dodane_w_przyszlosci": 1,
}


class FakeTime:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds

    def monotonic(self) -> float:
        return self.now


def http(handler: Handler, *, url: str = PAPER_URL, clock: FakeTime | None = None) -> AlpacaHttp:
    clock = clock or FakeTime()
    return AlpacaHttp(
        base_url=url,
        keys=AlpacaKeys(SecretStr("test-id"), SecretStr("test-secret")),
        transport=httpx.MockTransport(handler),
        max_retries=2,
        backoff_s=1.0,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
    )


def trading(handler: Handler, clock: FakeTime | None = None) -> AlpacaTradingClient:
    return AlpacaTradingClient(http(handler, clock=clock))


def replies(*responses: httpx.Response | Exception) -> tuple[Handler, list[httpx.Request]]:
    queue, seen = list(responses), []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        reply = queue.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    return handle, seen


def ticket(**changes: object) -> OrderTicket:
    values: dict[str, object] = {
        "client_order_id": "ax1",
        "symbol": "AAPL",
        "side": "buy",
        "type": "limit",
        "quantity": Decimal(10),
        "limit_price": Decimal("102.00"),
        "stop_loss": Decimal("95.5"),
        "time_in_force": "gtc",
    }
    return OrderTicket.model_validate(values | changes)


# --- transport ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url", ["https://api.alpaca.markets", "https://paper-api.alpaca.markets.example.com", ""]
)
def test_only_paper_and_data_addresses_are_accepted(url: str) -> None:
    with pytest.raises(ConfigurationError, match="paper"):
        AlpacaHttp(base_url=url)


def test_keys_go_only_to_headers_and_stay_out_of_text() -> None:
    handle, seen = replies(httpx.Response(200, json=[]))
    trading(handle).positions()
    assert seen[0].headers["APCA-API-KEY-ID"] == "test-id"
    assert seen[0].headers["APCA-API-SECRET-KEY"] == "test-secret"
    assert "aurex" not in seen[0].headers["User-Agent"].lower()
    assert "test-secret" not in repr(AlpacaKeys(SecretStr("test-id"), SecretStr("test-secret")))


def test_keys_from_files(tmp_path: Path) -> None:
    assert read_keys(tmp_path) is None
    for name in ("alpaca_key_id", "alpaca_secret_key"):
        path = tmp_path / name
        path.write_text("PK-value\n")
        path.chmod(0o600)
        if name == "alpaca_key_id":
            with pytest.raises(ConfigurationError, match="tylko jeden"):
                read_keys(tmp_path)
    keys = read_keys(tmp_path)
    assert keys is not None
    assert keys.key_id.get_secret_value() == "PK-value"


def test_key_of_a_real_money_account_is_refused(tmp_path: Path) -> None:
    for name in ("alpaca_key_id", "alpaca_secret_key"):
        (tmp_path / name).write_text("AK-value\n")
        (tmp_path / name).chmod(0o600)
    with pytest.raises(ConfigurationError, match="nie jest kluczem konta paper") as error:
        read_keys(tmp_path)
    assert "AK-value" not in str(error.value)


def test_reads_are_retried_after_errors_and_spaced() -> None:
    handle, seen = replies(
        httpx.ConnectError("x"), httpx.Response(503), httpx.Response(200, json=[])
    )
    clock = FakeTime()
    assert trading(handle, clock).positions() == ()
    assert len(seen) == 3
    assert clock.sleeps == [1.0, 2.0]


def test_rate_limit_is_retried_also_for_orders() -> None:
    handle, seen = replies(httpx.Response(429), httpx.Response(200, json=ORDER))
    assert trading(handle).submit(ticket()).id == ORDER["id"]
    assert [r.method for r in seen] == ["POST", "POST"]


def test_refusal_carries_the_reason_and_is_not_retried() -> None:
    handle, seen = replies(httpx.Response(403, json={"code": 40310000, "message": "forbidden"}))
    with pytest.raises(AlpacaApiError, match="forbidden") as caught:
        trading(handle).account()
    assert (caught.value.status, caught.value.code) == (403, 40310000)
    assert len(seen) == 1


# --- konto i zlecenia -----------------------------------------------------------------------


def test_uncertain_order_is_looked_up_instead_of_sent_again() -> None:
    handle, seen = replies(httpx.ReadTimeout("x"), httpx.Response(200, json=ORDER))
    assert trading(handle).submit(ticket()).client_order_id == "ax1"
    assert [(r.method, r.url.path) for r in seen] == [
        ("POST", "/v2/orders"),
        ("GET", "/v2/orders:by_client_order_id"),
    ]


def test_uncertain_order_that_never_arrived_is_an_error() -> None:
    handle, _ = replies(httpx.Response(500), httpx.Response(404, json={"message": "not found"}))
    with pytest.raises(AlpacaTransportError):
        trading(handle).submit(ticket())


def test_repeated_identifier_returns_the_first_order() -> None:
    taken = httpx.Response(422, json={"message": "client_order_id must be unique"})
    handle, _ = replies(taken, httpx.Response(200, json=ORDER))
    assert trading(handle).submit(ticket()).id == ORDER["id"]


def test_invalid_order_reports_the_refusal() -> None:
    refused = httpx.Response(422, json={"message": "invalid stop price"})
    handle, _ = replies(refused, httpx.Response(404, json={}))
    with pytest.raises(AlpacaApiError, match="invalid stop price"):
        trading(handle).submit(ticket())


def test_entry_carries_a_stop_loss_kept_by_the_broker() -> None:
    handle, seen = replies(httpx.Response(200, json=ORDER))
    trading(handle).submit(ticket(quantity=Decimal(100)))
    assert json.loads(seen[0].content) == {
        "client_order_id": "ax1",
        "symbol": "AAPL",
        "side": "buy",
        "type": "limit",
        "qty": "100",
        "time_in_force": "gtc",
        "limit_price": "102",
        "order_class": "oto",
        "stop_loss": {"stop_price": "95.5"},
    }


@pytest.mark.parametrize(
    "changes",
    [
        {"limit_price": None},
        {"type": "market"},
        {"type": "stop", "limit_price": None},
        {"type": "stop", "limit_price": None, "stop_price": Decimal(90)},
    ],
)
def test_inconsistent_ticket_is_rejected(changes: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        ticket(**changes)


def test_order_with_legs_and_partial_fill() -> None:
    leg = {**ORDER, "id": "leg", "type": "stop", "side": "sell", "status": "held", "legs": []}
    handle, _ = replies(httpx.Response(200, json=[{**ORDER, "legs": [leg]}]))
    (order,) = trading(handle).open_orders()
    assert order.remaining == Decimal(6)
    assert not order.is_final
    assert [o.id for o in order.flat()] == [ORDER["id"], "leg"]
    assert order.submitted_at == datetime(2026, 12, 23, 14, 31, 0, 123456, tzinfo=UTC)


def test_truncated_order_list_is_an_error() -> None:
    handle, _ = replies(httpx.Response(200, json=[ORDER] * 500))
    with pytest.raises(AlpacaParseError, match="niepełna"):
        trading(handle).open_orders()


def test_parse_error_names_the_field_but_not_the_content() -> None:
    account = {"status": "ACTIVE", "account_number": "PA-TAJNE", "cash": "TAJNE"}
    handle, _ = replies(httpx.Response(200, json=account))
    with pytest.raises(AlpacaParseError, match="cash") as caught:
        trading(handle).account()
    assert "TAJNE" not in str(caught.value)


def test_cancel_reports_an_order_that_is_already_gone() -> None:
    handle, _ = replies(httpx.Response(204), httpx.Response(422, json={"message": "filled"}))
    client = trading(handle)
    assert client.cancel("a") is True
    assert client.cancel("b") is False


def test_close_all_cancels_orders_and_reports_each_position() -> None:
    handle, seen = replies(
        httpx.Response(
            207,
            json=[
                {"symbol": "AAPL", "status": 200, "body": ORDER},
                {"symbol": "TSLA", "status": 403, "body": {"message": "insufficient qty"}},
            ],
        )
    )
    accepted, refused = trading(handle).close_all()
    assert seen[0].url.params["cancel_orders"] == "true"
    assert (accepted.accepted, accepted.reason) == (True, "")
    assert (refused.accepted, refused.reason) == (False, "insufficient qty")


def test_shortened_session_in_new_york_time() -> None:
    raw = [{"date": "2026-12-24", "open": "09:30", "close": "13:00", "settlement_date": "x"}]
    handle, _ = replies(httpx.Response(200, json=raw))
    (session,) = trading(handle).calendar(date(2026, 12, 24), date(2026, 12, 24))
    assert (session.day, session.close) == (date(2026, 12, 24), time(13, 0))
    assert session.closes_at == datetime(2026, 12, 24, 18, 0, tzinfo=UTC)


# --- dane -----------------------------------------------------------------------------------


def test_daily_bars_follow_pages() -> None:
    bar = {"t": "2026-12-22T05:00:00Z", "o": 1.5, "h": 2, "l": 1, "c": 1.75, "v": 100, "n": 3}
    handle, seen = replies(
        httpx.Response(200, json={"bars": {"AAPL": [bar]}, "next_page_token": "dalej"}),
        httpx.Response(200, json={"bars": {"MSFT": [bar]}, "next_page_token": None}),
    )
    client = AlpacaDataClient(http(handle, url=DATA_URL))
    pages = list(
        client.daily_bars(
            ["AAPL", "MSFT"], date(2026, 12, 22), date(2026, 12, 22), adjustment="raw"
        )
    )
    assert [(b.symbol, b.day, b.close) for page in pages for b in page] == [
        ("AAPL", date(2026, 12, 22), 1.75),
        ("MSFT", date(2026, 12, 22), 1.75),
    ]
    assert seen[0].url.params["feed"] == "sip"
    assert [r.url.params.get("page_token") for r in seen] == [None, "dalej"]


def test_malformed_bar_is_a_parse_error() -> None:
    handle, _ = replies(httpx.Response(200, json={"bars": {"AAPL": [{"t": "2026-12-22"}]}}))
    client = AlpacaDataClient(http(handle, url=DATA_URL))
    with pytest.raises(AlpacaParseError):
        list(client.daily_bars(["AAPL"], date(2026, 1, 1), date(2026, 1, 2), adjustment="all"))


def test_latest_quotes_keep_empty_sides_as_zero() -> None:
    quote = {"bp": 0, "ap": 101.25, "t": "2026-12-23T15:00:00.1Z"}
    handle, seen = replies(httpx.Response(200, json={"quotes": {"AAPL": quote}}))
    quotes = AlpacaDataClient(http(handle, url=DATA_URL)).latest_quotes(["AAPL", "BRK.B"])
    assert (quotes["AAPL"].bid, quotes["AAPL"].ask) == (Decimal(0), Decimal("101.25"))
    assert seen[0].url.params["feed"] == "iex"


def test_corporate_actions_of_every_kind() -> None:
    actions = {
        "forward_splits": [
            {"symbol": "NVDA", "ex_date": "2026-12-28", "new_rate": 10, "old_rate": 1}
        ],
        "cash_mergers": [{"acquiree_symbol": "X", "effective_date": "2026-12-29", "rate": 55}],
    }
    handle, _ = replies(httpx.Response(200, json={"corporate_actions": actions}))
    client = AlpacaDataClient(http(handle, url=DATA_URL))
    found = client.corporate_actions(
        ["NVDA", "X"], date(2026, 12, 23), date(2026, 12, 31), types=["forward_split"]
    )
    assert [(a.kind, a.symbol, a.day, a.ratio) for a in found] == [
        ("forward_splits", "NVDA", date(2026, 12, 28), Decimal(10)),
        ("cash_mergers", "X", date(2026, 12, 29), None),
    ]


@pytest.mark.parametrize(
    ("kind", "rates", "ratio"),
    [
        ("reverse_splits", {"new_rate": 1, "old_rate": 50}, "0.02"),
        ("forward_splits", {"new_rate": 3, "old_rate": 2}, "1.5"),
        ("stock_dividends", {"rate": 1.05}, "1.05"),
        ("forward_splits", {"new_rate": 3}, None),
    ],
)
def test_share_ratio_of_a_split(kind: str, rates: dict[str, float], ratio: str | None) -> None:
    row = {"symbol": "X", "ex_date": "2026-12-28", **rates}
    handle, _ = replies(httpx.Response(200, json={"corporate_actions": {kind: [row]}}))
    client = AlpacaDataClient(http(handle, url=DATA_URL))
    days = (date(2026, 12, 23), date(2026, 12, 31))
    if ratio is None:
        with pytest.raises(AlpacaParseError, match="stosunku"):
            client.corporate_actions(["X"], *days, types=["forward_split"])
    else:
        (action,) = client.corporate_actions(["X"], *days, types=["forward_split"])
        assert action.ratio == Decimal(ratio)
