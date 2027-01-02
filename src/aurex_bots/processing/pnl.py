"""Wynik z wykonań metodą średniej ceny zakupu (rynek spot, pozycje długie).

Wynik netto = zysk zrealizowany + zysk niezrealizowany - opłaty. Tyle samo zmienia się
kapitał, więc raport da się sprawdzić z saldem giełdy co do grosza.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal

from aurex_bots.core import Fill, OrderSide
from aurex_bots.core.money import ZERO


@dataclass(frozen=True, slots=True)
class PnlSummary:
    quantity: Decimal = ZERO
    #: Ile zapłacono za monety, które wciąż mamy (bez opłat).
    cost_basis: Decimal = ZERO
    #: Zysk ze sprzedanych monet, przed opłatami.
    realized: Decimal = ZERO
    fees: Decimal = ZERO

    @property
    def average_price(self) -> Decimal | None:
        return self.cost_basis / self.quantity if self.quantity else None

    def unrealized(self, price: Decimal) -> Decimal:
        return self.quantity * price - self.cost_basis

    def net(self, price: Decimal) -> Decimal:
        return self.realized + self.unrealized(price) - self.fees

    def add(self, fill: Fill, *, quote_currency: str) -> PnlSummary:
        if fill.fee_currency != quote_currency:
            msg = f"Opłata {fill.fill_id} w {fill.fee_currency}, a wynik liczymy w {quote_currency}"
            raise ValueError(msg)
        value = fill.quantity * fill.price
        fees = self.fees + fill.fee
        if fill.side is OrderSide.BUY:
            return PnlSummary(
                self.quantity + fill.quantity, self.cost_basis + value, self.realized, fees
            )
        if fill.quantity > self.quantity:
            msg = f"Sprzedaż {fill.fill_id} większa niż pozycja {self.quantity}"
            raise ValueError(msg)
        left = self.quantity - fill.quantity
        # Przy pełnym zamknięciu cały koszt, bez reszty z dzielenia.
        cost = self.cost_basis * fill.quantity / self.quantity if left else self.cost_basis
        return PnlSummary(left, self.cost_basis - cost, self.realized + value - cost, fees)


def summarize_pnl(fills: Iterable[Fill], *, quote_currency: str) -> PnlSummary:
    summary = PnlSummary()
    for fill in fills:
        summary = summary.add(fill, quote_currency=quote_currency)
    return summary


__all__ = ["PnlSummary", "summarize_pnl"]
