"""Badanie i raport na małym sztucznym rynku: dwa długie trendy rozdzielone spadkiem."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from aurex_bots.core import Candle, ConfigurationError
from aurex_bots.market_data.candles import resample
from aurex_bots.quant_lab.report import render_report
from aurex_bots.quant_lab.study import (
    Criteria,
    InstrumentStudy,
    Performance,
    Period,
    StudyConfig,
    StudyInput,
    load_study,
    run_study,
)
from aurex_bots.strategies import MomentumParams
from tests import factories as f
from tests.unit.quant_lab.helpers import BTC, COSTS

ROOT = Path(__file__).resolve().parents[3]
START = datetime(2024, 1, 1, tzinfo=UTC)
RESEARCH_DAYS = 100
WARMUP_DAYS = 20


def config(**overrides: object) -> StudyConfig:
    data: dict[str, object] = {
        "strategy": "time_series_momentum",
        "strategy_version": "0.1.0",
        "card": "docs/strategies/time-series-momentum.md",
        "capital": "10000",
        "research": {"start": date(2024, 1, 21), "end": date(2024, 4, 30)},
        "frozen": {"start": date(2024, 4, 30), "end": date(2024, 6, 1)},
        "base": MomentumParams(horizons_days=(2, 4, 6), atr_days=3, stop_atr=Decimal(3)),
        "horizon_scales": ["0.5", "1"],
        "stop_atr": ["2", "3"],
        "cscv_blocks": 4,
        "bootstrap_samples": 1000,
        "bootstrap_seed": 1,
        "criteria": {"min_dsr": 0.95, "max_pbo": 0.25, "min_trades": 200},
    }
    data.update(overrides)
    return StudyConfig.model_validate(data)


def market(days: int) -> list[Candle]:
    """Cena rośnie 40 dni po 1% dziennie, spada 30 dni i znów rośnie."""
    candles = []
    price = Decimal(1000)
    for hour in range(days * 24):
        day = hour // 24
        step = Decimal("0.0004") if day < 40 or day >= 70 else Decimal("-0.0004")
        wobble = Decimal("0.004") if day % 5 == 0 else Decimal(0)
        close = (price * (1 + step - wobble / 24 * 2)).quantize(Decimal("0.1"))
        candles.append(
            Candle(
                instrument_id=BTC,
                interval=3600,
                start=START + timedelta(hours=hour),
                open=price,
                high=max(price, close),
                low=min(price, close),
                close=close,
                volume=Decimal(100),
            )
        )
        price = close
    return candles


def source(hourly: Sequence[Candle]) -> StudyInput:
    return StudyInput(
        bot=f.bot(instruments=["BTC/USD"]),
        instrument=f.instrument(instrument_id=BTC, symbol="BTC/USD"),
        costs=COSTS,
        daily=resample(hourly, 86_400),
        hourly=hourly,
    )


@pytest.fixture(scope="module")
def study() -> InstrumentStudy:
    return run_study(config(), source(market(WARMUP_DAYS + RESEARCH_DAYS)), f.policy())


def test_study_runs_all_declared_variants(study: InstrumentStudy) -> None:
    assert [(v.params.horizons_days, v.params.stop_atr) for v in study.variants] == [
        ((1, 2, 3), 2),
        ((1, 2, 3), 3),
        ((2, 4, 6), 2),
        ((2, 4, 6), 3),
    ]
    assert study.base is study.variants[-1]
    assert study.base.result.trades
    assert len(study.base.result.equity) == RESEARCH_DAYS + 1


def test_equity_reconciles_with_trades(study: InstrumentStudy) -> None:
    for variant in study.variants:
        result = variant.result
        expected = Decimal(10_000) + sum(t.net_pnl for t in result.trades)
        if result.open_trade is not None:
            still_open = result.open_trade
            invested = still_open.entry_price * still_open.quantity
            expected += result.equity[-1].exposure - invested - still_open.costs
        fills = 2 * len(result.trades) + 1
        assert result.equity[-1].equity == pytest.approx(expected, abs=Decimal("0.01") * fills)


def test_benchmark_is_buy_and_hold_after_costs(study: InstrumentStudy) -> None:
    hourly = study.source.hourly
    entry = next(c for c in hourly if c.start == START + timedelta(days=WARMUP_DAYS)).open
    ratio = float(hourly[-1].close / entry)
    # 0,4% opłaty i 5 bps poślizgu ze spreadem po każdej stronie
    assert study.benchmark.total_return == pytest.approx(ratio * (1 - 0.0045) ** 2 - 1, abs=1e-4)


def test_criteria_fail_with_too_few_trades(study: InstrumentStudy) -> None:
    checks = {c.name: c for c in study.checks}
    assert not checks["Liczba transakcji"].passed
    assert not study.passed


def test_report_states_failure_and_lists_everything(study: InstrumentStudy) -> None:
    now = datetime(2026, 12, 21, 23, 0, tzinfo=UTC)
    text = render_report(config(), f.policy(), [study], generated_at=now)
    assert "nie przechodzi bramki B2" in text
    assert "nie gwarantuje zysku" in text
    assert "(bazowy)" in text
    assert "Przetestowane warianty: 4 na instrument" in text
    assert study.data_fingerprint in text
    rows = text.split("## BTC/USD: transakcje")[1].strip().splitlines()[2:]
    assert len(rows) == len(study.base.result.trades) + (study.base.result.open_trade is not None)
    assert text == render_report(config(), f.policy(), [study], generated_at=now)
    with pytest.raises(ValueError, match="co najmniej jednego"):
        render_report(config(), f.policy(), [], generated_at=now)


def test_frozen_period_is_refused() -> None:
    hourly = market(WARMUP_DAYS + RESEARCH_DAYS + 1)
    with pytest.raises(ConfigurationError, match="zamrożony"):
        run_study(config(), source(hourly), f.policy())


def test_study_is_bound_to_strategy_version() -> None:
    with pytest.raises(ConfigurationError, match="w kodzie jest"):
        run_study(config(strategy_version="0.2.0"), source(market(30)), f.policy())


def test_repository_study_matches_strategy_card() -> None:
    loaded = load_study(ROOT / "config/research/time-series-momentum.yaml")
    assert loaded.base == MomentumParams()
    assert len(loaded.variants()) == 9
    assert loaded.research == Period(start=date(2017, 1, 1), end=date(2025, 12, 21))
    assert loaded.frozen == Period(start=date(2025, 12, 21), end=date(2026, 12, 21))
    assert loaded.criteria == Criteria(min_dsr=0.95, max_pbo=0.25, min_trades=200)
    assert (ROOT / loaded.card).exists()


@pytest.mark.parametrize(
    "bad",
    [
        {"frozen": {"start": date(2024, 4, 1), "end": date(2024, 6, 1)}},
        {"research": {"start": date(2024, 4, 1), "end": date(2024, 4, 1)}},
        {"horizon_scales": ["0.3"]},
        {"stop_atr": ["2"]},
    ],
)
def test_config_rejects_inconsistent_study(bad: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        config(**bad)


def test_performance_from_equity() -> None:
    result = Performance.of([100, 120, 90, 150])
    assert result.total_return == pytest.approx(0.5)
    assert result.max_drawdown == pytest.approx(0.25)
