from __future__ import annotations

from decimal import Decimal

import httpx

from aurex_bots.stocks import LiquidationStatus, liquidate
from tests.unit.stocks.fake_alpaca import FakeAlpaca, FakeTime


def run(alpaca: FakeAlpaca, time: FakeTime | None = None):
    time = time or FakeTime()
    return liquidate(alpaca.trading(time), timeout_s=60, sleep=time.sleep, monotonic=time.monotonic)


def test_closes_long_and_short_positions_and_cancels_every_order() -> None:
    alpaca = FakeAlpaca()
    alpaca.hold("AAPL", "10")
    alpaca.hold("TSLA", "-4")
    alpaca.add_order("AAPL", "sell", "10", type="stop", stop_price="90")
    alpaca.add_order("NVDA", "buy", "5", type="limit", limit_price="1")

    result = run(alpaca)

    assert result.status is LiquidationStatus.FLAT
    assert result.closed == ("AAPL", "TSLA")
    assert alpaca.positions == {}
    assert alpaca.live() == []


def test_empty_account_is_flat() -> None:
    result = run(FakeAlpaca())
    assert (result.status, result.closed) == (LiquidationStatus.FLAT, ())


def test_waits_for_fills_instead_of_trusting_accepted_orders() -> None:
    alpaca = FakeAlpaca(fills=False)
    alpaca.hold("AAPL", "10")
    time = FakeTime()

    def fill_after_a_while() -> None:
        if time.now > 1010:
            alpaca.fills = True
            alpaca.match()

    time.on_sleep = fill_after_a_while
    result = run(alpaca, time)
    assert result.status is LiquidationStatus.FLAT
    assert time.now > 1010


def test_accepted_but_never_filled_is_not_reported_as_closed() -> None:
    alpaca = FakeAlpaca(fills=False)
    alpaca.hold("AAPL", "10")
    result = run(alpaca)
    assert result.status is LiquidationStatus.INCOMPLETE
    assert [(p.symbol, p.quantity) for p in result.remaining] == [("AAPL", Decimal(10))]
    assert result.closed == ()


def test_closed_market_leaves_orders_for_the_open() -> None:
    alpaca = FakeAlpaca(is_open=False)
    alpaca.hold("AAPL", "10")
    result = run(alpaca)
    assert result.status is LiquidationStatus.QUEUED
    assert result.next_open is not None
    assert [p.symbol for p in result.remaining] == ["AAPL"]
    assert alpaca.requests.count(("DELETE", "/positions")) == 1

    alpaca.is_open = True
    alpaca.match()
    assert run(alpaca).status is LiquidationStatus.FLAT


def test_refused_position_is_retried_and_named() -> None:
    alpaca = FakeAlpaca()
    alpaca.hold("AAPL", "10")
    refusal = {"symbol": "AAPL", "status": 403, "body": {"message": "insufficient qty"}}
    alpaca.fail_next("DELETE", "/positions", lambda: httpx.Response(207, json=[refusal]))
    assert run(alpaca).status is LiquidationStatus.FLAT
    assert alpaca.requests.count(("DELETE", "/positions")) == 2

    alpaca.hold("AAPL", "10")
    for _ in range(10):
        alpaca.fail_next("DELETE", "/positions", lambda: httpx.Response(207, json=[refusal]))
    result = run(alpaca)
    assert result.status is LiquidationStatus.INCOMPLETE
    assert result.remaining[0].reason == "insufficient qty"


def test_connection_failure_is_retried_until_the_account_is_confirmed_empty() -> None:
    alpaca = FakeAlpaca()
    alpaca.hold("AAPL", "10")
    alpaca.fail_next("DELETE", "/positions")
    alpaca.fail_next("GET", "/positions")
    alpaca.fail_next("GET", "/positions")
    assert run(alpaca).status is LiquidationStatus.FLAT


def test_no_connection_is_incomplete_with_the_reason() -> None:
    alpaca = FakeAlpaca()
    alpaca.hold("AAPL", "10")
    for _ in range(100):
        alpaca.fail_next("DELETE", "/positions")
    result = run(alpaca)
    assert result.status is LiquidationStatus.INCOMPLETE
    assert "ConnectError" in result.error
    assert result.closed == ()


def test_wrong_keys_stop_at_once() -> None:
    alpaca = FakeAlpaca()
    time = FakeTime()
    alpaca.fail_next("DELETE", "/positions", lambda: httpx.Response(401, json={"message": "no"}))
    result = run(alpaca, time)
    assert result.status is LiquidationStatus.INCOMPLETE
    assert "401" in result.error
    assert time.now < 1005


def test_buy_order_placed_during_liquidation_is_also_cancelled() -> None:
    alpaca = FakeAlpaca()
    alpaca.hold("AAPL", "10")
    time = FakeTime()
    client = alpaca.trading(time)
    original = client.positions
    placed = False

    def positions_with_race():
        nonlocal placed
        if not placed:
            placed = True
            alpaca.add_order("NVDA", "buy", "5", type="limit", limit_price="1")
        return original()

    client.positions = positions_with_race  # type: ignore[method-assign]
    result = liquidate(client, timeout_s=60, sleep=time.sleep, monotonic=time.monotonic)
    assert result.status is LiquidationStatus.FLAT
    assert alpaca.live() == []
