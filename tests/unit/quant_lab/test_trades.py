from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from aurex_bots.core import Direction, Fill, OrderSide
from aurex_bots.quant_lab.trades import build_trades
from aurex_bots.strategy_runtime.fills import RecordedFill

T0 = datetime(2024, 1, 1, tzinfo=UTC)


def fill(
    side: OrderSide,
    quantity: str,
    price: str,
    *,
    hour: int = 0,
    stop: str | None = "90",
    kind: str | None = None,
) -> RecordedFill:
    ts = T0 + timedelta(hours=hour)
    return RecordedFill(
        fill=Fill(
            fill_id=f"f{hour}",
            client_order_id=f"o{hour}",
            instrument_id="BTC/USD.KRAKEN",
            side=side,
            price=Decimal(price),
            quantity=Decimal(quantity),
            fee=Decimal(1),
            fee_currency="USD",
            exchange_ts=ts,
            received_ts=ts,
        ),
        kind=kind or ("entry" if side is OrderSide.BUY else "signal"),
        decision_id="dec-1",
        planned_stop=Decimal(stop) if stop else None,
    )


def test_partial_fills_form_one_trade() -> None:
    fills = [
        fill(OrderSide.BUY, "1", "100", hour=1),
        fill(OrderSide.BUY, "3", "104", hour=2),
        fill(OrderSide.SELL, "2", "120", hour=3),
        fill(OrderSide.SELL, "2", "110", hour=4),
    ]
    (trade,), still_open = build_trades(fills, fee_rate=Decimal("0.01"))
    assert still_open is None
    assert (trade.opened_at, trade.closed_at) == (T0 + timedelta(hours=1), T0 + timedelta(hours=4))
    assert (trade.entry_price, trade.exit_price) == (Decimal(103), Decimal(115))
    assert trade.costs == 4
    assert trade.net_pnl == 4 * 12 - 4
    # 1 R = 4 szt. po (103 - 90 + 1% z 193)
    assert trade.planned_risk == Decimal("59.72")
    assert trade.r_multiple == Decimal(44) / Decimal("59.72")
    assert trade.net_return == Decimal(44) / 412


def test_planned_risk_comes_from_the_decision_when_it_is_known() -> None:
    # Kupno po 80 USD, już pod stop-lossem 90, choć bot liczył ryzyko od 100 USD.
    entry = replace(fill(OrderSide.BUY, "2", "80", hour=1), planned_entry=Decimal(100))
    (trade,), _ = build_trades(
        [entry, fill(OrderSide.SELL, "2", "79", hour=2)], fee_rate=Decimal("0.01")
    )
    assert trade.entry_price == 80
    assert trade.planned_risk == 2 * (Decimal(10) + Decimal("1.9"))
    assert trade.r_multiple == Decimal(-4) / Decimal("23.8")


def test_open_position_is_returned_separately() -> None:
    fills = [fill(OrderSide.BUY, "2", "100"), fill(OrderSide.SELL, "1", "120", hour=1)]
    closed, still_open = build_trades(fills, fee_rate=Decimal(0))
    assert closed == ()
    assert still_open is not None
    assert (still_open.closed_at, still_open.exit_price) == (None, None)
    with pytest.raises(ValueError, match="otwarta"):
        _ = still_open.net_pnl


def test_short_trade_earns_when_the_price_falls_and_funding_is_separate() -> None:
    entry = fill(OrderSide.SELL, "2", "100", hour=1, stop="110", kind="entry")
    partial = fill(OrderSide.BUY, "1", "90", hour=2, stop=None, kind="signal")
    last = fill(OrderSide.BUY, "1", "80", hour=3, stop=None, kind="stop")
    fills = [entry, replace(partial, funding=Decimal("-0.5")), replace(last, funding=Decimal(2))]
    (trade,), still_open = build_trades(fills, fee_rate=Decimal("0.01"))
    assert still_open is None
    assert trade.direction is Direction.SHORT
    assert (trade.entry_price, trade.exit_price, trade.exit_kind) == (100, 85, "stop")
    assert (trade.costs, trade.funding) == (3, Decimal("1.5"))
    assert trade.net_pnl == 2 * 15 - 3 - Decimal("1.5")
    # 1 R = 2 szt. po (110 - 100 + 1% z 210)
    assert trade.planned_risk == Decimal("24.2")


def test_inconsistent_fills_are_an_error() -> None:
    long = fill(OrderSide.BUY, "1", "100")
    with pytest.raises(ValueError, match="przeciw otwartej"):
        build_trades([long, fill(OrderSide.SELL, "1", "100", kind="entry")], fee_rate=Decimal(0))
    with pytest.raises(ValueError, match="bez pokrycia"):
        build_trades([long, fill(OrderSide.BUY, "1", "100", kind="signal")], fee_rate=Decimal(0))
    with pytest.raises(ValueError, match="bez pokrycia"):
        build_trades([fill(OrderSide.SELL, "1", "100")], fee_rate=Decimal(0))
    with pytest.raises(ValueError, match="bez planowanego"):
        build_trades([fill(OrderSide.BUY, "1", "100", stop=None)], fee_rate=Decimal(0))
