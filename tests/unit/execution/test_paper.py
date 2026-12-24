"""Giełda na niby: ceny, opłaty, stop-loss, częściowe wykonania i trwałość stanu."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from aurex_bots.core import (
    ConfigurationError,
    FixedClock,
    OrderSide,
    OrderStatus,
    OrderType,
    Quote,
)
from aurex_bots.execution import PaperVenue
from tests import factories as f
from tests.unit.execution.helpers import CASH, INSTRUMENT, closing, costs, entry, paper


def quote(
    clock: FixedClock,
    bid: str,
    ask: str | None = None,
    *,
    bid_size: str = "10",
    ask_size: str = "10",
    instrument_id: str = f.BTC,
) -> Quote:
    clock.advance(timedelta(seconds=1))
    return Quote(
        instrument_id=instrument_id,
        bid=Decimal(bid),
        ask=Decimal(ask or bid),
        bid_size=Decimal(bid_size),
        ask_size=Decimal(ask_size),
        received_at=clock.now(),
    )


def stop_order(quantity: str = "0.02", level: str = "95000", decision_id: str = "stop-1"):  # type: ignore[no-untyped-def]
    return closing(
        decision_id, quantity, None, type=OrderType.STOP_MARKET, stop_price=level  # type: ignore[arg-type]
    )  # fmt: skip


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock(f.NOW)


@pytest.fixture
def venue(clock: FixedClock) -> PaperVenue:
    return paper(clock)


def bought(venue: PaperVenue, clock: FixedClock, quantity: str = "0.02") -> None:
    venue.submit(entry("kupno", quantity))
    venue.on_quote(quote(clock, "99990", "100000"))
    assert venue.state().position == Decimal(quantity)


class TestLimit:
    def test_buy_pays_ask_and_taker_fee(self, venue: PaperVenue, clock: FixedClock) -> None:
        venue.submit(entry(price="100500"))
        venue.on_quote(quote(clock, "99990", "100000"))
        (fill,) = venue.fills(after=0)
        assert (fill.price, fill.quantity, fill.side) == (
            Decimal(100_000),
            Decimal("0.02"),
            OrderSide.BUY,
        )
        assert fill.fee == Decimal(8)  # 0,4% z 2000
        state = venue.state()
        assert state.cash == CASH - 2000 - 8
        assert state.position == Decimal("0.02")
        assert state.open_orders == ()
        order = venue.order(entry().client_order_id)
        assert order is not None
        assert (order.status, order.remaining) == (OrderStatus.FILLED, 0)
        assert venue.fills(after=1) == ()

    def test_sell_gets_bid(self, venue: PaperVenue, clock: FixedClock) -> None:
        bought(venue, clock)
        venue.submit(closing(price="98000"))
        venue.on_quote(quote(clock, "99000", "99500"))
        assert venue.fills(after=1)[0].price == Decimal(99_000)
        assert venue.state().position == 0

    def test_waits_for_its_price(self, venue: PaperVenue, clock: FixedClock) -> None:
        venue.submit(entry(price="99000"))
        venue.on_quote(quote(clock, "99400", "99500"))
        assert venue.fills(after=0) == ()
        venue.on_quote(quote(clock, "98900", "99000"))
        assert len(venue.fills(after=0)) == 1

    def test_slippage_is_never_worse_than_the_limit(self, clock: FixedClock) -> None:
        for limit, paid in (("100500", "100100.0"), ("100050", "100050")):
            venue = paper(clock, base_bps="10")  # 0,1%
            venue.submit(entry(price=limit))
            venue.on_quote(quote(clock, "100000"))
            assert venue.fills(after=0)[0].price == Decimal(paid)

    def test_starts_working_after_latency(self, clock: FixedClock) -> None:
        venue = paper(clock, latency_ms=1500)  # type: ignore[arg-type]
        venue.submit(entry())
        venue.on_quote(quote(clock, "100000"))
        assert venue.fills(after=0) == ()
        venue.on_quote(quote(clock, "100000"))
        assert len(venue.fills(after=0)) == 1

    def test_one_quote_fills_at_most_what_is_offered(
        self, venue: PaperVenue, clock: FixedClock
    ) -> None:
        venue.submit(entry(quantity="0.02"))
        venue.on_quote(quote(clock, "100000", ask_size="0.015004"))
        order = venue.order(entry().client_order_id)
        assert order is not None
        assert (order.status, order.filled) == (OrderStatus.PARTIALLY_FILLED, Decimal("0.015"))
        venue.on_quote(quote(clock, "100000", ask_size="0"))
        assert len(venue.fills(after=0)) == 1
        venue.on_quote(quote(clock, "100000", ask_size="0.02"))
        assert [x.quantity for x in venue.fills(after=0)] == [Decimal("0.015"), Decimal("0.005")]

    def test_two_orders_share_the_offered_size(self, venue: PaperVenue, clock: FixedClock) -> None:
        venue.submit(entry("a", "0.02"))
        venue.submit(entry("b", "0.02"))
        venue.on_quote(quote(clock, "100000", ask_size="0.03"))
        assert [x.quantity for x in venue.fills(after=0)] == [Decimal("0.02"), Decimal("0.01")]

    def test_ignores_quotes_of_other_instruments(
        self, venue: PaperVenue, clock: FixedClock
    ) -> None:
        venue.submit(entry())
        venue.on_quote(quote(clock, "1", instrument_id=f.ETH))
        assert venue.fills(after=0) == ()


class TestStop:
    def test_triggers_at_level_and_sells_at_bid(self, venue: PaperVenue, clock: FixedClock) -> None:
        bought(venue, clock)
        venue.submit(stop_order())
        venue.on_quote(quote(clock, "95000.1", "95010"))
        assert venue.state().position == Decimal("0.02")
        venue.on_quote(quote(clock, "95000", "95010"))
        assert venue.state().position == 0
        assert venue.fills(after=1)[0].price == Decimal(95_000)

    def test_gap_fills_far_below_the_level(self, venue: PaperVenue, clock: FixedClock) -> None:
        bought(venue, clock)
        venue.submit(stop_order())
        venue.on_quote(quote(clock, "80000"))
        assert venue.fills(after=1)[0].price == Decimal(80_000)

    @pytest.mark.parametrize("first_size", ["0.005", "0.000001"])
    def test_once_triggered_sells_the_rest_at_any_price(
        self, venue: PaperVenue, clock: FixedClock, first_size: str
    ) -> None:
        bought(venue, clock)
        venue.submit(stop_order())
        venue.on_quote(quote(clock, "94000", bid_size=first_size))
        assert venue.state().position > 0
        venue.on_quote(quote(clock, "97000"))
        assert venue.state().position == 0


class TestRejections:
    def test_same_client_order_id_is_one_order(self, venue: PaperVenue, clock: FixedClock) -> None:
        venue.submit(entry())
        venue.submit(entry())
        assert len(venue.state().open_orders) == 1
        venue.on_quote(quote(clock, "100000"))
        venue.submit(entry())
        venue.on_quote(quote(clock, "100000"))
        assert venue.state().position == Decimal("0.02")

    @pytest.mark.parametrize(
        ("order", "reason"),
        [
            (entry(quantity="0.00005"), "ilość poniżej minimum"),
            (entry(quantity="0.0001", price="40000", stop="39000"), "nominał poniżej minimum"),
            (entry(quantity="0.1"), "za mało gotówki"),
            (closing(), "za mało wolnych monet"),
            (stop_order(), "za mało wolnych monet"),
            (
                entry(type=OrderType.STOP_MARKET, price=None, stop_price="101000"),
                "nieobsługiwane zlecenie",
            ),
        ],
    )
    def test_exchange_rules(self, venue: PaperVenue, order, reason: str) -> None:  # type: ignore[no-untyped-def]
        venue.submit(order)
        seen = venue.order(order.client_order_id)
        assert seen is not None
        assert seen.status is OrderStatus.REJECTED
        assert reason in seen.reason
        assert venue.state().open_orders == ()

    def test_open_orders_reserve_cash_and_coins(self, venue: PaperVenue, clock: FixedClock) -> None:
        venue.submit(entry("a", "0.06"))
        venue.submit(entry("b", "0.06"))  # razem ponad 10 000
        assert [o.client_order_id for o in venue.state().open_orders] == [
            entry("a").client_order_id
        ]
        venue.on_quote(quote(clock, "100000"))
        venue.submit(stop_order("0.06"))
        venue.submit(closing(quantity="0.01"))
        rejected = venue.order(closing().client_order_id)
        assert rejected is not None
        assert rejected.status is OrderStatus.REJECTED
        # Po zdjęciu stop-lossa monety są wolne.
        venue.cancel(stop_order().client_order_id)
        venue.submit(closing("dec-3", "0.01"))
        assert len(venue.state().open_orders) == 1

    def test_cancel_keeps_the_filled_part(self, venue: PaperVenue, clock: FixedClock) -> None:
        venue.submit(entry())
        venue.on_quote(quote(clock, "100000", ask_size="0.005"))
        venue.cancel(entry().client_order_id)
        venue.cancel("nieznane")
        venue.on_quote(quote(clock, "100000"))
        assert venue.state().position == Decimal("0.005")
        order = venue.order(entry().client_order_id)
        assert order is not None
        assert order.status is OrderStatus.CANCELED


class TestLifecycle:
    def test_state_survives_restart(self, clock: FixedClock, tmp_path: Path) -> None:
        path = str(tmp_path / "paper.sqlite")
        with paper(clock, path) as venue:
            bought(venue, clock)
            venue.submit(stop_order())
            before = venue.state()
        with paper(clock, path) as again:
            assert again.state().model_dump(exclude={"as_of"}) == before.model_dump(
                exclude={"as_of"}
            )
            # Cena spadła, gdy proces nie działał: stop wykona się po pierwszej cenie.
            again.on_quote(quote(clock, "90000"))
            assert again.state().position == 0
            assert again.fills(after=1)[0].price == Decimal(90_000)

    def test_wrong_configuration(
        self, venue: PaperVenue, clock: FixedClock, tmp_path: Path
    ) -> None:
        with pytest.raises(ConfigurationError, match="nie handluje"):
            venue.submit(entry(instrument_id=f.ETH))
        path = str(tmp_path / "paper.sqlite")
        paper(clock, path).close()
        options = {"clock": clock, "starting_cash": CASH, "adv_notional": CASH}
        eth_costs = costs().model_copy(update={"instrument_id": f.ETH})
        with pytest.raises(ConfigurationError, match="należy do"):
            PaperVenue(path, instrument=f.eth_instrument(), costs=eth_costs, **options)
        with pytest.raises(ConfigurationError, match="innego instrumentu"):
            PaperVenue(":memory:", instrument=INSTRUMENT, costs=eth_costs, **options)
        perpetual = f.instrument(type="perpetual")
        with pytest.raises(ConfigurationError, match="spot"):
            PaperVenue(":memory:", instrument=perpetual, costs=costs(), **options)


def test_two_processes_share_one_exchange(clock: FixedClock, tmp_path: Path) -> None:
    path = str(tmp_path / "venue.sqlite")
    bot, guard = paper(clock, path), paper(clock, path)
    bot.submit(entry())
    assert guard.state().open_orders == bot.state().open_orders
    guard.on_quote(quote(clock, "100000", bid_size="0.01", ask_size="0.01"))
    bot.on_quote(quote(clock, "100000"))
    assert len(guard.fills(after=0)) == 2
    assert bot.state().position == guard.state().position == Decimal("0.02")
    # Ten sam stan po obu stronach: druga sprzedaż tych samych monet jest odrzucana.
    bot.submit(closing("a"))
    guard.submit(closing("b"))
    statuses = [guard.order(closing(i).client_order_id) for i in ("a", "b")]
    assert [o and o.status for o in statuses] == [OrderStatus.ACCEPTED, OrderStatus.REJECTED]


def test_failed_change_leaves_the_exchange_untouched(
    clock: FixedClock, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = str(tmp_path / "venue.sqlite")
    venue, other = paper(clock, path), paper(clock, path)

    def broken(*_: object) -> str:
        msg = "awaria"
        raise RuntimeError(msg)

    monkeypatch.setattr(venue, "_rejection", broken)
    with pytest.raises(RuntimeError, match="awaria"):
        venue.submit(entry())
    assert venue.state().open_orders == other.state().open_orders == ()
    other.submit(entry())
    assert len(venue.state().open_orders) == 1


def test_half_done_change_is_rolled_back(clock: FixedClock, tmp_path: Path) -> None:
    venue = paper(clock, str(tmp_path / "venue.sqlite"))

    def broken() -> None:
        with venue._exclusive():
            venue._update(cash=Decimal(1))
            raise RuntimeError

    with pytest.raises(RuntimeError):
        broken()
    assert venue.state().cash == CASH
