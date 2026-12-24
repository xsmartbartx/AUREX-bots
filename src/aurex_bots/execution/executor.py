"""Wykonanie zatwierdzonych zleceń: idempotencja, stop-loss na giełdzie, rekonsyliacja.

Moduł przyjmuje wyłącznie :class:`Order` powstały z zaakceptowanej decyzji ``risk``
(ADR-B06). Najpierw zapisuje zlecenie u siebie, potem wysyła. Resztą zajmuje się
:meth:`Executor.sync`, wywoływany cyklicznie i po każdym starcie: porównuje zapis z giełdą i
doprowadza ją do stanu, jaki powinien być. Dzięki temu awaria w dowolnym miejscu kończy się
tak samo jak brak awarii:

- zlecenie, którego los jest nieznany, zostaje odnalezione po ``client_order_id`` albo
  wysłane ponownie z tym samym identyfikatorem, więc nie powstaje drugie;
- wykonanie liczy się raz, po ``fill_id``;
- pozycja bez pracującego zlecenia wyjścia zawsze ma stop-loss na całą ilość;
- niewykonane wyjście jest anulowane po ``exit_timeout``, a stop-loss wraca;
- wejście, którego nie udało się wysłać przez ``entry_window``, przepada, bo sygnał jest już
  nieaktualny; stop-loss i wyjście próbujemy wysłać do skutku.

Rozjazd z giełdą albo brak jej odpowiedzi zapala ``mismatch_since``; po czasie z polityki
ryzyka ``risk`` wstrzymuje konto.

Jedna luka jest nieunikniona: na rynku spot stop-loss blokuje monety, więc na czas zlecenia
wyjścia trzeba go zdjąć. Pozycja jest wtedy bez ochrony najwyżej przez ``exit_timeout``.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from decimal import Decimal

from aurex_bots.core import (
    Clock,
    Instrument,
    MarketSnapshot,
    Order,
    OrderSide,
    OrderStatus,
    OrderType,
)
from aurex_bots.core.errors import ConfigurationError
from aurex_bots.core.money import ZERO
from aurex_bots.execution.store import OrderKind, OrderStore, TrackedOrder
from aurex_bots.execution.venue import Venue, VenueState, VenueUnavailableError

#: Po tylu odrzuconych stop-lossach dla jednej pozycji nie próbujemy dalej, tylko alarmujemy.
_MAX_STOP_REJECTIONS = 3


def _ignore() -> None:
    """Domyślna reakcja na stop-loss, gdy nikt nie słucha."""


class Executor:
    """Spełnia ``ExecutionPort`` z ``strategy_runtime`` dla jednego instrumentu spot."""

    def __init__(
        self,
        *,
        instrument: Instrument,
        venue: Venue,
        store: OrderStore,
        clock: Clock,
        market: Callable[[], MarketSnapshot],
        on_stop_filled: Callable[[], None] = _ignore,
        exit_timeout: timedelta = timedelta(seconds=60),
        entry_window: timedelta = timedelta(seconds=60),
    ) -> None:
        if min(exit_timeout, entry_window) <= timedelta(0):
            msg = "exit_timeout i entry_window muszą być dodatnie"
            raise ConfigurationError(msg)
        self._instrument = instrument
        self._venue = venue
        self._store = store
        self._clock = clock
        self._market = market
        self._on_stop_filled = on_stop_filled
        self._exit_timeout = exit_timeout
        self._entry_window = entry_window
        self._state: VenueState | None = None
        self._mismatch: tuple[datetime, tuple[str, ...]] | None = None

    # --- ExecutionPort -------------------------------------------------------------------

    def equity(self) -> Decimal:
        if self._state is None:
            msg = "Stan konta nieznany: najpierw potrzebna udana synchronizacja"
            raise VenueUnavailableError(msg)
        return self._state.cash + self._state.position * self._market().mid

    def position_quantity(self) -> Decimal:
        return self._store.position()

    def market(self) -> MarketSnapshot:
        return self._market()

    def mismatch_since(self) -> datetime | None:
        return self._mismatch[0] if self._mismatch else None

    @property
    def mismatches(self) -> tuple[str, ...]:
        """Opis bieżących rozbieżności z giełdą."""
        return self._mismatch[1] if self._mismatch else ()

    def submit(self, order: Order) -> None:
        """Zapisuje zlecenie i próbuje je wysłać. Ponowne wywołanie niczego nie dubluje."""
        if order.status is not OrderStatus.SUBMITTED:
            msg = f"Zlecenie {order.client_order_id} nie ma zgody na wysłanie ({order.status})"
            raise ConfigurationError(msg)
        if (
            order.type is not OrderType.LIMIT
            or order.instrument_id != self._instrument.instrument_id
        ):
            msg = (
                f"Zlecenie {order.client_order_id} nie pochodzi z decyzji risk dla tego instrumentu"
            )
            raise ConfigurationError(msg)
        kind = OrderKind.EXIT if order.reduce_only else OrderKind.ENTRY
        self._store.add(TrackedOrder(order=order, kind=kind, status=order.status))
        self.sync()

    def cancel_entries(self) -> None:
        entries = [o for o in self._store.open_orders(OrderKind.ENTRY) if not o.cancel_requested]
        for tracked in entries:
            self._request_cancel(tracked)
        if entries:
            self.sync()

    def cancel_unfilled(self) -> None:
        for tracked in self._store.open_orders(OrderKind.ENTRY, OrderKind.EXIT):
            self._request_cancel(tracked)
        self.sync()

    # --- synchronizacja ------------------------------------------------------------------

    def sync(self) -> bool:
        """Uzgadnia nasz zapis z giełdą. ``False``, gdy giełda nie odpowiedziała."""
        try:
            self._refresh()
            self._cancel_requested()
            self._send_pending()
            self._protect()
            self._refresh()
            self._state = self._venue.state()
        except VenueUnavailableError as exc:
            self._report([f"giełda nie odpowiada: {exc}"])
            return False
        self._report(self._reconcile(self._state))
        return True

    def _refresh(self) -> None:
        """Pobiera nowe wykonania i losy otwartych zleceń."""
        for fill in self._venue.fills(after=self._store.fill_count()):
            tracked = self._store.get(fill.client_order_id)
            stopped = tracked is not None and tracked.kind is OrderKind.STOP
            if stopped:
                # Reszta wejścia odkupiłaby to, co właśnie sprzedał stop-loss.
                for entry in self._store.open_orders(OrderKind.ENTRY):
                    self._request_cancel(entry)
            if self._store.add_fill(fill) and stopped:
                self._on_stop_filled()
        for tracked in self._store.open_orders():
            seen = self._venue.order(tracked.client_order_id)
            if seen is None:
                continue  # nie dotarło: wyśle je _send_pending albo zgłosi _reconcile
            # Ilość liczymy z własnych wykonań, więc pozycja i ochrona zawsze się zgadzają.
            filled = self._store.filled(tracked.client_order_id)
            # Giełda zamknęła zlecenie, ale jego wykonania jeszcze do nas nie przyszły.
            lagging = not seen.is_open and filled < seen.filled
            status = OrderStatus.PARTIALLY_FILLED if lagging else seen.status
            updated = tracked.model_copy(
                update={"status": status, "filled": filled, "reason": seen.reason}
            )
            if updated != tracked:
                self._store.update(updated)

    def _request_cancel(self, tracked: TrackedOrder) -> None:
        self._store.update(tracked.model_copy(update={"cancel_requested": True}))

    def _cancel_requested(self) -> None:
        now = self._clock.now()
        for tracked in self._store.open_orders(OrderKind.EXIT):
            if now - tracked.order.created_at >= self._exit_timeout:
                self._request_cancel(tracked)
        self._cancel([o for o in self._store.open_orders() if o.cancel_requested])

    def _cancel(self, orders: list[TrackedOrder]) -> None:
        for tracked in orders:
            self._venue.cancel(tracked.client_order_id)
            if self._venue.order(tracked.client_order_id) is None:
                # Nie dotarło na giełdę, więc wystarczy zamknąć je u nas. Gdyby dotarło
                # spóźnione, _reconcile znajdzie je i anuluje.
                self._store.update(tracked.model_copy(update={"status": OrderStatus.CANCELED}))
        if orders:
            self._refresh()

    def _send_pending(self) -> None:
        """Wysyła wejścia i wyjścia, których giełda jeszcze nie potwierdziła."""
        oldest = self._clock.now() - self._entry_window
        pending = []
        for tracked in self._store.open_orders(OrderKind.ENTRY, OrderKind.EXIT):
            if tracked.status is not OrderStatus.SUBMITTED:
                continue
            if tracked.kind is OrderKind.ENTRY and tracked.order.created_at < oldest:
                expired = {"status": OrderStatus.EXPIRED, "reason": "nie wysłano na czas"}
                self._store.update(tracked.model_copy(update=expired))
                continue
            pending.append(tracked)
        for tracked in pending:
            if tracked.kind is OrderKind.EXIT:
                # Na rynku spot stop-loss blokuje monety, które mamy sprzedać.
                self._cancel(self._store.open_orders(OrderKind.STOP))
            self._venue.submit(tracked.order)
        if pending:
            self._refresh()

    def _protect(self) -> None:
        """Pilnuje, żeby stop-loss obejmował dokładnie całą pozycję."""
        if self._store.open_orders(OrderKind.EXIT):
            return
        unsent = [
            s for s in self._store.open_orders(OrderKind.STOP) if s.status is OrderStatus.SUBMITTED
        ]
        if (unsent or self._store.position() != self._covered()) and self._emergency_open():
            return
        for stop in unsent:
            self._venue.submit(stop.order)
        self._refresh()

        position = self._store.position()
        missing = position - self._covered()
        if missing == ZERO:
            return
        if missing < self._instrument.min_quantity:
            # Za dużo ochrony albo dokładka mniejsza niż minimum giełdy: jeden nowy stop.
            self._cancel(self._store.open_orders(OrderKind.STOP))
            position = self._store.position()
            missing = position - self._covered()
        entry = self._last_entry()
        if missing < self._instrument.min_quantity or entry is None:
            return
        earlier = [
            o
            for o in self._store.orders()
            if o.kind is OrderKind.STOP and o.order.decision_id == entry.decision_id
        ]
        if sum(o.status is OrderStatus.REJECTED for o in earlier) >= _MAX_STOP_REJECTIONS:
            return
        stop = self._new_stop(entry, missing, number=len(earlier))
        self._store.add(stop)
        self._venue.submit(stop.order)

    def _emergency_open(self) -> bool:
        """Czy ``watchdog`` właśnie zamyka pozycję; nowy stop-loss zablokowałby mu monety."""
        return any(
            Order.is_emergency_id(o.client_order_id) for o in self._venue.state().open_orders
        )

    def _covered(self) -> Decimal:
        return sum((s.remaining for s in self._store.open_orders(OrderKind.STOP)), start=ZERO)

    def _last_entry(self) -> Order | None:
        """Zlecenie, z którego pochodzi obecna pozycja. Liczą się wykonania, nie statusy."""
        for fill in reversed(self._store.fills()):
            tracked = self._store.get(fill.client_order_id)
            if tracked is not None and tracked.kind is OrderKind.ENTRY:
                return tracked.order
        return None

    def _new_stop(self, entry: Order, quantity: Decimal, *, number: int) -> TrackedOrder:
        order = Order(
            client_order_id=Order.client_id_for(f"{entry.decision_id}:stop:{number}"),
            bot_id=entry.bot_id,
            decision_id=entry.decision_id,
            instrument_id=entry.instrument_id,
            side=OrderSide.SELL if entry.side is OrderSide.BUY else OrderSide.BUY,
            type=OrderType.STOP_MARKET,
            quantity=quantity,
            stop_price=entry.protective_stop,
            reduce_only=True,
            status=OrderStatus.SUBMITTED,
            created_at=self._clock.now(),
        )
        return TrackedOrder(order=order, kind=OrderKind.STOP, status=order.status)

    def _reconcile(self, state: VenueState) -> list[str]:
        """Porównuje dwa niezależne zapisy i zwraca rozbieżności."""
        problems = []
        position = self._store.position()
        if position != state.position:
            problems.append(f"pozycja: u nas {position}, na giełdzie {state.position}")
        ours = {o.client_order_id for o in self._store.open_orders()}
        theirs = {o.client_order_id for o in state.open_orders}
        for client_order_id in sorted(theirs - ours):
            known = self._store.get(client_order_id)
            if known is None and Order.is_emergency_id(client_order_id):
                continue
            if known is None:
                problems.append(f"obce zlecenie na giełdzie: {client_order_id}")
                continue
            # Nasze, uznane za nieudane, ale dotarło spóźnione: następny przebieg je anuluje.
            late = {"status": OrderStatus.ACCEPTED, "cancel_requested": True}
            self._store.update(known.model_copy(update=late))
            problems.append(f"spóźnione zlecenie na giełdzie: {client_order_id}")
        problems += [f"zlecenia nie ma na giełdzie: {i}" for i in sorted(ours - theirs)]
        problems += [
            f"wykonanie bez naszego zlecenia: {f.fill_id}"
            for f in self._store.fills()
            if self._store.get(f.client_order_id) is None
            and not Order.is_emergency_id(f.client_order_id)
        ]
        exiting = bool(self._store.open_orders(OrderKind.EXIT)) or any(
            Order.is_emergency_id(i) for i in theirs
        )
        covered = self._covered()
        # Resztki poniżej minimum giełdy nie da się objąć zleceniem.
        if not exiting and position - covered >= self._instrument.min_quantity:
            problems.append(f"pozycja {position} ma stop-loss tylko na {covered}")
        return problems

    def _report(self, problems: list[str]) -> None:
        """Rozbieżność trwa od pierwszego nieudanego przebiegu do pierwszego zgodnego."""
        if not problems:
            self._mismatch = None
        else:
            since = self._mismatch[0] if self._mismatch else self._clock.now()
            self._mismatch = (since, tuple(problems))


__all__ = ["Executor"]
