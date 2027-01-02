"""Pilnuje, żeby każda pozycja miała stop-loss na całą liczbę akcji i we właściwej cenie.

Stop może zniknąć albo przestać pasować: gdy wejście wykonało się tylko częściowo, gdy Alpaca
anulowała zlecenie starsze niż 90 dni, gdy wyjście się nie udało i gdy spółka dzieli akcje.
Przed splitem stop schodzi z giełdy, bo stara cena zamknęłaby pozycję zaraz po otwarciu.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from datetime import datetime, timedelta
from decimal import Decimal

from aurex_bots.core import Clock
from aurex_bots.core.money import ZERO
from aurex_bots.execution import OrderKind
from aurex_bots.stocks.account import StockAccount
from aurex_bots.stocks.book import CENT, Lot, StockBook, whole

#: Przerwa po odmowie, żeby nie składać co chwilę tego samego zlecenia.
_RETRY_AFTER = timedelta(minutes=2)


class StopKeeper:
    def __init__(self, account: StockAccount, book: StockBook, clock: Clock) -> None:
        self._account = account
        self._book = book
        self._clock = clock
        self._wait_until: dict[str, datetime] = {}

    def keep(self, lots: Mapping[str, Lot], *, removed: Collection[str], is_open: bool) -> None:
        """``removed``: spółki, które przed następną sesją dzielą akcje."""
        for symbol, lot in sorted(lots.items()):
            if symbol in removed:
                if self._book.open(OrderKind.STOP, symbol=symbol):
                    self._account.release(symbol)
            elif not self._book.open(OrderKind.ENTRY, OrderKind.EXIT, symbol=symbol):
                self._cover(lot, is_open=is_open)

    def _cover(self, lot: Lot, *, is_open: bool) -> None:
        account, symbol = self._account, lot.symbol
        stops = self._book.open(OrderKind.STOP, symbol=symbol)
        held = account.held(symbol)
        size = whole(held)
        # Stop, o którym jeszcze nie wiadomo, czy dotarł, też się liczy: drugi sprzedałby za dużo.
        covered = sum((t.remaining for t in stops), start=ZERO)
        misplaced = any(abs((t.order.stop_price or ZERO) - lot.stop) > CENT for t in stops)
        # Alpaca pokazuje pozycję z opóźnieniem, więc za duży jest dopiero stop, który
        # przekracza także liczbę akcji z zapisów bota.
        if misplaced or covered > max(size, whole(lot.quantity)):
            if not account.release(symbol):
                return
            covered = ZERO
        if self._clock.now() < self._wait_until.get(symbol, self._clock.now()):
            return
        missing = size - covered - account.foreign_sales(symbol)
        if missing > 0:
            self._add(lot, missing, is_open=is_open)
        fraction = held - size
        if is_open and held > 0 and fraction > 0:
            # Stop-loss na ułamek akcji nie może czekać do odwołania, więc ułamek sprzedajemy.
            self._try(lot, fraction, at_market=True)

    def _add(self, lot: Lot, quantity: Decimal, *, is_open: bool) -> None:
        price = self._account.last_price(lot.symbol)
        if price is None:
            return
        if price > lot.stop:
            self._try(lot, quantity, at_market=False)
        elif is_open and abs(self._account.held(lot.symbol) - lot.quantity) < 1:
            # Cena przebiła stop, gdy go nie było. Gdy nie zgadza się liczba akcji, niska cena
            # może być skutkiem nieznanego splitu, więc bot nie sprzedaje i zgłasza rozbieżność.
            self._try(lot, quantity, at_market=True)

    def _try(self, lot: Lot, quantity: Decimal, *, at_market: bool) -> None:
        if not self._account.place_stop(lot, quantity, at_market=at_market):
            self._wait_until[lot.symbol] = self._clock.now() + _RETRY_AFTER


__all__ = ["StopKeeper"]
