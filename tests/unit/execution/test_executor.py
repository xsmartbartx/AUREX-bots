"""Wykonanie zleceń przy awariach sieci, padach procesu i częściowych wykonaniach."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from aurex_bots.core import ConfigurationError, FixedClock, Order, OrderStatus
from aurex_bots.execution import (
    Executor,
    OrderKind,
    OrderStore,
    TrackedOrder,
    VenueUnavailableError,
)
from tests import factories as f
from tests.unit.execution.helpers import (
    CASH,
    INSTRUMENT,
    CrashError,
    Outcome,
    Rig,
    closing,
    entry,
    paper,
)

SIZE = Decimal("0.02")
MINUTE = timedelta(minutes=1)


@pytest.fixture
def rig() -> Rig:
    return Rig()


def opened(rig: Rig) -> Rig:
    """Bot z pozycją 0,02 BTC i stop-lossem na 95 000."""
    rig.executor.submit(entry())
    rig.tick("100000")
    assert rig.position == SIZE
    assert rig.protected() == SIZE
    return rig


def status(rig: Rig, order_id: str) -> OrderStatus:
    tracked = rig.store.get(order_id)
    assert tracked is not None
    return tracked.status


class TestHappyPath:
    def test_entry_gets_a_stop_on_the_exchange(self, rig: Rig) -> None:
        rig.executor.submit(entry())
        assert rig.executor.position_quantity() == 0
        rig.tick("100000")
        (stop,) = rig.stops()
        assert (stop.quantity, stop.stop_price, stop.reduce_only) == (SIZE, Decimal(95_000), True)
        assert rig.executor.position_quantity() == SIZE
        assert rig.executor.equity() == CASH - 8  # tylko opłata, cena bez zmian
        assert rig.executor.market() == rig.market()
        assert rig.executor.mismatch_since() is None
        assert rig.executor.mismatches == ()

    def test_exit_replaces_the_stop_and_closes(self, rig: Rig) -> None:
        opened(rig)
        rig.executor.submit(closing())
        assert rig.stops() == []  # stop blokowałby sprzedawane monety
        rig.tick("101000")
        assert rig.position == 0
        assert rig.paper.state().open_orders == ()
        assert rig.stops_hit == 0
        assert rig.executor.mismatch_since() is None

    def test_partial_close_moves_the_stop_to_the_rest(self, rig: Rig) -> None:
        opened(rig)
        rig.executor.submit(closing(quantity="0.005"))
        rig.tick("101000")
        assert rig.position == Decimal("0.015")
        assert rig.protected() == Decimal("0.015")

    def test_stop_fill_is_reported_once(self, rig: Rig) -> None:
        opened(rig)
        rig.tick("94000")
        rig.tick("94000")
        assert rig.position == 0
        assert rig.stops_hit == 1
        assert rig.executor.position_quantity() == 0

    def test_canceling_the_entry_keeps_the_stop(self, rig: Rig) -> None:
        rig.executor.submit(entry())
        rig.tick("100000", size="0.005")
        assert rig.protected() == Decimal("0.005")
        rig.executor.cancel_unfilled()
        rig.tick("100000")
        assert rig.position == Decimal("0.005")
        assert rig.protected() == Decimal("0.005")
        assert status(rig, entry().client_order_id) is OrderStatus.CANCELED


class TestPartialFills:
    def test_stop_follows_every_piece_of_the_entry(self, rig: Rig) -> None:
        rig.executor.submit(entry())
        for size, expected in (("0.005", "0.005"), ("0.01", "0.015"), ("0.01", "0.02")):
            rig.tick("100000", size=size)
            assert rig.position == rig.protected() == Decimal(expected)

    def test_piece_below_the_exchange_minimum_is_merged(self, rig: Rig) -> None:
        rig.executor.submit(entry())
        rig.tick("100000", size="0.00005")
        # Tak małej ilości nie da się objąć zleceniem; to nie jest rozbieżność.
        assert rig.stops() == []
        assert rig.executor.mismatch_since() is None
        rig.tick("100000", size="0.00505")
        rig.tick("100000", size="0.00005")
        assert rig.position == rig.protected() == Decimal("0.00515")

    def test_stop_cancels_the_rest_of_the_entry(self, rig: Rig) -> None:
        rig.executor.submit(entry())
        rig.tick("100000", size="0.005")
        rig.executor.sync()
        # Mało chętnych: stop sprzedaje kawałek, a wejście kupuje kawałek po tej samej cenie.
        rig.tick("94000", size="0.001")
        assert status(rig, entry().client_order_id) is OrderStatus.CANCELED
        for _ in range(3):
            rig.tick("94000")
        assert rig.position == 0
        assert rig.paper.state().open_orders == ()

    def test_unfilled_exit_is_withdrawn_and_the_stop_returns(self, rig: Rig) -> None:
        opened(rig)
        rig.executor.submit(closing(price="99000"))
        rig.tick("98000")
        assert rig.protected() == 0
        rig.clock.advance(MINUTE)
        rig.executor.sync()
        assert status(rig, closing().client_order_id) is OrderStatus.CANCELED
        assert rig.protected() == SIZE

    def test_partly_filled_exit_is_withdrawn_and_the_rest_is_protected(self, rig: Rig) -> None:
        opened(rig)
        rig.executor.submit(closing(price="99000"))
        rig.tick("99000", size="0.015")
        rig.clock.advance(MINUTE)
        rig.executor.sync()
        assert rig.position == rig.protected() == Decimal("0.005")


class TestFailures:
    """Każda awaria kończy się jednym zleceniem i pełną ochroną."""

    @pytest.mark.parametrize("outcome", [Outcome.LOST, Outcome.UNCONFIRMED])
    @pytest.mark.parametrize("position_in_sync", range(25))
    def test_network_failure_anywhere(
        self, rig: Rig, outcome: Outcome, position_in_sync: int
    ) -> None:
        rig.venue.plan = [Outcome.OK] * position_in_sync + [outcome]
        rig.executor.submit(entry())
        for _ in range(5):
            rig.tick("100000")
        assert rig.position == rig.protected() == SIZE
        assert len(rig.store.orders()) == 2  # wejście i stop-loss
        assert rig.executor.mismatch_since() is None

    @pytest.mark.parametrize("position_in_sync", range(25))
    def test_process_dies_anywhere_on_the_way_to_a_protected_position(
        self, rig: Rig, position_in_sync: int
    ) -> None:
        rig.venue.plan = [Outcome.OK] * position_in_sync + [Outcome.CRASH]
        try:
            rig.executor.submit(entry())
            rig.tick("100000")
        except CrashError:
            rig.new_executor()
        rig.venue.plan = []
        rig.executor.sync()
        rig.tick("100000")
        assert rig.position == rig.protected() == SIZE
        assert rig.executor.mismatch_since() is None

    @pytest.mark.parametrize("position_in_sync", range(25))
    def test_process_dies_anywhere_on_the_way_out(self, rig: Rig, position_in_sync: int) -> None:
        opened(rig)
        rig.venue.plan = [Outcome.OK] * position_in_sync + [Outcome.CRASH]
        try:
            rig.executor.submit(closing())
            rig.tick("101000")
        except CrashError:
            rig.new_executor()
        rig.venue.plan = []
        rig.executor.sync()
        rig.tick("101000")
        assert rig.position == 0
        assert rig.paper.state().open_orders == ()

    def test_order_is_settled_only_after_its_fills_arrive(self, rig: Rig) -> None:
        rig.executor.submit(entry())
        rig.venue.lag = 1
        rig.tick("100000")
        assert rig.position == SIZE
        assert rig.executor.position_quantity() == 0
        assert status(rig, entry().client_order_id) is OrderStatus.PARTIALLY_FILLED
        assert "pozycja" in rig.executor.mismatches[0]
        rig.venue.lag = 0
        rig.executor.sync()
        assert status(rig, entry().client_order_id) is OrderStatus.FILLED
        assert rig.protected() == rig.executor.position_quantity() == SIZE
        assert rig.executor.mismatch_since() is None

    def test_repeated_submit_is_one_order(self, rig: Rig) -> None:
        rig.executor.submit(entry())
        rig.executor.submit(entry())
        rig.tick("100000")
        rig.executor.submit(entry())
        rig.tick("100000")
        assert rig.position == SIZE

    def test_entry_not_sent_in_time_is_dropped(self, rig: Rig) -> None:
        rig.venue.online = False
        rig.executor.submit(entry())
        rig.clock.advance(MINUTE + timedelta(seconds=1))
        rig.venue.online = True
        rig.tick("90000")  # już poniżej stop-lossa z tamtego sygnału
        assert rig.position == 0
        assert rig.paper.state().open_orders == ()
        assert status(rig, entry().client_order_id) is OrderStatus.EXPIRED

    def test_exit_is_sent_however_late(self, rig: Rig) -> None:
        opened(rig)
        rig.venue.online = False
        rig.executor.submit(closing())
        rig.clock.advance(timedelta(seconds=30))
        rig.venue.online = True
        rig.executor.sync()
        rig.tick("101000")
        assert rig.position == 0

    def test_order_that_arrives_after_being_given_up_is_withdrawn(self, rig: Rig) -> None:
        rig.venue.plan = [Outcome.OK, Outcome.OK, Outcome.DELAYED]
        rig.executor.submit(entry(price="99000"))
        rig.executor.cancel_unfilled()
        assert status(rig, entry().client_order_id) is OrderStatus.CANCELED
        rig.venue.deliver_delayed()
        rig.executor.sync()
        assert "spóźnione" in rig.executor.mismatches[0]
        rig.executor.sync()
        assert rig.paper.state().open_orders == ()
        assert rig.executor.mismatch_since() is None

    def test_state_survives_restart_from_files(self, tmp_path: Path) -> None:
        clock = FixedClock(f.NOW)
        rig = Rig(OrderStore(tmp_path / "orders.sqlite"), paper(clock, str(tmp_path / "p.sqlite")))
        opened(rig)
        rig.store.close()
        rig.paper.close()
        with (
            OrderStore(tmp_path / "orders.sqlite") as store,
            paper(clock, str(tmp_path / "p.sqlite")) as venue,
        ):
            again = Rig(store, venue)
            assert again.executor.sync()
            assert again.executor.position_quantity() == SIZE
            assert again.protected() == SIZE


class TestReconciliation:
    def test_silent_exchange_is_a_mismatch_until_it_answers(self, rig: Rig) -> None:
        rig.executor.sync()
        rig.venue.online = False
        assert not rig.executor.sync()
        since = rig.clock.now()
        rig.clock.advance(MINUTE)
        assert not rig.executor.sync()
        assert rig.executor.mismatch_since() == since
        assert "nie odpowiada" in rig.executor.mismatches[0]
        rig.venue.online = True
        assert rig.executor.sync()
        assert rig.executor.mismatch_since() is None

    def test_equity_is_unknown_before_the_first_sync(self, rig: Rig) -> None:
        with pytest.raises(VenueUnavailableError, match="nieznany"):
            rig.executor.equity()

    def test_foreign_order_and_fill_are_reported(self, rig: Rig) -> None:
        rig.paper.submit(entry("obca"))
        rig.executor.sync()
        assert any("obce zlecenie" in m for m in rig.executor.mismatches)
        rig.tick("100000")
        text = " ".join(rig.executor.mismatches)
        assert "wykonanie bez naszego zlecenia" in text
        # Cudzej pozycji nie znamy stop-lossa, więc tylko alarmujemy.
        assert "ma stop-loss tylko na 0" in text

    def test_missing_stop_is_restored(self, rig: Rig) -> None:
        opened(rig)
        rig.paper.cancel(rig.stops()[0].client_order_id)  # np. ręcznie w panelu giełdy
        rig.executor.sync()
        assert rig.protected() == SIZE
        assert rig.executor.mismatch_since() is None

    def test_coins_taken_outside_the_bot_are_reported(self, rig: Rig) -> None:
        opened(rig)
        rig.paper.cancel(rig.stops()[0].client_order_id)
        rig.paper.submit(closing("obca"))
        for _ in range(5):
            rig.tick("100000")
        assert rig.position == 0
        assert any("wykonanie bez naszego zlecenia" in m for m in rig.executor.mismatches)

    def test_rejected_stops_stop_after_a_few_tries_and_alarm(self) -> None:
        rig = Rig()
        rig.executor.submit(entry())
        rig.quote("100000")
        # Ktoś zablokował monety własnym zleceniem, więc giełda odrzuca nasz stop.
        rig.paper.submit(closing("obca", price="150000"))
        for _ in range(6):
            rig.executor.sync()
        stops = [o for o in rig.store.orders() if o.kind is OrderKind.STOP]
        assert [o.status for o in stops] == [OrderStatus.REJECTED] * 3
        assert all("monet" in o.reason for o in stops)
        assert any("ma stop-loss tylko na 0" in m for m in rig.executor.mismatches)


class TestInputs:
    def test_only_approved_orders_for_this_instrument(self, rig: Rig) -> None:
        with pytest.raises(ConfigurationError, match="zgody"):
            rig.executor.submit(entry(status=OrderStatus.PENDING_APPROVAL))
        with pytest.raises(ConfigurationError, match="tego instrumentu"):
            rig.executor.submit(entry(instrument_id=f.ETH))
        assert rig.store.orders() == []

    def test_timeouts_must_be_positive(self, rig: Rig) -> None:
        with pytest.raises(ConfigurationError, match="dodatnie"):
            Executor(
                instrument=INSTRUMENT,
                venue=rig.venue,
                store=rig.store,
                clock=rig.clock,
                market=rig.market,
                exit_timeout=timedelta(0),
            )


def test_store_keeps_first_version_and_counts_fills_once() -> None:
    rig = opened(Rig())
    (first, stop) = rig.store.orders()
    assert not rig.store.add(first)
    assert [o.kind for o in rig.store.open_orders()] == [OrderKind.STOP]
    (fill,) = rig.store.fills()
    assert not rig.store.add_fill(fill)
    assert rig.store.position() == SIZE
    assert rig.store.filled(first.client_order_id) == SIZE
    assert rig.store.filled(stop.client_order_id) == 0
    assert rig.store.get("brak") is None
    assert isinstance(rig.store.get(first.client_order_id), TrackedOrder)


def test_paper_venue_is_a_venue() -> None:
    clock = FixedClock(f.NOW)
    with OrderStore() as store:
        executor = Executor(
            instrument=INSTRUMENT, venue=paper(clock), store=store, clock=clock, market=f.market
        )
        assert executor.sync()
        assert executor.equity() == CASH


def test_cancel_entries_leaves_exits_and_stops_alone() -> None:
    rig = Rig()
    rig.executor.submit(entry(quantity="0.02"))
    rig.tick("100000", size="0.01")
    assert rig.position == Decimal("0.01")
    rig.executor.cancel_entries()
    rig.tick("100000")
    assert rig.position == rig.protected() == Decimal("0.01")
    before = rig.paper.state()
    rig.executor.submit(closing(quantity="0.01"))
    rig.executor.cancel_entries()
    rig.tick("100000")
    assert before.position > rig.position == 0


def test_no_new_stop_while_the_watchdog_is_closing() -> None:
    rig = Rig()
    rig.executor.submit(entry())
    rig.tick("100000")
    (stop,) = rig.stops()
    rig.paper.cancel(stop.client_order_id)
    emergency = Order.emergency_id_for("1")
    rig.paper.submit(closing(client_order_id=emergency, quantity="0.015"))
    for _ in range(3):
        rig.quote("98000")  # poniżej limitu: zamknięcie czeka
        rig.executor.sync()
    assert rig.stops() == []
    assert rig.executor.mismatches == ()
    rig.tick("100000")
    rig.tick("100000")
    rig.tick("100000")
    # Strażnik skończył, a reszta pozycji znów ma ochronę.
    assert rig.position == rig.protected() == Decimal("0.005")
