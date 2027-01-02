"""Konto paper oczami bota: ceny, pozycje i zlecenia, które zatwierdził ``risk``.

Trzy zasady Alpaki, na których opiera się ten moduł (dokumentacja z 12.2026):

- stop-loss podpięty do wejścia (OTO) włącza się dopiero po jego pełnym wykonaniu, a anulowanie
  reszty wejścia anuluje też stop; częściowo kupioną pozycję zabezpiecza :mod:`protection`,
- OTO ma jeden czas ważności dla wejścia i stopu, więc składamy je jako GTC, a niewykonane
  wejście bot sam anuluje,
- akcje objęte stop-lossem są zarezerwowane, więc przed sprzedażą trzeba go anulować.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from datetime import datetime, time, timedelta
from decimal import Decimal

from aurex_bots.core import Clock, MarketSnapshot, Order, OrderSide, OrderStatus
from aurex_bots.core.enums import OrderType
from aurex_bots.core.money import ZERO
from aurex_bots.core.types import new_id
from aurex_bots.execution import OrderKind
from aurex_bots.execution.store import TrackedOrder
from aurex_bots.integration.alpaca import (
    NEW_YORK,
    AlpacaAccount,
    AlpacaApiError,
    AlpacaDataClient,
    AlpacaOrder,
    AlpacaPosition,
    AlpacaTradingClient,
    AlpacaTransportError,
    OrderTicket,
)
from aurex_bots.processing.stock_instrument import broker_symbol, stock_id
from aurex_bots.risk import OpenOrderState
from aurex_bots.stocks.book import Lot, StockBook, whole

#: Po tym czasie kwotowania pobieramy od nowa; ``risk`` nie przyjmuje starszych niż 5 s.
_QUOTE_TTL = timedelta(seconds=2)
#: Kwotowanie obowiązuje, dopóki się nie zmieni, ale tak długa cisza znaczy, że nie ma handlu.
_QUOTE_LIMIT = timedelta(seconds=60)
_MAX_SPREAD = Decimal("0.01")
_STALE = timedelta(days=1)
_CENT = Decimal("0.01")
#: Po tym czasie zlecenie bez śladu w Alpace uznajemy za niewysłane.
_LOST_AFTER = timedelta(minutes=1)
_RELEASE_TRIES = 10
_RELEASE_WAIT_S = 0.5


class StockAccount:
    """Spełnia ``BasketPort``. :meth:`refresh` wczytuje stan konta, reszta z niego korzysta."""

    def __init__(
        self,
        *,
        bot_id: str,
        trading: AlpacaTradingClient,
        data: AlpacaDataClient,
        book: StockBook,
        clock: Clock,
        sleep: Callable[[float], None],
    ) -> None:
        self._bot_id = bot_id
        self._trading = trading
        self._data = data
        self._book = book
        self._clock = clock
        self._sleep = sleep
        self._broker: dict[str, AlpacaPosition] = {}
        self._foreign: tuple[AlpacaOrder, ...] = ()
        self._ids: dict[str, str] = {}
        self._quotes: dict[str, MarketSnapshot] = {}
        self._quoted_at: datetime | None = None
        self._watched: frozenset[str] = frozenset()
        self._mismatch_since: datetime | None = None
        self.mismatches: tuple[str, ...] = ()
        self.state: AlpacaAccount = trading.account()

    # --- stan ----------------------------------------------------------------------------

    def refresh(self) -> None:
        """Stan konta i los każdego zlecenia, także tego, którego wysłanie się urwało."""
        listed = self._trading.open_orders()
        seen = {o.client_order_id for top in listed for o in top.flat()}
        for order in listed:
            self._learn(order)
        for tracked in self._book.open():
            if tracked.client_order_id not in seen:
                self._ask(tracked)
        flat = (o for top in listed for o in top.flat())
        self._foreign = tuple(
            o for o in flat if self._book.get(o.client_order_id) is None and not o.is_final
        )
        self._broker = {p.symbol: p for p in self._trading.positions()}
        self.state = self._trading.account()

    @property
    def symbols(self) -> frozenset[str]:
        return frozenset(self._broker)

    def held(self, symbol: str) -> Decimal:
        """Liczba akcji według Alpaki, razem z ułamkiem."""
        position = self._broker.get(symbol)
        return ZERO if position is None else position.qty

    def last_price(self, symbol: str) -> Decimal | None:
        position = self._broker.get(symbol)
        return None if position is None else position.current_price

    def foreign_sales(self, symbol: str) -> Decimal:
        """Akcje zarezerwowane przez zlecenia sprzedaży spoza bota."""
        orders = (o for o in self._foreign if o.symbol == symbol and o.side == "sell")
        return sum((o.remaining for o in orders), start=ZERO)

    def working(self) -> list[TrackedOrder]:
        """Wejścia i wyjścia, które czekają na wykonanie."""
        return self._book.open(OrderKind.ENTRY, OrderKind.EXIT)

    def reconcile(self, *expected: Mapping[str, Lot]) -> None:
        """Porównuje zapisy bota z kontem.

        ``expected``: pozycje według zapisów w sąsiednich dniach. Split księguje się po stronie
        Alpaki o nieznanej godzinie, więc wokół jego dnia poprawna jest i stara, i nowa liczba.
        """
        problems = []
        for symbol in sorted(self.symbols.union(*expected)):
            real = self.held(symbol)
            recorded = {lots[symbol].quantity if symbol in lots else ZERO for lots in expected}
            if all(abs(real - quantity) >= 1 for quantity in recorded):
                noted = max(recorded)
                problems.append(f"{symbol}: na koncie {real:f}, według bota {noted:f}")
        problems += [f"{o.symbol}: zlecenie {o.side} spoza bota" for o in self._foreign]
        self.mismatches = tuple(problems)
        if not problems:
            self._mismatch_since = None
        elif self._mismatch_since is None:
            self._mismatch_since = self._clock.now()

    def explain(self, lots: Mapping[str, Lot]) -> None:
        """Dopisuje sprzedaże spoza bota, gdy na koncie jest mniej akcji niż w zapisach."""
        for symbol, lot in lots.items():
            if self.held(symbol) <= lot.quantity - 1:
                since = datetime.combine(lot.opened, time(), tzinfo=NEW_YORK)
                for order in self._trading.closed_orders(symbol, since):
                    for part in order.flat():
                        self._book.add_foreign_sale(part)

    # --- BasketPort ----------------------------------------------------------------------

    def equity(self) -> Decimal:
        return self.state.equity

    def positions(self) -> Mapping[str, Decimal]:
        """Tylko całe akcje; ułamek po splicie sprzedaje :mod:`protection`."""
        sizes = {stock_id(s): whole(p.qty) for s, p in self._broker.items()}
        return {i: q for i, q in sizes.items() if q != 0}

    def open_entries(self) -> tuple[OpenOrderState, ...]:
        return tuple(
            OpenOrderState(
                bot_id=t.order.bot_id,
                instrument_id=t.order.instrument_id,
                side=t.order.side,
                price=t.order.price,
                quantity=t.remaining,
            )
            for t in self._book.open(OrderKind.ENTRY)
            if t.order.price is not None and t.remaining > 0
        )

    def market(self, instrument_id: str) -> MarketSnapshot:
        symbol, now = broker_symbol(instrument_id), self._clock.now()
        fresh = self._quoted_at is not None and now - self._quoted_at <= _QUOTE_TTL
        if not fresh or symbol not in self._quotes:
            self._load_quotes(self._watched | self.symbols | {symbol})
        return self._quotes[symbol]

    def tradable(self, instrument_id: str) -> bool:
        """Czy jest świeże kwotowanie obu stron z normalnym spreadem."""
        return self._clock.now() - self.market(instrument_id).ts <= _QUOTE_LIMIT

    def watch(self, symbols: Collection[str]) -> None:
        """Spółki, o których ceny pytamy jednym zapytaniem."""
        self._watched = frozenset(symbols)

    def submit(self, order: Order) -> None:
        symbol = broker_symbol(order.instrument_id)
        if not order.reduce_only:
            self._send(
                order,
                OrderKind.ENTRY,
                OrderTicket(
                    client_order_id=order.client_order_id,
                    symbol=symbol,
                    side="buy" if order.side is OrderSide.BUY else "sell",
                    type="limit",
                    quantity=order.quantity,
                    limit_price=order.price,
                    stop_loss=order.protective_stop,
                    time_in_force="gtc",
                ),
            )
            return
        released = self.release(symbol)
        ticket = OrderTicket(
            client_order_id=order.client_order_id,
            symbol=symbol,
            side="buy" if order.side is OrderSide.BUY else "sell",
            type="limit",
            quantity=order.quantity,
            limit_price=order.price,
        )
        if released:
            self._send(order, OrderKind.EXIT, ticket)
        else:
            tracked = self._book.add(order, OrderKind.EXIT)
            self._book.reject(tracked, "stop-loss nie zwolnił jeszcze akcji")

    def cancel_entries(self) -> None:
        self._cancel_all(OrderKind.ENTRY)

    def cancel_unfilled(self) -> None:
        self._cancel_all(OrderKind.ENTRY, OrderKind.EXIT)

    def mismatch_since(self) -> datetime | None:
        return self._mismatch_since

    # --- stop-lossy ----------------------------------------------------------------------

    def release(self, symbol: str) -> bool:
        """Anuluje stop-lossy spółki i czeka na potwierdzenie."""
        for tracked in self._book.open(OrderKind.STOP, symbol=symbol):
            self.cancel(tracked)
        for _ in range(_RELEASE_TRIES):
            waiting = self._book.open(OrderKind.STOP, symbol=symbol)
            if not waiting:
                return True
            self._sleep(_RELEASE_WAIT_S)
            for tracked in waiting:
                self._ask(tracked)
        return not self._book.open(OrderKind.STOP, symbol=symbol)

    def place_stop(self, lot: Lot, quantity: Decimal, *, at_market: bool = False) -> bool:
        """Stop-loss na ``quantity`` akcji; ``at_market``, gdy cena już go przebiła.

        ``False``, gdy Alpaca odmówiła.
        """
        order = Order(
            client_order_id=Order.client_id_for(new_id("stop")),
            bot_id=self._bot_id,
            decision_id=lot.decision_id,
            instrument_id=stock_id(lot.symbol),
            side=OrderSide.SELL,
            type=OrderType.STOP_MARKET,
            quantity=quantity,
            stop_price=lot.stop,
            reduce_only=True,
            status=OrderStatus.SUBMITTED,
            created_at=self._clock.now(),
        )
        ticket = OrderTicket(
            client_order_id=order.client_order_id,
            symbol=lot.symbol,
            side="sell",
            type="market" if at_market else "stop",
            quantity=quantity,
            stop_price=None if at_market else lot.stop,
            time_in_force="day" if at_market else "gtc",
        )
        self._send(order, OrderKind.STOP, ticket)
        sent = self._book.get(order.client_order_id)
        return sent is not None and sent.status is not OrderStatus.REJECTED

    def cancel(self, tracked: TrackedOrder) -> None:
        order_id = self._ids.get(tracked.client_order_id)
        if order_id is None:
            self._ask(tracked)
            order_id = self._ids.get(tracked.client_order_id)
        if order_id is not None:
            self._trading.cancel(order_id)
            self._ask(tracked)

    # --- wnętrze -------------------------------------------------------------------------

    def _cancel_all(self, *kinds: OrderKind) -> None:
        for tracked in self._book.open(*kinds):
            self.cancel(tracked)

    def _send(self, order: Order, kind: OrderKind, ticket: OrderTicket) -> None:
        quote = self._quotes.get(ticket.symbol)
        tracked = self._book.add(order, kind, mid=None if quote is None else quote.mid)
        try:
            self._learn(self._trading.submit(ticket))
        except AlpacaApiError as exc:
            self._book.reject(tracked, exc.message or f"HTTP {exc.status}")
        except AlpacaTransportError:
            # Nie wiadomo, czy doszło. Rozstrzygnie to następny odczyt po identyfikatorze.
            return

    def _learn(self, order: AlpacaOrder) -> None:
        for part in order.flat():
            self._ids[part.client_order_id] = part.id
        self._book.apply(order)

    def _ask(self, tracked: TrackedOrder) -> None:
        order = self._trading.order_by_client_id(tracked.client_order_id)
        if order is not None:
            self._learn(order)
        elif self._clock.now() - tracked.order.created_at > _LOST_AFTER:
            self._book.reject(tracked, "zlecenie nie dotarło do Alpaki")

    def _load_quotes(self, symbols: Collection[str]) -> None:
        found = self._data.latest_quotes(sorted(symbols))
        now = self._clock.now()
        self._quoted_at = now
        self._quotes = {}
        for symbol in symbols:
            quote = found.get(symbol)
            instrument_id = stock_id(symbol)
            if (
                quote is not None
                and 0 < quote.bid <= quote.ask
                and quote.ask - quote.bid <= _MAX_SPREAD * quote.ask
                and now - quote.ts <= _QUOTE_LIMIT
            ):
                self._quotes[symbol] = MarketSnapshot(
                    instrument_id=instrument_id, bid=quote.bid, ask=quote.ask, ts=now
                )
                continue
            # Cena tylko do wyceny pozycji; stara data sprawia, że ``risk`` odrzuci zlecenie.
            price = _CENT
            if symbol in self._broker:
                price = self.last_price(symbol) or self._broker[symbol].avg_entry_price
            self._quotes[symbol] = MarketSnapshot(
                instrument_id=instrument_id, bid=price, ask=price, ts=now - _STALE
            )


__all__ = ["StockAccount"]
