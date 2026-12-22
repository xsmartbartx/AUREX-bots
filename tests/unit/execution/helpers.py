"""Wspólne elementy testów wykonania: rynek, giełda paper i giełda, która zawodzi."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, timedelta
from decimal import Decimal
from enum import StrEnum

from aurex_bots.core import (
    FeeSchedule,
    FeeTier,
    Fill,
    FixedClock,
    Instrument,
    MarketSnapshot,
    Order,
    OrderSide,
    OrderStatus,
    OrderType,
    Quote,
)
from aurex_bots.execution import (
    Executor,
    OrderStore,
    PaperVenue,
    VenueOrder,
    VenueState,
    VenueUnavailableError,
)
from aurex_bots.processing import CostModel
from tests import factories as f

INSTRUMENT: Instrument = f.instrument()
CASH = Decimal(10_000)
SECOND = timedelta(seconds=1)


def costs(*, base_bps: str = "0", taker: str = "0.004", latency_ms: int = 250) -> CostModel:
    tier = FeeTier(min_volume=Decimal(0), taker_rate=Decimal(taker), maker_rate=Decimal("0.002"))
    return CostModel.model_validate(
        {
            "instrument_id": f.BTC,
            "instrument_type": "spot",
            "fees": FeeSchedule(
                source="test", checked_on=date(2026, 12, 21), volume_currency="USD", tiers=(tier,)
            ),
            "volume_30d": "0",
            "half_spread_bps": "1",
            "slippage": {"base_bps": base_bps, "impact_bps": "0"},
            "latency_ms": latency_ms,
            "funding_rate_per_8h": "0",
        }
    )


#: Otwarte bazy; zamyka je po każdym teście fixtura w ``conftest.py``.
OPENED: list[PaperVenue | OrderStore] = []


def paper(clock: FixedClock, path: str = ":memory:", **options: str) -> PaperVenue:
    venue = PaperVenue(
        path,
        instrument=INSTRUMENT,
        costs=costs(**options),  # type: ignore[arg-type]
        clock=clock,
        starting_cash=CASH,
        adv_notional=Decimal(1_000_000_000),
    )
    OPENED.append(venue)
    return venue


def entry(
    decision_id: str = "dec-1",
    quantity: str = "0.02",
    price: str = "100000",
    stop: str = "95000",
    **overrides: object,
) -> Order:
    data: dict[str, object] = {
        "client_order_id": Order.client_id_for(decision_id),
        "bot_id": "trend-btc-01",
        "decision_id": decision_id,
        "instrument_id": f.BTC,
        "side": OrderSide.BUY,
        "type": OrderType.LIMIT,
        "quantity": quantity,
        "price": price,
        "protective_stop": stop,
        "status": OrderStatus.SUBMITTED,
        "created_at": f.NOW,
    }
    return Order.model_validate(data | overrides)


def closing(
    decision_id: str = "dec-2",
    quantity: str = "0.02",
    price: str = "99000",
    **overrides: object,
) -> Order:
    data = {"side": OrderSide.SELL, "reduce_only": True, "protective_stop": None}
    return entry(decision_id, quantity, price, **(data | overrides))


class Outcome(StrEnum):
    OK = "ok"
    LOST = "polecenie nie dotarło"
    UNCONFIRMED = "wykonane, ale odpowiedź zginęła"
    DELAYED = "dotrze później"
    CRASH = "proces padł po wykonaniu"


class CrashError(Exception):
    """Proces bota pada w tym miejscu."""


class UnreliableVenue:
    """Giełda paper za zawodną siecią. Domyślnie działa; awarie podaje ``plan``."""

    def __init__(self, inner: PaperVenue) -> None:
        self.inner = inner
        self.plan: list[Outcome] = []
        #: Los najbliższego złożenia zlecenia; ma pierwszeństwo przed ``plan``.
        self.next_submit = Outcome.OK
        #: Tyle ostatnich wykonań giełda ma, ale jeszcze ich nie pokazuje.
        self.lag = 0
        self.online = True
        self.delayed: list[Order] = []

    def _next(self) -> Outcome:
        if not self.online:
            return Outcome.LOST
        return self.plan.pop(0) if self.plan else Outcome.OK

    @staticmethod
    def _finish(outcome: Outcome) -> None:
        if outcome is Outcome.CRASH:
            raise CrashError
        if outcome is not Outcome.OK:
            raise VenueUnavailableError(outcome.value)

    def submit(self, order: Order) -> None:
        outcome, self.next_submit = self.next_submit, Outcome.OK
        if outcome is Outcome.OK:
            outcome = self._next()
        if outcome is Outcome.DELAYED:
            self.delayed.append(order)
        elif outcome is not Outcome.LOST:
            self.inner.submit(order)
        self._finish(outcome)

    def deliver_delayed(self) -> None:
        for order in self.delayed:
            self.inner.submit(order)
        self.delayed.clear()

    def cancel(self, client_order_id: str) -> None:
        outcome = self._next()
        if outcome not in {Outcome.LOST, Outcome.DELAYED}:
            self.inner.cancel(client_order_id)
        self._finish(outcome)

    def order(self, client_order_id: str) -> VenueOrder | None:
        self._finish(self._next())
        return self.inner.order(client_order_id)

    def state(self) -> VenueState:
        self._finish(self._next())
        return self.inner.state()

    def fills(self, *, after: int) -> Sequence[Fill]:
        self._finish(self._next())
        visible = len(self.inner.fills(after=0)) - self.lag
        return self.inner.fills(after=0)[after : max(visible, after)]


class Rig:
    """Bot, giełda i rynek w jednym zegarze."""

    def __init__(self, store: OrderStore | None = None, venue: PaperVenue | None = None) -> None:
        self.clock = FixedClock(f.NOW)
        self.paper = venue or paper(self.clock)
        self.venue = UnreliableVenue(self.paper)
        self.store = store or OrderStore()
        OPENED.append(self.store)
        self.stops_hit = 0
        self.last: Quote | None = None
        self.executor = self.new_executor()
        self.quote("100000")

    def new_executor(self) -> Executor:
        """Nowy proces z tym samym dziennikiem i tą samą giełdą."""

        def stopped() -> None:
            self.stops_hit += 1

        self.executor = Executor(
            instrument=INSTRUMENT,
            venue=self.venue,
            store=self.store,
            clock=self.clock,
            market=self.market,
            on_stop_filled=stopped,
        )
        return self.executor

    def market(self) -> MarketSnapshot:
        assert self.last is not None
        return MarketSnapshot(
            instrument_id=f.BTC, bid=self.last.bid, ask=self.last.ask, ts=self.last.received_at
        )

    def quote(self, price: str | Decimal, size: str = "10", *, after: timedelta = SECOND) -> None:
        """Po ``after`` przychodzi nowe kwotowanie; giełda dopasowuje zlecenia."""
        self.clock.advance(after)
        self.last = Quote(
            instrument_id=f.BTC,
            bid=Decimal(price),
            ask=Decimal(price),
            bid_size=Decimal(size),
            ask_size=Decimal(size),
            received_at=self.clock.now(),
        )
        self.paper.on_quote(self.last)

    def tick(self, price: str | Decimal, size: str = "10") -> None:
        self.quote(price, size)
        self.executor.sync()

    def close(self) -> None:
        self.paper.close()
        self.store.close()

    # --- skróty do asercji ---------------------------------------------------------------

    @property
    def position(self) -> Decimal:
        return self.paper.state().position

    def stops(self) -> list[VenueOrder]:
        return [o for o in self.paper.state().open_orders if o.type is OrderType.STOP_MARKET]

    def protected(self) -> Decimal:
        return sum((o.remaining for o in self.stops()), start=Decimal(0))
