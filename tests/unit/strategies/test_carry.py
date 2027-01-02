from __future__ import annotations

from decimal import Decimal

import pytest
from pydantic import ValidationError

from aurex_bots.strategies import CarryParams, FundingCarry

HOURS_PER_YEAR = 24 * 365


def rate(annual_pct: str) -> Decimal:
    return Decimal(annual_pct) / 100 / HOURS_PER_YEAR


def carry(**changes: object) -> FundingCarry:
    return FundingCarry(CarryParams.model_validate({"window_days": 2, **changes}))


def test_mean_rate_is_annualised_and_uses_only_the_window() -> None:
    old, recent = [rate("90")] * 100, [rate("5")] * 24 + [rate("15")] * 24
    assert carry().annual_rate_pct([*old, *recent]) == pytest.approx(Decimal(10))


def test_entry_and_exit_have_separate_thresholds() -> None:
    strategy = carry(enter_annual_pct="10", exit_annual_pct="0")
    assert not strategy.wants_position(Decimal("9.99"), holding=False)
    assert strategy.wants_position(Decimal(10), holding=False)
    # Raz otwarta pozycja zostaje, dopóki średnia nie spadnie poniżej zera.
    assert strategy.wants_position(Decimal(0), holding=True)
    assert not strategy.wants_position(Decimal("-0.01"), holding=True)


def test_sparse_data_changes_nothing() -> None:
    strategy = carry(min_coverage_pct="95")
    rates: list[Decimal | None] = [rate("50")] * 45 + [None] * 3
    assert strategy.annual_rate_pct(rates) is None
    assert strategy.annual_rate_pct([*rates[:-1], rate("50")]) == pytest.approx(Decimal(50))
    assert strategy.annual_rate_pct([rate("50")] * 40) is None
    assert strategy.wants_position(None, holding=True)
    assert not strategy.wants_position(None, holding=False)


def test_exit_above_entry_is_refused() -> None:
    with pytest.raises(ValidationError, match="Próg wyjścia"):
        CarryParams(enter_annual_pct=Decimal(5), exit_annual_pct=Decimal(6))
