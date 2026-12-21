from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from aurex_bots.core import Fill, OrderSide
from aurex_bots.quant_lab.trades import build_trades
from aurex_bots.strategy_runtime.fills import RecordedFill

T0 = datetime(2024, 1, 1, tzinfo=UTC)


def fill(
    side: OrderSide, quantity: str, price: str, *, hour: int = 0, stop: str | None = "90"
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
        kind="entry" if side is OrderSide.BUY else "signal",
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


def test_open_position_is_returned_separately() -> None:
    fills = [fill(OrderSide.BUY, "2", "100"), fill(OrderSide.SELL, "1", "120", hour=1)]
    closed, still_open = build_trades(fills, fee_rate=Decimal(0))
    assert closed == ()
    assert still_open is not None
    assert (still_open.closed_at, still_open.exit_price) == (None, None)
    with pytest.raises(ValueError, match="otwarta"):
        _ = still_open.net_pnl


def test_inconsistent_fills_are_an_error() -> None:
    with pytest.raises(ValueError, match="bez pokrycia"):
        build_trades([fill(OrderSide.SELL, "1", "100")], fee_rate=Decimal(0))
    with pytest.raises(ValueError, match="bez planowanego"):
        build_trades([fill(OrderSide.BUY, "1", "100", stop=None)], fee_rate=Decimal(0))
