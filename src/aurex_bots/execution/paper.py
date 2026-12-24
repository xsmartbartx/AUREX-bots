"""Giełda na niby: prawdziwe kwotowania, symulowane wykonanie (tryb paper).

Zasady wykonania są ostrożne:

- Zlecenie działa dopiero po ``latency_ms`` z modelu kosztów.
- Kupno wykonuje się po ``ask``, sprzedaż po ``bid``, z poślizgiem z modelu kosztów i opłatą
  taker. Zlecenie z limitem nigdy nie dostaje ceny gorszej niż limit.
- Jedno kwotowanie wykonuje najwyżej tyle, ile jest na najlepszej cenie, więc większe
  zlecenia wypełniają się po kawałku.
- Stop-loss uruchamia ``bid`` na poziomie ceny aktywacji lub niżej. Po przerwie w pracy
  wykona się po pierwszej dostępnej cenie, nawet dużo gorszej.

Stan (gotówka, monety, zlecenia, wykonania) jest w pliku SQLite i przeżywa restart, tak jak
przeżywa go prawdziwa giełda. Z jednego pliku może korzystać kilka procesów, np. bot i
``watchdog``: każda zmiana zaczyna się od blokady i odczytu bieżącego stanu. To
osobny plik niż zapis modułu wykonania, bo rekonsyliacja ma sens tylko między dwoma
niezależnymi zapisami.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Self

from pydantic import Field

from aurex_bots.core import (
    Clock,
    ConfigurationError,
    Fill,
    Instrument,
    InstrumentType,
    Liquidity,
    Order,
    OrderSide,
    OrderStatus,
    OrderType,
    Quote,
)
from aurex_bots.core.models import DomainModel
from aurex_bots.core.money import ZERO
from aurex_bots.core.types import InstrumentId, NonNegativeAmount, UtcDatetime
from aurex_bots.execution.venue import VenueOrder, VenueState
from aurex_bots.processing import CostModel

_BPS = Decimal(10_000)


class _Resting(DomainModel):
    order: VenueOrder
    active_from: UtcDatetime
    #: Stop-loss po osiągnięciu ceny aktywacji jest już zleceniem rynkowym.
    triggered: bool = False


class _Book(DomainModel):
    instrument_id: InstrumentId
    cash: NonNegativeAmount
    position: NonNegativeAmount = ZERO
    orders: tuple[_Resting, ...] = ()
    fills: tuple[Fill, ...] = Field(default=())


class PaperVenue:
    def __init__(
        self,
        path: str | Path,
        *,
        instrument: Instrument,
        costs: CostModel,
        clock: Clock,
        starting_cash: Decimal,
        adv_notional: Decimal,
    ) -> None:
        if instrument.type is not InstrumentType.SPOT:
            msg = "Symulacja paper obsługuje na razie tylko rynek spot"
            raise ConfigurationError(msg)
        if costs.instrument_id != instrument.instrument_id:
            msg = "Model kosztów dotyczy innego instrumentu"
            raise ConfigurationError(msg)
        self._instrument = instrument
        self._costs = costs
        self._clock = clock
        self._adv = adv_notional
        self._db = sqlite3.connect(str(path), isolation_level=None)
        self._db.execute("CREATE TABLE IF NOT EXISTS book (id INTEGER PRIMARY KEY, body TEXT)")
        opening = _Book(instrument_id=instrument.instrument_id, cash=starting_cash)
        self._db.execute(
            "INSERT INTO book VALUES (1, ?) ON CONFLICT (id) DO NOTHING",
            [opening.model_dump_json()],
        )
        self._version = -1
        self._book = opening
        self._reload()
        if self._book.instrument_id != instrument.instrument_id:
            self.close()
            msg = f"Plik {path} należy do {self._book.instrument_id}"
            raise ConfigurationError(msg)

    def close(self) -> None:
        self._db.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    # --- Venue ---------------------------------------------------------------------------

    def submit(self, order: Order) -> None:
        if order.instrument_id != self._instrument.instrument_id:
            msg = f"Subkonto paper nie handluje {order.instrument_id}"
            raise ConfigurationError(msg)
        with self._exclusive():
            if self.order(order.client_order_id) is None:
                self._accept(order)

    def _accept(self, order: Order) -> None:
        reason = self._rejection(order)
        accepted = VenueOrder(
            client_order_id=order.client_order_id,
            instrument_id=order.instrument_id,
            side=order.side,
            type=order.type,
            quantity=order.quantity,
            price=order.price,
            stop_price=order.stop_price,
            reduce_only=order.reduce_only,
            status=OrderStatus.REJECTED if reason else OrderStatus.ACCEPTED,
            reason=reason,
        )
        active_from = self._clock.now() + timedelta(milliseconds=self._costs.latency_ms)
        resting = _Resting(order=accepted, active_from=active_from)
        self._update(orders=(*self._book.orders, resting))

    def cancel(self, client_order_id: str) -> None:
        with self._exclusive():
            order = self.order(client_order_id)
            if order is not None and order.is_open:
                canceled = order.model_copy(update={"status": OrderStatus.CANCELED})
                self._update(orders=self._with_orders({client_order_id: canceled}))

    def order(self, client_order_id: str) -> VenueOrder | None:
        self._reload()
        return next(
            (r.order for r in self._book.orders if r.order.client_order_id == client_order_id),
            None,
        )

    def state(self) -> VenueState:
        self._reload()
        return VenueState(
            as_of=self._clock.now(),
            cash=self._book.cash,
            position=self._book.position,
            open_orders=tuple(r.order for r in self._book.orders if r.order.is_open),
        )

    def fills(self, *, after: int) -> Sequence[Fill]:
        self._reload()
        return self._book.fills[after:]

    # --- rynek ---------------------------------------------------------------------------

    def on_quote(self, quote: Quote) -> None:
        """Dopasowuje aktywne zlecenia do nowego kwotowania."""
        if quote.instrument_id != self._instrument.instrument_id:
            return
        self._reload()
        if any(r.order.is_open for r in self._book.orders):
            with self._exclusive():
                self._match(quote)

    def _match(self, quote: Quote) -> None:
        available = {OrderSide.BUY: quote.ask_size, OrderSide.SELL: quote.bid_size}
        for resting in self._book.orders:
            order = resting.order
            if not order.is_open or quote.received_at < resting.active_from:
                continue
            reference = quote.ask if order.side is OrderSide.BUY else quote.bid
            if not (resting.triggered or _is_marketable(order, reference)):
                continue
            if order.type is OrderType.STOP_MARKET and not resting.triggered:
                self._mark_triggered(order.client_order_id)
            quantity = self._instrument.floor_quantity(min(order.remaining, available[order.side]))
            if quantity <= ZERO:
                continue
            available[order.side] -= quantity
            self._fill(order, quantity, reference, quote)

    # --- wnętrze -------------------------------------------------------------------------

    def _rejection(self, order: Order) -> str:
        """Powód odrzucenia, jaki podałaby giełda, albo pusty tekst."""
        price = order.price or order.stop_price
        stop_loss = order.type is OrderType.STOP_MARKET and order.side is OrderSide.SELL
        if not (order.type is OrderType.LIMIT or stop_loss) or price is None:
            return f"nieobsługiwane zlecenie {order.side} {order.type}"
        if order.quantity < self._instrument.min_quantity:
            return f"ilość poniżej minimum {self._instrument.min_quantity}"
        if not order.reduce_only and order.quantity * price < self._instrument.min_notional:
            return f"nominał poniżej minimum {self._instrument.min_notional}"
        open_orders = [r.order for r in self._book.orders if r.order.is_open]
        if order.side is OrderSide.SELL:
            locked = sum((o.remaining for o in open_orders if not _is_buy(o)), start=ZERO)
            enough = order.quantity <= self._book.position - locked
            return "" if enough else "za mało wolnych monet"
        rate = 1 + self._costs.fee_rate(Liquidity.TAKER)
        reserved = sum(
            (o.remaining * (o.price or ZERO) * rate for o in open_orders if _is_buy(o)),
            start=ZERO,
        )
        enough = order.quantity * price * rate <= self._book.cash - reserved
        return "" if enough else "za mało gotówki"

    def _fill(self, order: VenueOrder, quantity: Decimal, reference: Decimal, quote: Quote) -> None:
        buying = _is_buy(order)
        slip = self._costs.slippage.bps(quantity * reference, self._adv) / _BPS
        price = self._instrument.round_price(
            reference * (1 + slip if buying else 1 - slip), up=buying
        )
        if order.type is OrderType.LIMIT and order.price is not None:
            price = min(price, order.price) if buying else max(price, order.price)
        fee = quantity * price * self._costs.fee_rate(Liquidity.TAKER)
        filled = order.filled + quantity
        done = filled == order.quantity
        updated = order.model_copy(
            update={
                "filled": filled,
                "status": OrderStatus.FILLED if done else OrderStatus.PARTIALLY_FILLED,
            }
        )
        fill = Fill(
            fill_id=f"paper-{len(self._book.fills) + 1:08d}",
            client_order_id=order.client_order_id,
            instrument_id=order.instrument_id,
            side=order.side,
            price=price,
            quantity=quantity,
            fee=fee,
            fee_currency=self._instrument.quote_currency,
            exchange_ts=quote.exchange_ts or quote.received_at,
            received_ts=self._clock.now(),
        )
        sign = 1 if buying else -1
        self._update(
            cash=self._book.cash - sign * quantity * price - fee,
            position=self._book.position + sign * quantity,
            orders=self._with_orders({order.client_order_id: updated}),
            fills=(*self._book.fills, fill),
        )

    def _mark_triggered(self, client_order_id: str) -> None:
        self._update(
            orders=tuple(
                r.model_copy(update={"triggered": True})
                if r.order.client_order_id == client_order_id
                else r
                for r in self._book.orders
            )
        )

    def _with_orders(self, changed: dict[str, VenueOrder]) -> tuple[_Resting, ...]:
        return tuple(
            r.model_copy(update={"order": changed.get(r.order.client_order_id, r.order)})
            for r in self._book.orders
        )

    def _update(self, **changes: object) -> None:
        # Walidacja przed zapisem: ujemna gotówka lub monety to błąd symulacji, nie stan.
        self._book = _Book.model_validate({**dict(self._book), **changes})

    def _reload(self) -> None:
        """Czyta stan, jeśli od ostatniego odczytu zmienił go inny proces."""
        version = self._db.execute("PRAGMA data_version").fetchone()[0]
        if version != self._version:
            body = self._db.execute("SELECT body FROM book WHERE id = 1").fetchone()[0]
            self._book = _Book.model_validate_json(body)
            self._version = version

    @contextmanager
    def _exclusive(self) -> Iterator[None]:
        """Zmiana stanu widoczna dla innych w całości albo wcale."""
        self._db.execute("BEGIN IMMEDIATE")
        self._reload()
        before = self._book
        try:
            yield
            if self._book is not before:
                self._db.execute(
                    "UPDATE book SET body = ? WHERE id = 1", [self._book.model_dump_json()]
                )
            self._db.execute("COMMIT")
        except BaseException:
            self._db.execute("ROLLBACK")
            self._book = before
            raise


def _is_buy(order: VenueOrder) -> bool:
    return order.side is OrderSide.BUY


def _is_marketable(order: VenueOrder, reference: Decimal) -> bool:
    """Czy po cenie ``reference`` zlecenie może się wykonać."""
    if order.stop_price is not None:
        return reference <= order.stop_price  # stop-loss pozycji długiej
    if order.price is None:
        return False
    return reference <= order.price if _is_buy(order) else reference >= order.price


__all__ = ["PaperVenue"]
