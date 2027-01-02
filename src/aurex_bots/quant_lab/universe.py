"""Skład koszyka znany w danej chwili: najpłynniejsze pary według obrotu z przeszłości.

Skład na dany miesiąc wynika wyłącznie ze świec zamkniętych przed jego pierwszym dniem, a
kandydatami są także pary później wycofane z obrotu. Bez obu warunków backtest wybierałby
monety, o których dopiero dziś wiadomo, że przetrwały i urosły.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Self

from pydantic import Field, field_validator, model_validator

from aurex_bots.core import Candle
from aurex_bots.core.models import DomainModel
from aurex_bots.core.types import PositiveAmount

#: Pierwszy dzień miesiąca → pary od najwyższego obrotu.
Baskets = Mapping[date, tuple[str, ...]]


class UniverseRules(DomainModel):
    max_instruments: int = Field(ge=1)
    #: Średni dzienny obrót w walucie kwotowanej, liczony z ``lookback_days``.
    min_daily_turnover: PositiveAmount
    lookback_days: int = Field(ge=1)
    min_active_days: int = Field(ge=1)
    #: Aktywa bazowe, których strategia nie handluje (waluty, stablecoiny, złoto, opakowane).
    excluded: frozenset[str] = frozenset()

    @field_validator("excluded", mode="before")
    @classmethod
    def _flatten(cls, value: object) -> object:
        """W pliku wykluczenia są pogrupowane w listy, żeby dało się opisać każdą grupę."""
        if isinstance(value, list) and all(isinstance(group, list) for group in value):
            names = [name for group in value for name in group]
            if len(names) != len(set(names)):
                msg = "Powtórzone aktywo na liście wykluczeń"
                raise ValueError(msg)
            return frozenset(names)
        return value

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.min_active_days > self.lookback_days:
            msg = "min_active_days nie może przekraczać lookback_days"
            raise ValueError(msg)
        return self


def _first_of_next_month(day: date) -> date:
    return (day.replace(day=1) + timedelta(days=32)).replace(day=1)


def month_starts(start: date, end: date) -> tuple[date, ...]:
    """Pierwsze dni miesięcy, które obejmują okres od ``start`` (włącznie) do ``end``."""
    months = []
    month = start.replace(day=1)
    while month < end:
        months.append(month)
        month = _first_of_next_month(month)
    return tuple(months)


def select_basket(
    rules: UniverseRules, daily: Mapping[str, Sequence[Candle]], month: date
) -> tuple[str, ...]:
    """Skład koszyka na miesiąc. ``daily`` według instrumentu, np. ``BTC/USD.KRAKEN``."""
    until = datetime(month.year, month.month, month.day, tzinfo=UTC)
    since = until - timedelta(days=rules.lookback_days)
    ranked = []
    for instrument_id, candles in daily.items():
        if instrument_id.partition("/")[0] in rules.excluded:
            continue
        window = [c for c in candles if since <= c.start and c.end <= until]
        active = sum(c.volume > 0 for c in window)
        turnover = sum((c.close * c.volume for c in window), start=Decimal(0))
        average = turnover / rules.lookback_days
        if active >= rules.min_active_days and average >= rules.min_daily_turnover:
            ranked.append((-average, instrument_id))
    return tuple(instrument_id for _, instrument_id in sorted(ranked)[: rules.max_instruments])


def monthly_baskets(
    rules: UniverseRules, daily: Mapping[str, Sequence[Candle]], start: date, end: date
) -> dict[date, tuple[str, ...]]:
    return {month: select_basket(rules, daily, month) for month in month_starts(start, end)}


__all__ = ["Baskets", "UniverseRules", "month_starts", "monthly_baskets", "select_basket"]
