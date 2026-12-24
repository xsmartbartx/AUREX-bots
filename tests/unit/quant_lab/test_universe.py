"""Skład koszyka: tylko dane sprzed początku miesiąca i jawne wykluczenia."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from pydantic import ValidationError

from aurex_bots.core import Candle
from aurex_bots.quant_lab.universe import (
    UniverseRules,
    month_starts,
    monthly_baskets,
    select_basket,
)

MARCH = date(2024, 3, 1)


def rules(**overrides: Any) -> UniverseRules:
    data: dict[str, Any] = {
        "max_instruments": 2,
        "min_daily_turnover": 1000,
        "lookback_days": 10,
        "min_active_days": 8,
    }
    return UniverseRules.model_validate(data | overrides)


def days(name: str, turnover: int, *, until: date = MARCH, count: int = 10) -> list[Candle]:
    """``count`` świec dziennych po ``turnover`` USD, ostatnia kończy się w ``until``."""
    end = datetime(until.year, until.month, until.day, tzinfo=UTC)
    return [
        Candle(
            instrument_id=f"{name}/USD.KRAKEN",
            interval=86_400,
            start=end - timedelta(days=count - n),
            open=Decimal(1),
            high=Decimal(1),
            low=Decimal(1),
            close=Decimal(1),
            volume=Decimal(turnover),
        )
        for n in range(count)
    ]


def market(**pairs: list[Candle]) -> dict[str, list[Candle]]:
    return {f"{name}/USD.KRAKEN": candles for name, candles in pairs.items()}


def basket(selected: tuple[str, ...]) -> list[str]:
    return [i.partition("/")[0] for i in selected]


def test_orders_by_turnover_and_keeps_only_the_largest() -> None:
    data = market(AAA=days("AAA", 2000), BBB=days("BBB", 5000), CCC=days("CCC", 3000))
    assert basket(select_basket(rules(), data, MARCH)) == ["BBB", "CCC"]


def test_threshold_is_inclusive_and_averaged_over_the_whole_window() -> None:
    data = market(
        AAA=days("AAA", 1000),
        BBB=days("BBB", 999),
        # 8 dni po 1200 to średnio 960 na dzień z 10-dniowego okna.
        CCC=days("CCC", 1200, count=8),
        DDD=days("DDD", 1250, count=8),
        EEE=days("EEE", 9000, count=7),
    )
    selected = select_basket(rules(max_instruments=9), data, MARCH)
    # AAA i DDD mają równy obrót, więc decyduje alfabet; EEE handlowano za krótko.
    assert basket(selected) == ["AAA", "DDD"]


def test_future_and_too_old_candles_do_not_count() -> None:
    data = market(
        OLD=days("OLD", 9000, until=date(2024, 2, 20)),
        NEW=days("NEW", 9000, until=date(2024, 3, 11)),
        NOW=days("NOW", 1000),
    )
    assert basket(select_basket(rules(), data, MARCH)) == ["NOW"]


def test_withdrawn_pair_belongs_to_the_past_baskets() -> None:
    data = market(OLD=days("OLD", 9000), NOW=days("NOW", 1000, until=date(2024, 4, 1), count=41))
    baskets = monthly_baskets(rules(), data, MARCH, date(2024, 4, 15))
    assert [basket(b) for b in baskets.values()] == [["OLD", "NOW"], ["NOW"]]
    assert list(baskets) == [MARCH, date(2024, 4, 1)]


def test_exclusions_are_grouped_in_the_file() -> None:
    configured = rules(excluded=[["EUR", "GBP"], ["USDT"]])
    assert configured.excluded == {"EUR", "GBP", "USDT"}
    data = market(USDT=days("USDT", 9000), AAA=days("AAA", 1000))
    assert basket(select_basket(configured, data, MARCH)) == ["AAA"]
    with pytest.raises(ValidationError, match="Powtórzone"):
        rules(excluded=[["EUR"], ["EUR"]])


def test_active_days_must_fit_in_the_window() -> None:
    with pytest.raises(ValidationError, match="lookback_days"):
        rules(min_active_days=11)


def test_month_starts_cover_the_period() -> None:
    assert month_starts(date(2023, 12, 15), date(2024, 2, 1)) == (
        date(2023, 12, 1),
        date(2024, 1, 1),
    )
    assert month_starts(date(2024, 1, 1), date(2024, 2, 2))[-1] == date(2024, 2, 1)
