"""Skąd się wzięła liczba zakupów w sesji giełdowej: same liczby, bez cen i nazw spółek."""

from __future__ import annotations

from pydantic import Field

from aurex_bots.core.models import DomainModel


class EntryReport(DomainModel):
    """Każdy sygnał trafia do dokładnie jednego z liczników, chyba że filtr rynku jest zamknięty."""

    #: Filtr rynku: strategia kupuje tylko wtedy, gdy rynek jest powyżej swojej średniej.
    rising_market: bool
    #: Ile spółek z koszyka strategia przejrzała.
    basket: int = Field(ge=0)
    #: Ile z nich spełniło warunek wejścia, bez trzymanych i bez tych po niedawnym stop-lossie.
    signals: int = Field(ge=0)
    #: Wejścia wykonane w całości albo w części.
    bought: int = Field(default=0, ge=0)
    #: Nie zmieściły się na liście wejść, bo portfel ma ograniczoną liczbę miejsc.
    no_room: int = Field(default=0, ge=0)
    #: Odrzucone przez ``risk``.
    over_limits: int = Field(default=0, ge=0)
    #: Alpaca nie przyjęła zlecenia.
    refused: int = Field(default=0, ge=0)
    #: Zlecenie wygasło albo bot je anulował, bo cena odbiegła.
    unfilled: int = Field(default=0, ge=0)
    #: Bot nie złożył zlecenia: trzymała go blokada albo minął czas na zakupy.
    not_tried: int = Field(default=0, ge=0)
    #: Czy na koniec decyzji bota trzymała blokada.
    blocked: bool = False


__all__ = ["EntryReport"]
