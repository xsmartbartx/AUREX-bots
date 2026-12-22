"""Adapter NautilusTrader (ADR-B03): silnik wykonawczy pod :class:`BotHost`.

Tylko ten moduł i ``quant_lab.backtest`` znają NautilusTrader. Framework dostarcza czas,
dane, dopasowanie zleceń i stan konta; decyzje zapadają w strategii i w ``risk``.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from nautilus_trader.common.component import Clock as NautilusClock
from nautilus_trader.config import StrategyConfig
from nautilus_trader.model.data import Bar, BarType
from nautilus_trader.model.enums import OrderSide as NautilusSide
from nautilus_trader.model.enums import OrderType as NautilusOrderType
from nautilus_trader.model.enums import TimeInForce as NautilusTif
from nautilus_trader.model.events import OrderEvent, OrderFilled
from nautilus_trader.model.identifiers import ClientOrderId
from nautilus_trader.model.identifiers import InstrumentId as NautilusInstrumentId
from nautilus_trader.model.instruments import CurrencyPair
from nautilus_trader.model.objects import Currency, Price, Quantity
from nautilus_trader.trading.strategy import Strategy as NautilusStrategy

from aurex_bots.core import Candle, Fill, Instrument, MarketSnapshot, Order, OrderSide
from aurex_bots.strategy_runtime.fills import RecordedFill
from aurex_bots.strategy_runtime.host import BotHost

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_NS = 1_000_000_000


def to_ns(ts: datetime) -> int:
    """Czas UTC w nanosekundach od epoki, bez przejścia przez ``float``."""
    delta = ts - _EPOCH
    return (delta.days * 86_400 + delta.seconds) * _NS + delta.microseconds * 1_000


def from_ns(ns: int) -> datetime:
    return _EPOCH + timedelta(microseconds=ns // 1_000)


def precision(step: Decimal) -> int:
    """Liczba miejsc po przecinku kroku ceny lub ilości."""
    return max(0, -int(step.normalize().as_tuple().exponent))


class NautilusClockAdapter:
    """Zegar silnika jako ``core.Clock``: w backteście czas symulowany, na żywo prawdziwy."""

    def __init__(self, clock: NautilusClock) -> None:
        self._clock = clock

    def now(self) -> datetime:
        return from_ns(self._clock.timestamp_ns())


def to_nautilus_instrument(instrument: Instrument) -> CurrencyPair:
    price_prec = precision(instrument.price_increment)
    size_prec = precision(instrument.size_increment)
    return CurrencyPair(
        instrument_id=NautilusInstrumentId.from_str(instrument.instrument_id),
        raw_symbol=NautilusInstrumentId.from_str(instrument.instrument_id).symbol,
        base_currency=Currency.from_str(instrument.base_currency),
        quote_currency=Currency.from_str(instrument.quote_currency),
        price_precision=price_prec,
        size_precision=size_prec,
        price_increment=Price(instrument.price_increment, price_prec),
        size_increment=Quantity(instrument.size_increment, size_prec),
        min_quantity=Quantity(instrument.min_quantity, size_prec),
        maker_fee=instrument.taker_fee_rate,
        taker_fee=instrument.taker_fee_rate,
        ts_event=0,
        ts_init=0,
    )


class NautilusBot(NautilusStrategy):
    """Łączy silnik z hostem: podaje świece i wykonuje zatwierdzone zlecenia."""

    def __init__(
        self,
        *,
        instrument: Instrument,
        decision_bar: BarType,
        price_bar: BarType,
        candles_by_end: Callable[[datetime], Candle],
        latency: timedelta,
        base_currency: str,
        quote_currency: str,
    ) -> None:
        super().__init__(StrategyConfig(strategy_id="aurex-bot", order_id_tag="001"))
        self._instrument = instrument
        self._nautilus_id = NautilusInstrumentId.from_str(instrument.instrument_id)
        self._decision_bar = decision_bar
        self._price_bar = price_bar
        self._last_price: tuple[Decimal, datetime] | None = None
        self._candles_by_end = candles_by_end
        self._latency = latency
        self._base = Currency.from_str(base_currency)
        self._quote = Currency.from_str(quote_currency)
        self._host: BotHost | None = None
        self._orders: dict[str, Order] = {}
        self._stops: dict[str, Order] = {}
        self._alerts = 0
        self.fills: list[RecordedFill] = []
        self.problems: list[str] = []

    def attach(self, host: BotHost) -> None:
        self._host = host

    # --- zdarzenia silnika ---------------------------------------------------------------

    def on_start(self) -> None:
        self.subscribe_bars(self._price_bar)
        self.subscribe_bars(self._decision_bar)

    def on_bar(self, bar: Bar) -> None:
        if self._host is None:
            msg = "NautilusBot wymaga podłączonego hosta (attach)"
            raise RuntimeError(msg)
        if bar.bar_type == self._price_bar:
            self._last_price = (bar.close.as_decimal(), from_ns(bar.ts_event))
            self._host.on_price()
            return
        # Do strategii trafia świeca z bazy (pełna precyzja), a nie jej kopia z silnika.
        self._host.on_candle(self._candles_by_end(from_ns(bar.ts_event)))

    def on_order_filled(self, event: OrderFilled) -> None:
        client_id = event.client_order_id.value
        is_stop = client_id in self._stops
        order = self._stops[client_id] if is_stop else self._orders[client_id]
        opening = not is_stop and not order.reduce_only
        ts = from_ns(event.ts_event)
        self.fills.append(
            RecordedFill(
                fill=Fill(
                    fill_id=event.trade_id.value[:64],
                    client_order_id=client_id,
                    instrument_id=self._instrument.instrument_id,
                    side=OrderSide.BUY if event.order_side == NautilusSide.BUY else OrderSide.SELL,
                    price=event.last_px.as_decimal(),
                    quantity=event.last_qty.as_decimal(),
                    fee=event.commission.as_decimal(),
                    fee_currency=self._instrument.quote_currency,
                    exchange_ts=ts,
                    received_ts=ts,
                ),
                kind="entry" if opening else ("stop" if is_stop else "signal"),
                decision_id=order.decision_id,
                planned_stop=order.protective_stop,
            )
        )
        if opening:
            self._place_stop(order, event.last_qty)
        elif is_stop and self._host is not None:
            self._host.on_stop_filled()

    def on_order_rejected(self, event: OrderEvent) -> None:
        self.problems.append(f"odrzucone {event.client_order_id}: {event.reason}")

    def on_order_denied(self, event: OrderEvent) -> None:
        self.problems.append(f"zablokowane {event.client_order_id}: {event.reason}")

    # --- ExecutionPort -------------------------------------------------------------------

    def equity(self) -> Decimal:
        account = self.portfolio.account(self._nautilus_id.venue)
        cash = account.balance_total(self._quote)
        coins = account.balance_total(self._base)
        value = cash.as_decimal() if cash is not None else Decimal(0)
        if coins is not None and coins.as_decimal() != 0:
            value += coins.as_decimal() * self.market().mid
        return value

    def position_quantity(self) -> Decimal:
        return Decimal(self.portfolio.net_position(self._nautilus_id))

    def market(self) -> MarketSnapshot:
        if self._last_price is None:
            msg = f"Brak ceny {self._instrument.instrument_id}"
            raise RuntimeError(msg)
        price, ts = self._last_price
        # Spread jest w modelu kosztów, więc obie strony rynku mają tę samą cenę.
        return MarketSnapshot(
            instrument_id=self._instrument.instrument_id, bid=price, ask=price, ts=ts
        )

    def submit(self, order: Order) -> None:
        if order.reduce_only:
            # Na rynku spot otwarty stop-loss blokuje te same monety, które sprzedajemy.
            self._cancel(self._stops)
        if order.price is None:
            msg = "Host składa wyłącznie zlecenia z ceną graniczną"
            raise ValueError(msg)
        self._orders[order.client_order_id] = order
        self.submit_order(
            self.order_factory.limit(
                instrument_id=self._nautilus_id,
                order_side=self._side(order.side),
                quantity=self._quantity(order.quantity),
                price=Price(order.price, precision(self._instrument.price_increment)),
                time_in_force=NautilusTif.GTC,
                reduce_only=order.reduce_only,
                client_order_id=ClientOrderId(order.client_order_id),
            )
        )
        self._wake_after_latency()

    def cancel_entries(self) -> None:
        self._cancel({i: o for i, o in self._orders.items() if not o.reduce_only})

    def cancel_unfilled(self) -> None:
        self._cancel(self._orders)

    def mismatch_since(self) -> None:
        """W symulacji jest jeden zapis, więc nie ma się co rozjechać."""

    # --- wnętrze -------------------------------------------------------------------------

    def _place_stop(self, entry: Order, quantity: Quantity) -> None:
        if entry.protective_stop is None:
            msg = f"Wejście {entry.client_order_id} bez stop-lossa"
            raise RuntimeError(msg)
        client_id = f"{entry.client_order_id}-s{len(self._stops)}"
        self._stops[client_id] = entry
        self.submit_order(
            self.order_factory.stop_market(
                instrument_id=self._nautilus_id,
                order_side=NautilusSide.SELL if entry.side is OrderSide.BUY else NautilusSide.BUY,
                quantity=quantity,
                trigger_price=Price(
                    entry.protective_stop, precision(self._instrument.price_increment)
                ),
                time_in_force=NautilusTif.GTC,
                reduce_only=True,
                client_order_id=ClientOrderId(client_id),
            )
        )
        self._wake_after_latency()

    def _cancel(self, known: dict[str, Order]) -> None:
        for open_order in self.cache.orders_open(instrument_id=self._nautilus_id):
            client_id = open_order.client_order_id.value
            if client_id in known:
                if open_order.order_type == NautilusOrderType.LIMIT:
                    order = known[client_id]
                    self.problems.append(
                        f"niewykonane {client_id}: {order.side} {order.quantity} po {order.price}, "
                        f"złożone {order.created_at.isoformat()}"
                    )
                self.cancel_order(open_order)

    def _wake_after_latency(self) -> None:
        """Budzi silnik, gdy zlecenie dociera na giełdę.

        Bez tego symulator przetworzyłby je dopiero przy następnej świecy, czyli nawet
        godzinę później zamiast po kilkuset milisekundach.
        """
        self._alerts += 1
        self.clock.set_time_alert(
            name=f"latency-{self._alerts}",
            alert_time=self.clock.utc_now() + self._latency,
            callback=lambda _event: None,
        )

    @staticmethod
    def _side(side: OrderSide) -> NautilusSide:
        return NautilusSide.BUY if side is OrderSide.BUY else NautilusSide.SELL

    def _quantity(self, value: Decimal) -> Quantity:
        return Quantity(value, precision(self._instrument.size_increment))


__all__ = [
    "NautilusBot",
    "NautilusClockAdapter",
    "from_ns",
    "precision",
    "to_nautilus_instrument",
    "to_ns",
]
