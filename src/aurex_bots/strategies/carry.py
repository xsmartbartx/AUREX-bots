"""Zarobek na finansowaniu: spot kupiony, taki sam perpetual sprzedany.

Hipoteza, reguły i warianty: ``docs/strategies/funding-carry.md``. Zmiana reguł lub wartości
domyślnych oznacza nową wersję strategii. Strategia nie patrzy na cenę, więc nie korzysta z
interfejsu strategii świecowych: dostaje stawki finansowania i mówi, czy trzymać obie nogi.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal
from typing import Self

from pydantic import Field, model_validator

from aurex_bots.core.models import DomainModel
from aurex_bots.core.types import Amount, Percent

HOURS_PER_DAY = 24
HOURS_PER_YEAR = 365 * HOURS_PER_DAY


class CarryParams(DomainModel):
    #: Z ilu dni liczymy średnią stawkę.
    window_days: int = Field(default=14, ge=1)
    #: Wejście od takiej średniej stawki, w procentach rocznie.
    enter_annual_pct: Amount = Decimal(10)
    #: Wyjście poniżej takiej średniej stawki, w procentach rocznie.
    exit_annual_pct: Amount = Decimal(0)
    #: Jaka część godzin okna musi mieć stawkę, żeby średnia coś znaczyła.
    min_coverage_pct: Percent = Decimal(95)

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.exit_annual_pct > self.enter_annual_pct:
            msg = "Próg wyjścia nie może być wyższy niż próg wejścia"
            raise ValueError(msg)
        return self

    @property
    def window_hours(self) -> int:
        return self.window_days * HOURS_PER_DAY


class FundingCarry:
    name = "funding_carry"
    version = "0.1.0"

    def __init__(self, params: CarryParams | None = None) -> None:
        self.params = params or CarryParams()

    def annual_rate_pct(self, rates: Sequence[Decimal | None]) -> Decimal | None:
        """Średnia stawka godzinowa w procentach rocznie; ``None`` przy zbyt dziurawych danych.

        ``rates`` to względne stawki ostatnich godzin, po jednej na godzinę, ``None`` to brak
        danych. Liczy się tylko ostatnie ``window_hours`` pozycji.
        """
        window = rates[-self.params.window_hours :]
        known = [r for r in window if r is not None]
        if len(known) * 100 < self.params.min_coverage_pct * self.params.window_hours:
            return None
        return sum(known, start=Decimal(0)) / len(known) * HOURS_PER_YEAR * 100

    def wants_position(self, annual_rate_pct: Decimal | None, *, holding: bool) -> bool:
        """Czy trzymać obie nogi. Bez wiarygodnej średniej zostaje tak, jak jest."""
        if annual_rate_pct is None:
            return holding
        if holding:
            return annual_rate_pct >= self.params.exit_annual_pct
        return annual_rate_pct >= self.params.enter_annual_pct


__all__ = ["HOURS_PER_DAY", "HOURS_PER_YEAR", "CarryParams", "FundingCarry"]
