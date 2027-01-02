"""Wyłącznik: anuluje wszystkie zlecenia i zamyka wszystkie pozycje na koncie w Alpace.

Rozmawia wprost z Alpaką, a nie z botem, więc działa także wtedy, gdy bot nie działa albo ma
błędny obraz konta. Zamyka każdą pozycję na koncie, również otwartą ręcznie. Przyjęcie zleceń
nie wystarcza: wynik „zamknięte” oznacza, że Alpaca pokazała puste konto.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from aurex_bots.core.money import ZERO
from aurex_bots.integration.alpaca import (
    AlpacaApiError,
    AlpacaError,
    AlpacaOrder,
    AlpacaPosition,
    AlpacaTradingClient,
)

_REFUSED_KEYS = frozenset({401, 403})


class LiquidationStatus(StrEnum):
    #: Konto bez pozycji i bez zleceń.
    FLAT = "flat"
    #: Giełda jest zamknięta; każda pozycja ma zlecenie zamykające, które czeka na otwarcie.
    QUEUED = "queued"
    #: Coś zostało albo nie wiadomo, czy zostało.
    INCOMPLETE = "incomplete"


@dataclass(frozen=True, slots=True)
class OpenPosition:
    symbol: str
    quantity: Decimal
    #: Powód, dla którego Alpaca odmówiła zamknięcia; pusty, gdy zlecenie przyjęła.
    reason: str = ""


@dataclass(frozen=True, slots=True)
class Liquidation:
    status: LiquidationStatus
    #: Pozycje, które wyłącznik zobaczył i których już nie ma.
    closed: tuple[str, ...] = ()
    remaining: tuple[OpenPosition, ...] = ()
    #: Najbliższe otwarcie giełdy, gdy zlecenia na nie czekają.
    next_open: datetime | None = None
    #: Ostatni błąd rozmowy z Alpaką; ustawiany tylko przy ``INCOMPLETE``.
    error: str = ""


def liquidate(
    client: AlpacaTradingClient,
    *,
    timeout_s: float = 90.0,
    poll_s: float = 2.0,
    resend_s: float = 15.0,
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
) -> Liquidation:
    """Ponawia zamykanie, aż konto będzie puste, zlecenia staną w kolejce albo minie czas."""
    deadline = monotonic() + timeout_s
    sent_at: float | None = None
    seen: dict[str, Decimal] = {}
    refusals: dict[str, str] = {}
    positions: Sequence[AlpacaPosition] = ()
    error = ""
    while True:
        try:
            if sent_at is None or monotonic() - sent_at >= resend_s:
                # Ponowienie jest bezpieczne: Alpaca najpierw anuluje poprzednie zamknięcia.
                results = client.close_all()
                sent_at = monotonic()
                refusals = {r.symbol: r.reason for r in results if not r.accepted}
                seen.update((r.symbol, ZERO) for r in results)
            positions = client.positions()
            seen.update((p.symbol, p.qty) for p in positions)
            orders = client.open_orders()
            error = ""
            if not positions and not orders:
                return Liquidation(LiquidationStatus.FLAT, closed=tuple(sorted(seen)))
            if is_closing(positions, orders):
                clock = client.clock()
                if not clock.is_open:
                    return _result(
                        LiquidationStatus.QUEUED, seen, positions, {}, next_open=clock.next_open
                    )
        except AlpacaError as exc:
            error = str(exc)
            if isinstance(exc, AlpacaApiError) and exc.status in _REFUSED_KEYS:
                break  # złych kluczy nie naprawi ponawianie
        if monotonic() >= deadline:
            break
        sleep(poll_s)
    return _result(LiquidationStatus.INCOMPLETE, seen, positions, refusals, error=error)


def is_closing(positions: Sequence[AlpacaPosition], orders: Sequence[AlpacaOrder]) -> bool:
    """Czy jedyne zlecenia na koncie to zamknięcia obejmujące każdą pozycję w całości."""
    closing: dict[str, Decimal] = {}
    for order in orders:
        if order.type != "market":
            return False
        signed = order.remaining if order.side == "sell" else -order.remaining
        closing[order.symbol] = closing.get(order.symbol, ZERO) + signed
    return closing == {p.symbol: p.qty for p in positions}


def _result(
    status: LiquidationStatus,
    seen: dict[str, Decimal],
    positions: Sequence[AlpacaPosition],
    refusals: dict[str, str],
    *,
    next_open: datetime | None = None,
    error: str = "",
) -> Liquidation:
    held = {p.symbol for p in positions}
    return Liquidation(
        status,
        # Po błędzie odczytu lista pozycji może być stara, więc niczego nie uznajemy za zamknięte.
        closed=() if error else tuple(sorted(set(seen) - held)),
        remaining=tuple(
            OpenPosition(p.symbol, p.qty, refusals.get(p.symbol, "")) for p in positions
        ),
        next_open=next_open,
        error=error,
    )


__all__ = ["Liquidation", "LiquidationStatus", "OpenPosition", "is_closing", "liquidate"]
