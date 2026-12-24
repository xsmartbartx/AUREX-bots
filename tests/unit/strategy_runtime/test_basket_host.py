"""Host koszyka na sztucznym wykonaniu: kolejność, tempo, limity i przycinanie."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from aurex_bots.core import (
    Candle,
    ConfigurationError,
    Direction,
    FixedClock,
    IntentAction,
    KillSwitchLevel,
    MarketSnapshot,
    Order,
    OrderSide,
)
from aurex_bots.risk import OpenOrderState
from aurex_bots.strategies import Proposal, StrategyContext
from aurex_bots.strategy_runtime import HostJournal
from aurex_bots.strategy_runtime.basket import BasketHost, BasketSettings
from tests import factories as f

DAY = timedelta(days=1)
MINUTE = timedelta(minutes=1)
START = datetime(2026, 1, 1, tzinfo=UTC)
COINS = tuple(f"C{n:02d}" for n in range(12))
OPEN = Proposal(action=IntentAction.OPEN, rationale="test", stop_loss=Decimal(90))
SHORT = Proposal(
    action=IntentAction.OPEN,
    rationale="test",
    stop_loss=Decimal(110),
    direction=Direction.SHORT,
)
CLOSE = Proposal(action=IntentAction.CLOSE, rationale="test")


def coin(name: str) -> str:
    return f"{name}/USD.KRAKEN"


class FakePort:
    """Wszystko kosztuje 100 USD, a zlecenia tylko się zapisują."""

    def __init__(self, clock: FixedClock) -> None:
        self.clock = clock
        self.capital = Decimal(10_000)
        self.held: dict[str, Decimal] = {}
        self.prices: dict[str, Decimal] = {}
        self.entries: tuple[OpenOrderState, ...] = ()
        self.orders: list[Order] = []
        self.calls: list[str] = []

    def equity(self) -> Decimal:
        return self.capital

    def positions(self) -> Mapping[str, Decimal]:
        return dict(self.held)

    def open_entries(self) -> tuple[OpenOrderState, ...]:
        return self.entries

    def market(self, instrument_id: str) -> MarketSnapshot:
        price = self.prices.get(instrument_id, Decimal(100))
        return MarketSnapshot(
            instrument_id=instrument_id, bid=price, ask=price, ts=self.clock.now()
        )

    def submit(self, order: Order) -> None:
        self.orders.append(order)

    def cancel_entries(self) -> None:
        self.calls.append("cancel_entries")

    def cancel_unfilled(self) -> None:
        self.calls.append("cancel_unfilled")

    def mismatch_since(self) -> datetime | None:
        return None


class NextProposal:
    name = "donchian_trend"
    version = "0.1.0"
    interval = 86_400
    warmup = 1

    def __init__(self) -> None:
        self.next: Proposal | None = None
        self.contexts: list[StrategyContext] = []

    def on_candle(self, candle: Candle, context: StrategyContext) -> Proposal | None:
        self.contexts.append(context)
        return self.next


def candle(instrument_id: str, start: datetime) -> Candle:
    price = Decimal(100)
    return Candle(
        instrument_id=instrument_id,
        interval=86_400,
        start=start,
        open=price,
        high=price,
        low=price,
        close=price,
        volume=Decimal(1),
    )


class Rig:
    def __init__(self, *, trade_from: datetime = START, **overrides: Any) -> None:
        self.clock = FixedClock(START)
        self.port = FakePort(self.clock)
        self.journal = HostJournal()
        ids = [coin(c) for c in COINS]
        self.strategies = {i: NextProposal() for i in ids}
        options: dict[str, Any] = {
            "bot": f.bot(
                strategy="donchian_trend",
                instruments=[i.partition(".")[0] for i in ids],
                risk={
                    "risk_per_trade_pct": "0.25",
                    "daily_loss_limit_pct": "2",
                    "max_drawdown_pct": "10",
                    "max_effective_leverage": "2",
                    "max_orders_per_minute": 10,
                },
            ),
            "instruments": {
                i: f.instrument(
                    instrument_id=i,
                    symbol=i.partition(".")[0],
                    base_currency=i.partition("/")[0],
                    size_increment="0.01",
                    min_quantity="0.01",
                )
                for i in ids
            },
            "strategies": self.strategies,
            "policy": f.policy({"basket": ids}),
            "settings": BasketSettings(entry_limit_pct=Decimal("0.5"), trim_above=Decimal("1.2")),
        }
        self.host = BasketHost(
            port=self.port,
            clock=self.clock,
            trade_from=trade_from,
            id_factory=f.sequential_ids,
            journal=self.journal,
            **(options | overrides),
        )

    def day(
        self, proposals: Mapping[str, Proposal], *, eligible: tuple[str, ...] = COINS
    ) -> list[Order]:
        """Zamyka dobę i zwraca zlecenia, które poszły od razu."""
        start = self.clock.now().replace(hour=0, minute=0)
        self.clock.set(start + DAY)
        for name in COINS:
            self.strategies[coin(name)].next = proposals.get(name)
        before = len(self.port.orders)
        self.host.on_day(
            {coin(c): candle(coin(c), start) for c in COINS}, tuple(coin(c) for c in eligible)
        )
        self.host.work()
        return self.port.orders[before:]


def names(orders: list[Order]) -> list[str]:
    return [o.instrument_id.partition("/")[0] for o in orders]


def test_entry_is_sized_by_risk_and_limited_above_the_price() -> None:
    (order,) = Rig().day({"C03": OPEN})
    assert order.side is OrderSide.BUY
    assert order.price == Decimal("100.5")
    assert order.protective_stop == Decimal(90)
    # 0,25% z 10 000 = 25 USD; strata na sztuce: 100,5 - 90 i opłaty 0,4% od obu cen.
    loss = Decimal("10.5") + Decimal("0.004") * Decimal("190.5")
    assert order.quantity == (Decimal(25) / loss).quantize(Decimal("0.01"), "ROUND_FLOOR")


def test_exits_go_first_and_entries_follow_turnover_order() -> None:
    rig = Rig()
    rig.port.held = {coin("C09"): Decimal(1), coin("C02"): Decimal(1)}
    proposals = {"C09": CLOSE, "C02": CLOSE, "C01": OPEN, "C05": OPEN, "C07": OPEN}
    orders = rig.day(proposals, eligible=("C07", "C01", "C05"))
    assert names(orders) == ["C02", "C09", "C07", "C01", "C05"]
    assert [o.reduce_only for o in orders] == [True, True, False, False, False]


def test_pair_outside_the_basket_can_only_be_closed() -> None:
    rig = Rig()
    rig.port.held = {coin("C01"): Decimal(1)}
    orders = rig.day({"C01": CLOSE, "C02": OPEN}, eligible=("C03",))
    assert names(orders) == ["C01"]


def test_open_exposure_stops_at_the_policy_limit() -> None:
    rig = Rig()
    # 24 z dozwolonych 25 sztuk po 100 USD jest już zajęte.
    rig.port.held = {coin("C01"): Decimal(24)}
    orders = rig.day({"C02": OPEN})
    # Zostaje 100 USD, a zlecenie liczy się po cenie granicznej 100,5.
    assert orders[0].quantity == Decimal("0.99")
    rig.port.held = {coin("C01"): Decimal(25)}
    assert rig.day({"C02": OPEN}) == []
    assert not rig.journal.decisions[-1].approved


def test_orders_above_the_minute_limit_wait_for_the_next_minute() -> None:
    rig = Rig()
    rig.port.held = {coin(c): Decimal(1) for c in COINS}
    first = rig.day(dict.fromkeys(COINS, CLOSE))
    assert len(first) == 10
    assert rig.host.pending
    rig.clock.advance(MINUTE)
    rig.host.work()
    assert names(rig.port.orders) == list(COINS)
    assert not rig.host.pending
    assert all(d.approved for d in rig.journal.decisions)


def test_new_day_drops_yesterdays_waiting_orders() -> None:
    rig = Rig()
    rig.port.held = {coin(c): Decimal(1) for c in COINS}
    rig.day(dict.fromkeys(COINS, CLOSE))
    assert rig.day({}) == []
    assert not rig.host.pending
    assert rig.port.calls.count("cancel_unfilled") == 2


def test_trims_every_position_back_to_the_limit() -> None:
    rig = Rig()
    # Łącznie 3200 USD przy limicie 2500 i progu 3000.
    rig.port.held = {coin("C01"): Decimal(24), coin("C02"): Decimal(8)}
    orders = rig.day({})
    assert names(orders) == ["C01", "C02"]
    assert all(o.reduce_only and o.side is OrderSide.SELL for o in orders)
    # Każda maleje o 1 - 2500/3200 = 21,875%.
    assert [o.quantity for o in orders] == [Decimal("5.25"), Decimal("1.75")]


@pytest.mark.parametrize("quantity", [25, 30])
def test_does_not_trim_up_to_the_threshold(quantity: int) -> None:
    rig = Rig()
    rig.port.held = {coin("C01"): Decimal(quantity)}
    assert rig.day({}) == []


def test_trimming_ignores_positions_that_are_closing_anyway() -> None:
    rig = Rig()
    rig.port.held = {coin("C01"): Decimal(24), coin("C02"): Decimal(8)}
    orders = rig.day({"C02": CLOSE})
    assert [(o.instrument_id, o.quantity) for o in orders] == [(coin("C02"), Decimal(8))]


def test_trim_too_small_for_the_exchange_is_skipped() -> None:
    rig = Rig()
    rig.port.held = {coin("C01"): Decimal(31), coin("C02"): Decimal("0.10")}
    orders = rig.day({})
    # Przycięcie C02 to 0,01 sztuki za 1 USD przy minimum 5 USD.
    assert names(orders) == ["C01"]


def test_stop_is_reported_to_that_strategy_exactly_once() -> None:
    rig = Rig()
    rig.host.on_stop_filled(coin("C01"), Direction.LONG)
    rig.day({})
    rig.day({})
    assert [c.stopped_out for c in rig.strategies[coin("C01")].contexts] == [True, False]
    assert [c.stopped_out for c in rig.strategies[coin("C02")].contexts] == [False, False]


def perpetual_rig() -> Rig:
    ids = [coin(c) for c in COINS]
    return Rig(
        instruments={
            i: f.instrument(
                instrument_id=i,
                symbol=i.partition(".")[0],
                base_currency=i.partition("/")[0],
                type="perpetual",
                size_increment="0.01",
                min_quantity="0.01",
            )
            for i in ids
        }
    )


def test_short_entry_mirrors_the_long_one() -> None:
    (order,) = perpetual_rig().day({"C03": SHORT})
    assert order.side is OrderSide.SELL
    assert order.price == Decimal("99.5")
    assert order.protective_stop == Decimal(110)
    loss = Decimal("10.5") + Decimal("0.004") * Decimal("209.5")
    assert order.quantity == (Decimal(25) / loss).quantize(Decimal("0.01"), "ROUND_FLOOR")


def test_short_is_refused_on_spot() -> None:
    rig = Rig()
    assert rig.day({"C03": SHORT}) == []
    (decision,) = rig.journal.decisions
    assert [c.name for c in decision.checks if not c.passed] == ["short_allowed"]


def test_shorts_are_bought_back_and_share_one_exposure_limit() -> None:
    rig = perpetual_rig()
    # Długa i krótka nie znoszą się: 3200 USD ekspozycji przy limicie 2500 i progu 3000.
    rig.port.held = {coin("C01"): Decimal(24), coin("C02"): Decimal(-8)}
    orders = rig.day({})
    assert [(o.side, o.quantity) for o in orders] == [
        (OrderSide.SELL, Decimal("5.25")),
        (OrderSide.BUY, Decimal("1.75")),
    ]
    assert rig.journal.equity[-1].exposure == 3200
    (order,) = rig.day({"C02": CLOSE})
    assert (order.side, order.quantity, order.reduce_only) == (OrderSide.BUY, 8, True)
    contexts = rig.strategies[coin("C02")].contexts
    assert [(c.position_open, c.direction) for c in contexts] == [(True, Direction.SHORT)] * 2


def test_stop_direction_reaches_the_strategy() -> None:
    rig = perpetual_rig()
    rig.host.on_stop_filled(coin("C01"), Direction.SHORT)
    rig.day({})
    (context,) = rig.strategies[coin("C01")].contexts
    assert (context.stopped_out, context.direction) == (True, Direction.SHORT)


def test_warmup_feeds_strategies_without_trading() -> None:
    rig = Rig(trade_from=START + 3 * DAY)
    assert rig.day({"C01": OPEN}) == []
    assert rig.day({"C01": OPEN}) == []
    assert rig.journal.equity == []
    assert len(rig.day({"C01": OPEN})) == 1
    assert len(rig.strategies[coin("C01")].contexts) == 3


def test_drawdown_pauses_the_bot_and_blocks_entries_but_not_exits() -> None:
    rig = Rig()
    rig.day({})
    rig.port.capital = Decimal(8_950)
    rig.host.on_prices()
    assert rig.port.calls[-1] == "cancel_entries"
    rig.port.held = {coin("C01"): Decimal(1)}
    orders = rig.day({"C01": CLOSE, "C02": OPEN})
    assert names(orders) == ["C01"]


def test_account_drawdown_sells_everything_until_it_succeeds() -> None:
    rig = Rig()
    rig.day({})
    rig.port.held = {coin("C01"): Decimal(2), coin("C02"): Decimal(3)}
    rig.port.capital = Decimal(8_000)
    rig.host.on_prices()
    assert rig.host.kill_switch.account_level is KillSwitchLevel.FLATTEN
    rig.host.work()
    assert [o.quantity for o in rig.port.orders] == [Decimal(2), Decimal(3)]
    assert {o.decision_id for o in rig.port.orders} == rig.journal.forced_exits
    # Zlecenia mają minutę na wykonanie, zanim host złoży następne.
    rig.host.on_prices()
    assert not rig.host.pending
    rig.clock.advance(MINUTE)
    rig.port.held = {coin("C02"): Decimal(1)}
    rig.host.on_prices()
    rig.host.work()
    assert [(o.instrument_id, o.quantity) for o in rig.port.orders[2:]] == [
        (coin("C02"), Decimal(1))
    ]
    # Dzienna świeca nie anuluje zamykania i niczego nie otwiera.
    rig.port.held = {}
    assert rig.day({"C03": OPEN}) == []


def test_daily_equity_and_exposure_are_recorded() -> None:
    rig = Rig()
    rig.port.held = {coin("C01"): Decimal(2), coin("C02"): Decimal(3)}
    rig.port.prices = {coin("C02"): Decimal(50)}
    rig.day({})
    (point,) = rig.journal.equity
    assert (point.ts, point.equity, point.exposure) == (START + DAY, 10_000, 350)


def test_rejects_inconsistent_setup() -> None:
    ids = [coin(c) for c in COINS]
    with pytest.raises(ConfigurationError, match="jedną grupą"):
        Rig(policy=f.policy({"basket": ids[:-1]}))
    with pytest.raises(ConfigurationError, match="reguły handlu"):
        Rig(strategies={i: NextProposal() for i in ids[:-1]})
    with pytest.raises(ConfigurationError, match="wymaga"):
        Rig(bot=f.bot(instruments=[i.partition(".")[0] for i in ids]))
    with pytest.raises(ConfigurationError, match="próg przycinania"):
        BasketSettings(entry_limit_pct=Decimal(0), trim_above=Decimal("0.9"))
    rig = Rig()
    with pytest.raises(ValueError, match="podana jako"):
        rig.host.on_day({coin("C01"): candle(coin("C02"), START)}, ())
