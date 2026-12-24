"""Droga świeca → strategia → risk → zlecenie na sztucznym wykonaniu."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from aurex_bots.core import (
    Candle,
    ConfigurationError,
    FixedClock,
    Initiator,
    IntentAction,
    KillSwitchLevel,
    MarketSnapshot,
    Order,
    OrderSide,
)
from aurex_bots.strategies import Proposal, StrategyContext
from aurex_bots.strategy_runtime import BotHost, HostJournal, HostMemory
from tests import factories as f

DAY = timedelta(days=1)
START = datetime(2026, 1, 1, tzinfo=UTC)
OPEN = Proposal(action=IntentAction.OPEN, rationale="test", stop_loss=Decimal(90_000))
CLOSE = Proposal(action=IntentAction.CLOSE, rationale="test")


class FakePort:
    def __init__(self, clock: FixedClock) -> None:
        self.clock = clock
        self.cash = Decimal(10_000)
        self.quantity = Decimal(0)
        self.price = Decimal(100_000)
        self.orders: list[Order] = []
        self.calls: list[str] = []
        self.mismatch: datetime | None = None

    def equity(self) -> Decimal:
        return self.cash

    def position_quantity(self) -> Decimal:
        return self.quantity

    def market(self) -> MarketSnapshot:
        return MarketSnapshot(
            instrument_id=f.BTC, bid=self.price, ask=self.price, ts=self.clock.now()
        )

    def submit(self, order: Order) -> None:
        self.calls.append("submit")
        self.orders.append(order)

    def cancel_entries(self) -> None:
        self.calls.append("cancel_entries")

    def cancel_unfilled(self) -> None:
        self.calls.append("cancel")

    def mismatch_since(self) -> datetime | None:
        return self.mismatch


class NextProposal:
    name = "time_series_momentum"
    version = "0.1.0"
    interval = 86_400
    warmup = 1

    def __init__(self) -> None:
        self.next: Proposal | None = None
        self.contexts: list[StrategyContext] = []

    def on_candle(self, candle: Candle, context: StrategyContext) -> Proposal | None:
        self.contexts.append(context)
        return self.next


class Rig:
    def __init__(self, trade_from: datetime = START, memory: HostMemory | None = None) -> None:
        self.clock = FixedClock(START)
        self.port = FakePort(self.clock)
        self.strategy = NextProposal()
        self.journal = HostJournal()
        self.host = BotHost(
            journal=self.journal,
            bot=f.bot(instruments=["BTCUSD"]),
            instrument=f.instrument(),
            strategy=self.strategy,
            policy=f.policy(),
            port=self.port,
            clock=self.clock,
            trade_from=trade_from,
            id_factory=f.sequential_ids,
            memory=memory,
        )

    def day(self, proposal: Proposal | None = None, *, instrument_id: str = f.BTC) -> None:
        """Zamyka dobę: przesuwa zegar na północ i podaje świecę."""
        start = self.clock.now().replace(hour=0, minute=0)
        self.clock.advance(start + DAY - self.clock.now())
        self.strategy.next = proposal
        price = self.port.price
        self.host.on_candle(
            Candle(
                instrument_id=instrument_id,
                interval=86_400,
                start=start,
                open=price,
                high=price,
                low=price,
                close=price,
                volume=Decimal(1),
            )
        )


def test_order_comes_only_from_approved_risk_decision() -> None:
    rig = Rig()
    rig.day(OPEN)
    (order,) = rig.port.orders
    (decision,) = rig.journal.decisions
    assert decision.approved
    assert order.decision_id == decision.decision_id
    assert order.quantity == decision.quantity
    assert order.protective_stop == Decimal(90_000)
    assert order.side is OrderSide.BUY
    # Strata przy stopie razem z opłatami mieści się w 0,5% kapitału bota.
    loss = order.quantity * (Decimal(10_000) + Decimal("0.004") * 190_000)
    assert Decimal(49) < loss <= Decimal(50)


def test_rejected_intent_leaves_a_trace_but_no_order() -> None:
    rig = Rig()
    rig.day(Proposal(action=IntentAction.OPEN, rationale="test", stop_loss=Decimal(110_000)))
    assert rig.port.orders == []
    assert [d.approved for d in rig.journal.decisions] == [False]


def test_lasting_mismatch_with_the_exchange_pauses_the_account() -> None:
    rig = Rig()
    rig.port.mismatch = rig.clock.now()
    rig.host.on_price()
    assert rig.host.kill_switch.account_level is KillSwitchLevel.NONE  # chwilowa różnica
    rig.clock.advance(timedelta(minutes=5))
    rig.host.on_price()
    assert rig.host.kill_switch.account_level is KillSwitchLevel.PAUSE_ACCOUNT
    # Po wyrównaniu pauza zostaje, dopóki właściciel jej nie zdejmie.
    rig.port.mismatch = None
    rig.day(OPEN)
    assert rig.port.orders == []


def test_close_sells_whole_position() -> None:
    rig = Rig()
    rig.port.quantity = Decimal("0.02")
    rig.day(CLOSE)
    (order,) = rig.port.orders
    assert (order.side, order.quantity, order.reduce_only) == (
        OrderSide.SELL,
        Decimal("0.02"),
        True,
    )
    assert rig.strategy.contexts[-1].position_open


def test_unfilled_orders_are_cancelled_before_a_new_decision() -> None:
    rig = Rig()
    rig.day(OPEN)
    assert rig.port.calls == ["cancel", "submit"]


def test_stop_is_reported_to_strategy_exactly_once() -> None:
    rig = Rig()
    rig.host.on_stop_filled()
    rig.day()
    rig.day()
    assert [c.stopped_out for c in rig.strategy.contexts] == [True, False]


def test_warmup_feeds_strategy_without_trading() -> None:
    rig = Rig(trade_from=START + 3 * DAY)
    rig.day(OPEN)
    rig.day(OPEN)
    assert len(rig.strategy.contexts) == 2
    assert rig.port.orders == []
    assert rig.journal.equity == []
    rig.day(OPEN)
    assert len(rig.port.orders) == 1


def test_daily_equity_and_exposure_are_recorded() -> None:
    rig = Rig()
    rig.port.quantity = Decimal("0.02")
    rig.day()
    (point,) = rig.journal.equity
    assert (point.ts, point.equity, point.exposure) == (START + DAY, 10_000, 2_000)


def test_drawdown_pauses_bot_and_blocks_new_entries() -> None:
    rig = Rig()
    rig.day()
    rig.port.cash = Decimal(8_900)  # ponad 10% od szczytu
    rig.day(OPEN)
    assert rig.port.orders == []
    assert rig.host.kill_switch.is_bot_paused("trend-btc-01")
    rig.day(OPEN)
    assert rig.port.orders == []


def test_flatten_closes_position_even_without_a_signal() -> None:
    rig = Rig()
    rig.port.quantity = Decimal("0.02")
    rig.host.kill_switch.engage_account(
        KillSwitchLevel.FLATTEN, trigger="test", initiator=Initiator.USER_CONSOLE
    )
    rig.day()
    (order,) = rig.port.orders
    assert order.side is OrderSide.SELL
    rig.port.quantity = Decimal(0)
    rig.day(OPEN)
    assert len(rig.port.orders) == 1


def test_drawdown_between_decisions_pauses_bot_at_once() -> None:
    """Obsunięcie, które odrobi się przed kolejną decyzją, też zatrzymuje bota."""
    rig = Rig()
    rig.host.on_price()
    rig.clock.advance(timedelta(hours=1))
    rig.port.cash = Decimal(8_900)
    rig.host.on_price()
    assert rig.host.kill_switch.is_bot_paused("trend-btc-01")
    rig.port.cash = Decimal(10_000)
    rig.day(OPEN)
    assert rig.port.orders == []


def test_account_drawdown_closes_position_without_waiting_for_a_decision() -> None:
    rig = Rig()
    rig.host.on_price()
    rig.port.quantity = Decimal("0.02")
    rig.port.cash = Decimal(8_400)  # ponad 15% od szczytu
    rig.clock.advance(timedelta(hours=1))
    rig.host.on_price()
    (order,) = rig.port.orders
    assert (order.side, order.quantity) == (OrderSide.SELL, Decimal("0.02"))
    assert rig.journal.forced_exits == {order.decision_id}
    # Ta sama chwila nie wysyła drugiego zlecenia, następna ponawia niewykonane.
    rig.host.on_price()
    assert len(rig.port.orders) == 1
    rig.clock.advance(timedelta(hours=1))
    rig.host.on_price()
    assert len(rig.port.orders) == 2


def test_flatten_at_midnight_is_not_cancelled_by_the_daily_candle() -> None:
    rig = Rig()
    rig.host.on_price()
    rig.port.quantity = Decimal("0.02")
    rig.port.cash = Decimal(8_400)
    rig.day(CLOSE)
    assert len(rig.port.orders) == 1
    assert rig.port.calls == ["cancel", "submit"]


def test_prices_before_the_trading_window_are_ignored() -> None:
    rig = Rig(trade_from=START + 3 * DAY)
    rig.port.cash = Decimal(20_000)
    rig.host.on_price()
    rig.port.cash = Decimal(10_000)
    rig.clock.advance(3 * DAY)
    rig.host.on_price()
    assert rig.host.kill_switch.events == ()


def test_rejects_wrong_strategy_instrument_and_candle() -> None:
    rig = Rig()
    with pytest.raises(ValueError, match="nie należy"):
        rig.day(instrument_id=f.ETH)
    kwargs = {
        "instrument": f.instrument(),
        "policy": f.policy(),
        "port": rig.port,
        "clock": rig.clock,
        "trade_from": START,
    }
    with pytest.raises(ConfigurationError, match="jeden instrument"):
        BotHost(bot=f.bot(), strategy=rig.strategy, **kwargs)  # type: ignore[arg-type]
    other = NextProposal()
    other.version = "9.9.9"
    with pytest.raises(ConfigurationError, match="wymaga"):
        BotHost(bot=f.bot(instruments=["BTCUSD"]), strategy=other, **kwargs)  # type: ignore[arg-type]


def test_rate_limit_remembers_orders_from_before_the_restart() -> None:
    recent = START + DAY - timedelta(seconds=30)
    old = START + DAY - timedelta(seconds=90)
    for moment, orders in ((recent, 0), (old, 1)):
        rig = Rig(memory=HostMemory(order_times=(moment,) * 10))
        rig.day(OPEN)
        assert len(rig.port.orders) == orders


def test_pause_cancels_entries_that_have_not_filled_yet() -> None:
    rig = Rig()
    rig.day(OPEN)
    rig.host.on_price()
    assert "cancel_entries" not in rig.port.calls
    rig.host.kill_switch.engage_account(
        KillSwitchLevel.PAUSE_ACCOUNT, trigger="test", initiator=Initiator.USER_CONSOLE
    )
    rig.host.on_price()
    assert rig.port.calls[-1] == "cancel_entries"
    rig = Rig()
    rig.host.kill_switch.pause_bot("trend-btc-01", trigger="test", initiator=Initiator.USER_CONSOLE)
    rig.host.on_price()
    assert rig.port.calls == ["cancel_entries"]
