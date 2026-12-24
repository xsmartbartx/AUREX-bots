from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from aurex_bots.core import Fill, OrderSide
from aurex_bots.processing.pnl import PnlSummary, summarize_pnl

NOW = datetime(2026, 12, 22, tzinfo=UTC)


def fill(side: str, quantity: str, price: str, fee: str = "0", currency: str = "USD") -> Fill:
    return Fill(
        fill_id=f"{side}-{quantity}-{price}",
        client_order_id="o",
        instrument_id="BTC/USD.KRAKEN",
        side=OrderSide(side),
        price=Decimal(price),
        quantity=Decimal(quantity),
        fee=Decimal(fee),
        fee_currency=currency,
        exchange_ts=NOW,
        received_ts=NOW,
    )


def test_average_cost_and_fees() -> None:
    summary = summarize_pnl(
        [
            fill("buy", "1", "100", "1"),
            fill("buy", "1", "200", "2"),
            fill("sell", "0.5", "300", "1.5"),
        ],
        quote_currency="USD",
    )
    assert summary.average_price == 150
    assert summary.quantity == Decimal("1.5")
    assert summary.realized == 75
    assert summary.fees == Decimal("4.5")
    assert summary.unrealized(Decimal(160)) == 15
    assert summary.net(Decimal(160)) == Decimal("85.5")


def test_full_close_leaves_nothing_behind() -> None:
    fills = [fill("buy", "3", "100"), fill("sell", "1", "110"), fill("sell", "2", "90")]
    summary = summarize_pnl(fills, quote_currency="USD")
    assert (summary.quantity, summary.cost_basis, summary.average_price) == (0, 0, None)
    assert summary.realized == -10
    assert summarize_pnl([], quote_currency="USD") == PnlSummary()


def test_impossible_fills_are_errors() -> None:
    with pytest.raises(ValueError, match="większa niż pozycja"):
        summarize_pnl([fill("sell", "1", "100")], quote_currency="USD")
    with pytest.raises(ValueError, match="Opłata"):
        summarize_pnl([fill("buy", "1", "100", currency="BTC")], quote_currency="USD")


moves = st.lists(
    st.tuples(st.integers(-500, 500), st.integers(1, 10_000_000), st.integers(0, 10_000)),
    max_size=30,
)


@given(moves, st.integers(1, 10_000_000))
def test_net_result_equals_change_in_equity(steps: list[tuple[int, int, int]], mark: int) -> None:
    cash = position = Decimal(0)
    fills = []
    for size, cents, fee_cents in steps:
        quantity = Decimal(size).scaleb(-4)
        quantity = max(quantity, -position)
        if quantity == 0:
            continue
        price, fee = Decimal(cents).scaleb(-2), Decimal(fee_cents).scaleb(-2)
        fills.append(
            fill("buy" if quantity > 0 else "sell", str(abs(quantity)), str(price), str(fee))
        )
        cash -= quantity * price + fee
        position += quantity
    price = Decimal(mark).scaleb(-2)
    summary = summarize_pnl(fills, quote_currency="USD")
    assert summary.quantity == position
    assert abs(summary.net(price) - (cash + position * price)) < Decimal("1e-12")
