from __future__ import annotations

import io
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import numpy as np
import pytest
from pydantic import ValidationError

from aurex_bots.core import ConfigurationError
from aurex_bots.core.config import load_yaml
from aurex_bots.quant_lab.carry import CarryInstrument
from aurex_bots.quant_lab.carry_report import render_carry_report, write_carry_fills
from aurex_bots.quant_lab.carry_study import (
    CarryStudy,
    CarryStudyConfig,
    fingerprint,
    load_carry_study,
    run_carry_study,
)
from tests.unit.quant_lab.test_carry import HIGH, START, instrument

ROOT = Path(__file__).parents[3]
CONFIG = ROOT / "config/research/funding-carry.yaml"
DAYS = 120
D = Decimal


def small_config(**changes: object) -> CarryStudyConfig:
    raw = load_yaml(CONFIG, what="badania")
    raw.update(
        capital="1000",
        legs=[
            {
                "spot": "BTC/USD.KRAKEN",
                "perpetual": "BTC/USD-PERP.KRAKEN",
                "venue_symbol": "PF_XBTUSD",
                "lot": "0.001",
            }
        ],
        research={"start": START.date(), "end": (START + timedelta(days=DAYS)).date()},
        second_half_from=(START + timedelta(days=60)).date(),
        last_year_from=(START + timedelta(days=90)).date(),
        base={"window_days": 2, "enter_annual_pct": "10", "exit_annual_pct": "0"},
        grid={"window_days": [1, 2], "enter_annual_pct": ["10", "20"]},
        bootstrap_samples=1000,
        block_days=10,
    )
    raw.update(changes)
    return CarryStudyConfig.model_validate(raw)


def wavy(hour: int) -> Decimal:
    return HIGH * (1 + hour // 24 % 3)


def wavy_instrument(**changes: object) -> CarryInstrument:
    # Rozjazd cen o kilka centów daje zmienność, bez której Sharpe nie ma sensu.
    return instrument(DAYS, rate=wavy, perpetual=lambda h: D(100) + D(h // 24 % 5) / 20, **changes)  # type: ignore[arg-type]


@pytest.fixture(scope="module")
def study() -> CarryStudy:
    return run_carry_study(small_config(), [wavy_instrument(spot_fee="0.008")])


def test_committed_config_matches_the_card() -> None:
    config = load_carry_study(CONFIG)
    card = (ROOT / config.card).read_text(encoding="utf-8")
    assert len(config.variants()) == 9
    assert config.base_params().window_days == 14
    assert config.research.end_ts == config.frozen.start_ts == datetime(2025, 12, 21, tzinfo=UTC)
    assert "46 prób" in card
    assert config.earlier_trials + len(config.variants()) + 1 == 46


def test_high_funding_passes_and_reports(study: CarryStudy) -> None:
    by_name = {c.name: c for c in study.checks}
    assert by_name["Likwidacje i limit obsunięcia (liczba)"].passed
    assert by_name["Dni z otwartą pozycją (liczba)"].value == DAYS
    assert not by_name["Dni z otwartą pozycją (liczba)"].passed
    assert not study.passed
    assert study.monthly_interval[0] > 0
    assert min(study.dsr_daily, study.dsr_blocks) == by_name["Deflated Sharpe Ratio nadwyżki"].value


def test_excess_subtracts_interest_on_engaged_capital(study: CarryStudy) -> None:
    points = study.base.result.points
    interest = points[2].engaged * D("4.97") / 100 / 365
    expected = float(points[2].equity - points[1].equity - interest)
    assert study.base.excess_amounts[1] == pytest.approx(expected)
    assert study.base.excess[1] == pytest.approx(expected / float(points[1].equity))
    # Od północy ostatniego dnia zostaje dokładnie jeden zwrot.
    last_day = (START + timedelta(days=DAYS - 1)).date()
    assert study.base.excess_since(last_day) == pytest.approx(study.base.excess_amounts[-1])


def test_sensitivities_change_costs_only(study: CarryStudy) -> None:
    maker, doubled, free = study.sensitivities
    assert maker.label == "spot maker 0,40%"
    costs = [sum(p.costs for p in v.result.points) for v in (free, maker, study.base)]
    assert costs[0] == 0 < costs[1] < costs[2]
    assert sum(p.costs for p in doubled.result.points) == costs[2]  # w teście bez spreadu


def test_idle_capital_has_no_excess() -> None:
    idle = run_carry_study(
        small_config(),
        [wavy_instrument()],
    ).always
    assert idle.days_in_position == DAYS
    quiet = instrument(DAYS, rate=lambda h: HIGH / 100 * (1 + h % 2))
    result = run_carry_study(small_config(), [quiet])
    assert result.base.days_in_position == 0
    assert not np.any(result.base.excess)
    assert result.dsr_daily == 0
    assert not result.passed


def test_report_shows_every_variant_and_the_policy_limit(study: CarryStudy) -> None:
    items = [wavy_instrument(spot_fee="0.008")]
    text = render_carry_report(
        study, items, exposure_limit_pct=D(25), generated_at=datetime(2026, 12, 22, tzinfo=UTC)
    )
    for variant in (*study.variants, study.always, *study.sensitivities):
        assert variant.label in text
    assert "okres zamrożony zostaje nieotwarty" in text
    assert "42% konta" in text
    assert "| 2024 |" in text
    assert " nan" not in text.lower()
    out = io.StringIO()
    assert write_carry_fills(study, out) == len(out.getvalue().splitlines()) - 1


def test_passing_report_still_names_missing_steps(study: CarryStudy) -> None:
    passed = replace(study, checks=tuple(replace(c, passed=True) for c in study.checks))
    text = render_carry_report(
        passed,
        [wavy_instrument()],
        exposure_limit_pct=D(25),
        generated_at=datetime(2026, 12, 22, tzinfo=UTC),
    )
    assert "zgody właściciela" in text


def test_frozen_data_is_refused() -> None:
    config = small_config(
        research={"start": START.date(), "end": (START + timedelta(days=DAYS - 1)).date()}
    )
    with pytest.raises(ConfigurationError, match="nietykalny"):
        run_carry_study(config, [wavy_instrument()])


def test_wrong_instruments_are_refused() -> None:
    with pytest.raises(ConfigurationError, match="nie odpowiadają"):
        run_carry_study(small_config(), [instrument(DAYS, name="ETH")])


def test_fingerprint_depends_on_every_price() -> None:
    item = wavy_instrument()
    history = item.history
    changed = replace(history, funding=[*history.funding[:-1], D(9)])
    assert fingerprint([item]) == fingerprint([wavy_instrument()])
    assert fingerprint([item]) != fingerprint([replace(item, history=changed)])


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"strategy_version": "9.9.9"}, "nie odpowiada kodowi"),
        ({"base": {"window_days": 3, "enter_annual_pct": 10, "exit_annual_pct": 0}}, "zgłoszonych"),
        ({"cash_rate_pct": {2023: 5}}, "2024"),
        ({"frozen": {"start": START.date(), "end": "2026-12-21"}}, "zamrożony"),
    ],
)
def test_inconsistent_config_is_refused(changes: dict[str, object], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        small_config(**changes)
