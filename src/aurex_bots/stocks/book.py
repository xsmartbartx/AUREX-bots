"""Pamięć bota: zlecenia, wykonania i pozycje, które z nich wynikają.

Alpaca zna liczbę akcji, ale nie wie, który stop zatwierdził ``risk`` ani od kiedy bot trzyma
spółkę. To odtwarza się stąd, także po restarcie. Zlecenie jest zapisane, zanim wyjdzie do
Alpaki, a wykonania liczą się z różnicy między jej licznikiem a tym zapisem, więc żadne nie
zniknie ani nie policzy się dwa razy.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import ROUND_FLOOR, Decimal

from aurex_bots.core import Clock, Fill, Order, OrderSide, OrderStatus
from aurex_bots.core.enums import OrderType
from aurex_bots.core.money import ZERO
from aurex_bots.execution import OrderKind, OrderStore
from aurex_bots.execution.store import TrackedOrder
from aurex_bots.integration.alpaca import NEW_YORK, AlpacaOrder
from aurex_bots.ledger import BotLedger
from aurex_bots.processing.stock_instrument import broker_symbol, stock_id

CENT = Decimal("0.01")
#: Zakończenia sprzedaży, której bot nie zlecił: ręcznej albo z wyłącznika.
FOREIGN = "unknown"

#: ``held`` to stop czekający na pełne wykonanie wejścia: jeszcze niczego nie chroni.
_STATUS = {
    "held": OrderStatus.SUBMITTED,
    "partially_filled": OrderStatus.PARTIALLY_FILLED,
    "filled": OrderStatus.FILLED,
    "canceled": OrderStatus.CANCELED,
    "replaced": OrderStatus.CANCELED,
    "expired": OrderStatus.EXPIRED,
    "rejected": OrderStatus.REJECTED,
}


@dataclass(frozen=True, slots=True)
class Split:
    symbol: str
    #: Pierwsza sesja z nową liczbą akcji.
    day: date
    #: Ile nowych akcji zastępuje jedną starą.
    ratio: Decimal


@dataclass(frozen=True, slots=True)
class Lot:
    """Otwarta pozycja według zapisów bota."""

    symbol: str
    quantity: Decimal
    #: Zatwierdzony stop-loss, przeliczony po splitach.
    stop: Decimal
    opened: date
    decision_id: str


@dataclass(frozen=True, slots=True)
class Closing:
    day: date
    by_stop: bool


@dataclass(slots=True)
class _Running:
    quantity: Decimal
    stop: Decimal
    opened: date
    decision_id: str
    seen: date


def new_york_day(moment: datetime) -> date:
    return moment.astimezone(NEW_YORK).date()


def whole(quantity: Decimal) -> Decimal:
    return quantity.to_integral_value(rounding=ROUND_FLOOR)


class StockBook:
    def __init__(self, store: OrderStore, journal: BotLedger, clock: Clock) -> None:
        self._store = store
        self._journal = journal
        self._clock = clock
        self._orders = {t.client_order_id: t for t in store.orders()}
        self._fills = store.fills()
        # Poprzedni proces mógł paść między zapisem tutaj a wpisem do dziennika.
        for tracked in self._orders.values():
            self._mirror(tracked)
        for fill in self._fills:
            self._mirror_fill(fill)

    # --- zlecenia ------------------------------------------------------------------------

    def get(self, client_order_id: str) -> TrackedOrder | None:
        return self._orders.get(client_order_id)

    def open(self, *kinds: OrderKind, symbol: str | None = None) -> list[TrackedOrder]:
        return [
            t
            for t in self._orders.values()
            if t.is_open
            and (not kinds or t.kind in kinds)
            and (symbol is None or broker_symbol(t.order.instrument_id) == symbol)
        ]

    def entry_for(self, decision_id: str) -> TrackedOrder | None:
        """Zlecenie wejścia, które powstało z tej decyzji ``risk``."""
        return next(
            (
                t
                for t in self._orders.values()
                if t.kind is OrderKind.ENTRY and t.order.decision_id == decision_id
            ),
            None,
        )

    def add(self, order: Order, kind: OrderKind, *, mid: Decimal | None = None) -> TrackedOrder:
        """``mid``: środek rynku przy składaniu; od niego liczy się poślizg."""
        tracked = TrackedOrder(order=order, kind=kind, status=OrderStatus.SUBMITTED)
        self._store.add(tracked)
        self._orders[tracked.client_order_id] = tracked
        self._mirror(tracked, mid)
        return tracked

    def reject(self, tracked: TrackedOrder, reason: str) -> None:
        self._save(tracked, OrderStatus.REJECTED, reason)

    def apply(self, seen: AlpacaOrder) -> None:
        """Stan zlecenia według Alpaki, razem ze stop-lossem podpiętym do wejścia."""
        tracked = self._orders.get(seen.client_order_id)
        if tracked is None:
            return
        self._count(seen, tracked.order.instrument_id)
        reason = "zmienione przez Alpakę" if seen.status == "replaced" else ""
        self._save(tracked, _STATUS.get(seen.status, OrderStatus.ACCEPTED), reason)
        for leg in seen.legs:
            if leg.client_order_id not in self._orders:
                self._adopt(tracked, leg)
            self.apply(leg)

    def add_foreign_sale(self, seen: AlpacaOrder) -> None:
        """Sprzedaż spoza bota: ręczna w panelu Alpaki albo z wyłącznika."""
        if seen.side == "sell" and seen.client_order_id not in self._orders:
            self._count(seen, stock_id(seen.symbol))

    # --- pozycje -------------------------------------------------------------------------

    def lots(self, splits: Iterable[Split], on: date) -> dict[str, Lot]:
        """Pozycje w liczbie akcji i cenach obowiązujących w dniu ``on``."""
        running, _ = self._replay(tuple(splits), on)
        return {
            symbol: Lot(symbol, r.quantity, r.stop.quantize(CENT), r.opened, r.decision_id)
            for symbol, r in running.items()
        }

    def closings(self, splits: Iterable[Split], on: date) -> dict[str, Closing]:
        """Ostatnie zamknięcie każdej spółki, którą bot miał."""
        return self._replay(tuple(splits), on)[1]

    def first_day(self) -> date | None:
        """Najwcześniejszy dzień wykonania; od niego trzeba znać splity."""
        return min((new_york_day(f.exchange_ts) for f in self._fills), default=None)

    def rejections_in_row(self) -> int:
        return self._store.rejections_in_row()

    # --- wnętrze -------------------------------------------------------------------------

    def _replay(
        self, splits: Sequence[Split], on: date
    ) -> tuple[dict[str, _Running], dict[str, Closing]]:
        ratios: defaultdict[str, list[Split]] = defaultdict(list)
        for split in splits:
            ratios[split.symbol].append(split)
        running: dict[str, _Running] = {}
        closings: dict[str, Closing] = {}

        def advance(symbol: str, day: date) -> None:
            lot = running[symbol]
            for split in ratios[symbol]:
                if lot.seen < split.day <= day:
                    lot.quantity *= split.ratio
                    lot.stop /= split.ratio
            lot.seen = max(lot.seen, day)

        for fill in self._fills:
            symbol, day = broker_symbol(fill.instrument_id), new_york_day(fill.exchange_ts)
            tracked = self._orders.get(fill.client_order_id)
            if symbol in running:
                advance(symbol, day)
            if fill.side is OrderSide.BUY:
                if symbol in running and running[symbol].quantity >= 1:
                    running[symbol].quantity += fill.quantity
                elif tracked is not None and tracked.order.protective_stop is not None:
                    order = tracked.order
                    stop = tracked.order.protective_stop
                    running[symbol] = _Running(fill.quantity, stop, day, order.decision_id, day)
            elif symbol in running:
                running[symbol].quantity -= fill.quantity
                # Po splicie może zostać ułamek akcji, którego stop już nie obejmuje.
                if running[symbol].quantity < 1:
                    del running[symbol]
                    by_stop = tracked is not None and tracked.kind is OrderKind.STOP
                    closings[symbol] = Closing(day, by_stop)
        for symbol in running:
            advance(symbol, on)
        return running, closings

    def _adopt(self, entry: TrackedOrder, leg: AlpacaOrder) -> None:
        """Stop-loss z OTO tworzy Alpaca, więc poznajemy go dopiero z jej odpowiedzi."""
        if leg.side != "sell" or leg.qty is None or leg.stop_price is None:
            return
        order = Order(
            client_order_id=leg.client_order_id,
            bot_id=entry.order.bot_id,
            decision_id=entry.order.decision_id,
            instrument_id=entry.order.instrument_id,
            side=OrderSide.SELL,
            type=OrderType.STOP_MARKET,
            quantity=leg.qty,
            stop_price=leg.stop_price,
            reduce_only=True,
            status=OrderStatus.SUBMITTED,
            created_at=leg.submitted_at,
        )
        self.add(order, OrderKind.STOP)

    def _filled(self, client_order_id: str) -> list[Fill]:
        return [f for f in self._fills if f.client_order_id == client_order_id]

    def _count(self, seen: AlpacaOrder, instrument_id: str) -> None:
        """Dopisuje różnicę między licznikiem Alpaki a tym, co już zapisano."""
        known = self._filled(seen.client_order_id)
        quantity = seen.filled_qty - sum((f.quantity for f in known), start=ZERO)
        if quantity <= 0 or seen.filled_avg_price is None:
            return
        spent = sum((f.quantity * f.price for f in known), start=ZERO)
        price = (seen.filled_avg_price * seen.filled_qty - spent) / quantity if known else ZERO
        now = self._clock.now()
        fill = Fill(
            fill_id=f"{seen.id}:{seen.filled_qty.normalize():f}"[:64],
            client_order_id=seen.client_order_id,
            instrument_id=instrument_id,
            side=OrderSide(seen.side),
            price=price if price > 0 else seen.filled_avg_price,
            quantity=quantity,
            fee=ZERO,  # konto paper nie nalicza opłat
            fee_currency="USD",
            exchange_ts=min(seen.filled_at or now, now),
            received_ts=now,
        )
        self._store.add_fill(fill)
        self._fills.append(fill)
        self._mirror_fill(fill)

    def _save(self, tracked: TrackedOrder, status: OrderStatus, reason: str) -> None:
        filled = sum((f.quantity for f in self._filled(tracked.client_order_id)), start=ZERO)
        if (status, filled) == (tracked.status, tracked.filled):
            return
        updated = tracked.model_copy(
            update={"status": status, "filled": filled, "reason": reason or tracked.reason}
        )
        self._store.update(updated)
        self._orders[tracked.client_order_id] = updated
        self._mirror(updated)

    def _mirror(self, tracked: TrackedOrder, mid: Decimal | None = None) -> None:
        self._journal.record_order(
            tracked.order,
            purpose=tracked.kind.value,
            status=tracked.status,
            filled=tracked.filled,
            reason=tracked.reason,
            mid=mid,
        )

    def _mirror_fill(self, fill: Fill) -> None:
        tracked = self._orders.get(fill.client_order_id)
        self._journal.record_fill(fill, purpose=FOREIGN if tracked is None else tracked.kind.value)


__all__ = ["CENT", "Closing", "Lot", "Split", "StockBook", "new_york_day", "whole"]
