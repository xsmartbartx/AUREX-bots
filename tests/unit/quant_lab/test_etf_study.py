"""Etap 1 badania branż: karta, ceny ze zwrotów, wynik ponad bony i kryteria."""

from __future__ import annotations

import functools
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from pydantic import ValidationError

from aurex_bots.core import ConfigurationError, FeeSchedule, load_fee_schedule
from aurex_bots.processing.stock_panel import FloatArray
from aurex_bots.quant_lab import metrics
from aurex_bots.quant_lab.etf_report import render_long_report
from aurex_bots.quant_lab.etf_study import (
    EtfStudyConfig,
    IndustryHistory,
    IndustryStage,
    LongStudy,
    above_cash,
    assess_long,
    background_years,
    breaches,
    industry_levels,
    industry_market,
    load_etf_study,
    stage_policy,
    trades_above_cash,
)
from aurex_bots.quant_lab.stock_study import StockPlan, StockVariant, run_variant
from aurex_bots.risk import RiskPolicy, load_policy
from tests.unit.stock_panels import sessions

ROOT = Path(__file__).resolve().parents[3]
CARD = ROOT / "config/research/etf-2027-01.yaml"
EARLY, WARMUP, SESSIONS = 300, 900, 2400
DAYS = sessions(SESSIONS, date(1960, 1, 4))
AFTER = DAYS[-1] + timedelta(days=1)


def fees() -> FeeSchedule:
    return load_fee_schedule(ROOT / "config/fees/alpaca-stocks.yaml")


def policy() -> RiskPolicy:
    return load_policy(ROOT / "config/risk-policy-stocks.yaml")


@functools.cache
def card() -> EtfStudyConfig:
    return load_etf_study(CARD)


def stage(**overrides: Any) -> IndustryStage:
    """Etap 1 z prawdziwego pliku na krótszym okresie."""
    data = card().stage1.model_dump() | {
        "history_start": DAYS[0],
        "background": {"start": DAYS[EARLY], "end": DAYS[WARMUP]},
        "research": {"start": DAYS[WARMUP], "end": AFTER},
        "second_half_from": DAYS[1650],
        "cscv_blocks": 8,
        "bootstrap_samples": 1000,
        "strategies": [
            card().stage1.strategies[0].model_dump()
            | {"grid": {"entry_days": [10, 20], "exit_days": [20, 40]}}
        ],
    }
    return IndustryStage.model_validate(data | overrides)


def history(returns: FloatArray, *, rate: float = 0.0, market: FloatArray | None = None) -> Any:
    count = returns.shape[1]
    return IndustryHistory(
        days=DAYS[: len(returns)],
        names=tuple(f"Br{i}" for i in range(count)),
        returns=returns,
        market=returns.mean(axis=1) if market is None else market,
        risk_free=np.full(len(returns), rate),
    )


def noise(seed: int, *, count: int = 12, drift: float = 0.0) -> FloatArray:
    return np.random.default_rng(seed).normal(drift, 0.01, size=(SESSIONS, count))


def trending(seed: int) -> FloatArray:
    """Branże z długimi trendami w obie strony, niezależnymi od siebie."""
    random = np.random.default_rng(seed)
    signs = random.choice([-1.0, 1.0], size=(SESSIONS // 120, 12))
    drift = np.repeat(signs, 120, axis=0) * 0.0025
    return np.asarray(drift + random.normal(0, 0.006, size=(SESSIONS, 12)))


def variants(settings: IndustryStage, data: IndustryHistory) -> dict[str, Sequence[StockVariant]]:
    [plan] = settings.strategies
    market, limits = industry_market(settings, data, fees()), stage_policy(settings, policy())
    return {plan.name: [run_variant(settings, market, limits, plan, p) for p in plan.variants()]}


def assess(settings: IndustryStage, data: IndustryHistory) -> LongStudy:
    return assess_long(
        settings,
        data,
        industry_market(settings, data, fees()),
        policy(),
        variants(settings, data),
        background=background_years(settings, data, policy(), fees()),
    )


@pytest.fixture(scope="module")
def trend_study() -> LongStudy:
    return assess(stage(), history(trending(3), rate=0.0001))


class TestCard:
    def test_file_matches_the_card(self) -> None:
        first, second = card().stage1, card().stage2

        assert (ROOT / first.card).is_file()
        assert first.trials == second.trials == 100
        assert first.research.start == date(1963, 7, 1)
        assert first.research.end == date(2016, 12, 31)
        assert second.research.end == second.frozen.start == date(2025, 12, 22)
        assert first.second_half_from == date(1990, 1, 1)
        assert not first.halt_on_drawdown
        assert second.halt_on_drawdown
        assert first.execution.stop_waits_session
        assert not second.execution.stop_waits_session
        assert len(second.symbols) == 30
        [plan] = first.strategies
        assert plan == second.strategies[0]
        assert plan.label(plan.base_params()) == "entry_days=20, exit_days=40"
        assert len(plan.variants()) == 9

    def test_warmup_fits_before_both_periods(self) -> None:
        for settings in (card().stage1, card().stage2):
            [plan] = settings.strategies
            needed = max(plan.registry[plan.name].make(v).warmup for v in plan.variants())
            available = (settings.research.start - settings.history_start).days * 252 / 365
            assert max(needed, settings.universe.min_history_days) < available

    def test_live_bot_does_not_know_the_strategy(self) -> None:
        [plan] = card().stage1.strategies

        assert plan.name not in StockPlan.registry
        with pytest.raises(ValidationError, match="Nieznana strategia"):
            StockPlan.model_validate(plan.model_dump())

    def test_bad_stages_are_refused(self, tmp_path: Path) -> None:
        with pytest.raises(ValidationError, match="rozbieg"):
            stage(background={"start": DAYS[0], "end": DAYS[WARMUP]})
        with pytest.raises(ValidationError, match="zachodzić na okres oceny"):
            stage(background={"start": DAYS[EARLY], "end": DAYS[WARMUP + 1]})
        funds = card().stage2.model_dump()
        for change, message in (
            ({"symbols": [*funds["symbols"], "XLB"]}, "powtarzać"),
            ({"counted_together": {"banks": ["KBE", "IAT"]}}, "z koszyka"),
        ):
            with pytest.raises(ValidationError, match=message):
                type(card().stage2).model_validate(funds | change)
        path = tmp_path / "jeden.yaml"
        path.write_text("stage1: {}\n")
        with pytest.raises(ConfigurationError, match="stage2"):
            load_etf_study(path)


class TestPolicy:
    def test_only_the_halt_and_the_order_cap_change(self) -> None:
        ours, relaxed = policy(), stage_policy(stage(), policy())

        changed = {
            name
            for name, value in ours.limits.model_dump().items()
            if relaxed.limits.model_dump()[name] != value
        }
        assert changed == {
            "bot_max_drawdown_pct",
            "account_max_drawdown_pct",
            "max_order_notional",
        }
        assert ours == policy()

    def test_second_stage_keeps_the_policy(self) -> None:
        assert stage_policy(card().stage2, policy()) == policy()


class TestPrices:
    def test_level_grows_with_returns_less_the_fund_fee(self) -> None:
        returns = np.array([[0.1], [np.nan], [-0.5]])

        levels = industry_levels(stage(fund_fee_pct=0), history(returns))[:, 0]
        assert levels.tolist() == pytest.approx([1.1, 1.1, 0.55])

        year = industry_levels(stage(), history(np.zeros((252, 1))))[:, 0]
        assert year[-1] == pytest.approx(1 - 0.0035)

    def test_whole_bar_is_the_close_and_splits_keep_the_price_low(self) -> None:
        returns = np.full((300, 1), 0.01)
        returns[5] = np.nan
        data = history(returns, market=np.zeros(300))

        panel = industry_market(stage(), data, fees()).panel

        known = ~np.isnan(panel.close[:, 0])
        assert known.sum() == 299
        assert not known[5]
        for other in (panel.open, panel.high, panel.low):
            np.testing.assert_array_equal(other, panel.close)
        assert panel.close[known].max() < 100
        assert set(panel.split[:, 0]) == {1, 2}
        # Ceny skorygowane o splity oddają dokładnie zwroty po opłacie.
        adjusted = panel.adjusted().close[known, 0]
        assert adjusted[-1] / adjusted[0] == pytest.approx(
            np.divide(*industry_levels(stage(), data)[[-1, 0], 0])
        )
        assert panel.symbols == ("BR0",)

    def test_data_after_the_period_are_refused(self) -> None:
        end = DAYS[-1]
        settings = stage(research={"start": DAYS[WARMUP], "end": end})

        with pytest.raises(ConfigurationError, match="nietykalny"):
            industry_market(settings, history(noise(1)), fees())
        industry_market(settings, history(noise(1)).until(end), fees())


class TestExecution:
    def test_trades_at_the_close_after_the_decision(self) -> None:
        # Zysk z dnia sygnału i z dnia wykonania nie może trafić do bota.
        returns = np.tile([[0.001], [-0.001]], (SESSIONS // 2, 1))
        returns[WARMUP + 50] = 0.20
        returns[WARMUP + 51] = 0.20
        settings = stage(fund_fee_pct=0)
        data = history(returns)
        [plan] = settings.strategies
        result = run_variant(
            settings,
            industry_market(settings, data, fees()),
            stage_policy(settings, policy()),
            plan,
            plan.base_params(),
        ).result

        first = next(
            t.trade
            for t in (*result.trades, *result.open_trades)
            if t.trade.opened_at.date() > DAYS[WARMUP + 49]
        )
        assert first.opened_at.date() == DAYS[WARMUP + 51]
        levels = industry_levels(settings, data)[:, 0]
        price = float(first.entry_price)
        assert price == pytest.approx(
            50 * levels[WARMUP + 51] / 2 ** round(np.log2(50 * levels[WARMUP + 51] / price))
        )

    def test_stop_waits_for_the_next_close(self) -> None:
        # Spokojny wzrost, krach o 30% jednego dnia i odbicie o 10% następnego.
        returns = np.tile([[0.004], [-0.001]], (SESSIONS // 2, 1))
        returns[WARMUP + 100 :] = 0
        returns[WARMUP + 100] = -0.30
        returns[WARMUP + 101] = 0.10
        settings = stage(fund_fee_pct=0)
        [plan] = settings.strategies
        data = history(returns)
        [item, *_] = run_variant(
            settings,
            industry_market(settings, data, fees()),
            stage_policy(settings, policy()),
            plan,
            plan.base_params(),
        ).result.trades

        assert item.trade.exit_kind == "stop"
        assert item.trade.closed_at is not None
        assert item.trade.closed_at.date() == DAYS[WARMUP + 101]
        levels = industry_levels(settings, data)[:, 0]
        opened = DAYS.index(item.trade.opened_at.date())
        moved = float(item.trade.exit_price or 0) / float(item.trade.entry_price)
        # Cena z dnia po krachu, pomniejszona o koszt stop-lossa.
        assert moved == pytest.approx(levels[WARMUP + 101] / levels[opened], rel=0.003)


class TestAboveCash:
    def test_cash_earns_nothing_above_the_rate(self) -> None:
        # Branże stoją w miejscu, więc nie ma ani jednej transakcji.
        settings, data = stage(), history(np.zeros((SESSIONS, 2)), rate=0.0002)
        [plan] = settings.strategies
        [idle, *_] = variants(settings, data)[plan.name]

        ours = above_cash(idle, data.risk_free[data.rows(settings.research)], settings.capital)

        assert idle.result.trades == ()
        assert not ours.returns.any()
        assert ours.performance.sharpe == 0

    def test_only_the_invested_part_pays_the_rate(self) -> None:
        settings, data = stage(), history(trending(5), rate=0.0002)
        [plan] = settings.strategies
        raw = variants(settings, data)[plan.name][0]
        cash = data.risk_free[data.rows(settings.research)]

        ours = above_cash(raw, cash, settings.capital)

        share = [float(p.exposure / p.equity) for p in raw.result.equity[:-1]]
        assert (raw.returns - ours.returns).tolist() == pytest.approx(
            [0.0002 * s for s in share], abs=1e-12
        )
        with pytest.raises(ConfigurationError, match="te same sesje"):
            above_cash(raw, cash[1:], settings.capital)

    def test_trade_pays_the_rate_for_the_time_it_was_held(self) -> None:
        settings = stage(fund_fee_pct=0)
        free, paid = (history(trending(5), rate=r) for r in (0.0, 0.0002))
        [plan] = settings.strategies
        result = variants(settings, free)[plan.name][0].result
        before = trades_above_cash(settings, free, result)
        after = trades_above_cash(settings, paid, result)
        levels = industry_levels(settings, free)

        assert [r for _, r in before] == pytest.approx(
            [float(t.trade.r_multiple) for t in result.trades]
        )
        item = result.trades[7]
        assert item.trade.closed_at is not None
        first, last = (DAYS.index(at.date()) for at in (item.trade.opened_at, item.trade.closed_at))
        column = int(item.symbol.removeprefix("BR"))
        value = float(item.trade.entry_price * item.trade.quantity)
        held = levels[first:last, column] / levels[first, column] * value
        expected = 0.0002 * held.sum() / float(item.trade.planned_risk)
        assert last > first
        assert before[7][1] - after[7][1] == pytest.approx(expected)


class TestAssessment:
    def test_real_trend_passes(self, trend_study: LongStudy) -> None:
        item = trend_study.study

        assert item.passed, [(c.name, c.value, c.threshold) for c in item.checks]
        assert [c.name for c in item.checks] == [
            "Deflated Sharpe Ratio",
            "PBO (przeuczenie)",
            "Sharpe wyższy niż rynek, cały okres",
            f"Sharpe wyższy niż rynek, {DAYS[WARMUP].year}-{DAYS[1650].year - 1}",
            f"Sharpe wyższy niż rynek, {DAYS[1650].year}-{DAYS[-1].year}",
            "Średni wynik w R ponad bony, dolna granica 95%",
        ]
        assert len(trend_study.days) == SESSIONS - WARMUP + 1
        assert trend_study.background is not None
        assert trend_study.background.ours > 0

    @pytest.mark.parametrize("seed", [11, 12, 13])
    def test_random_prices_give_no_edge(self, seed: int) -> None:
        study = assess(stage(), history(noise(seed)))

        assert not study.study.passed
        assert study.study.dsr < 0.95
        # Koszty na losowych cenach to pewna strata, więc średnia nie może być wyraźnie dodatnia.
        assert study.study.r_interval is not None
        assert study.study.r_interval[0] <= 0

    def test_hurdle_has_the_floor_from_the_card(self, trend_study: LongStudy) -> None:
        returns = [v.returns for v in trend_study.study.variants]
        base = trend_study.study.base.returns
        floor = 1 / (len(base) - 1)

        assert trend_study.study.dsr == metrics.deflated_sharpe(
            base, returns, earlier_trials=91, min_variance=floor
        )

    def test_every_variant_is_needed(self) -> None:
        settings, data = stage(), history(noise(1))
        results = {n: v[:-1] for n, v in variants(settings, data).items()}

        with pytest.raises(ConfigurationError, match="nie odpowiadają"):
            assess_long(settings, data, industry_market(settings, data, fees()), policy(), results)

    def test_background_sees_nothing_from_the_period(self) -> None:
        clean = history(trending(3))
        poisoned = history(np.where(np.arange(SESSIONS)[:, None] >= WARMUP, 0.5, trending(3)))

        ours, theirs = (background_years(stage(), d, policy(), fees()) for d in (clean, poisoned))

        assert ours == theirs


class TestBreaches:
    def test_depth_and_recovery(self) -> None:
        days = [datetime(2000, 1, d, tzinfo=UTC) for d in range(1, 9)]

        found = breaches(days, [100, 79, 70, 100, 90, 101, 80, 90], 0.2)

        assert [(b.started.day, b.recovered and b.recovered.day) for b in found] == [
            (2, 4),
            (7, None),
        ]
        assert [b.deepest for b in found] == pytest.approx([0.30, 1 - 80 / 101])
        assert breaches(days, [100] * 8, 0.2) == []


class TestReport:
    @staticmethod
    def render(study: LongStudy) -> str:
        return render_long_report(
            study, policy(), gaps=3, generated_at=datetime(2027, 1, 2, 12, 0, tzinfo=UTC)
        )

    def test_states_the_verdict_and_every_variant(self, trend_study: LongStudy) -> None:
        text = self.render(trend_study)

        assert "**Etap 1 spełnia wszystkie kryteria.**" in text
        assert "nie gwarantuje zysku" in text
        assert "liczy 95 prób" in text
        assert text.count("(bazowy)") == 1
        assert text.split("## Wszystkie warianty")[1].count("entry_days=") == 4
        assert trend_study.data_fingerprint in text
        assert text == self.render(trend_study)

    def test_failed_stage_ends_the_study(self) -> None:
        text = self.render(assess(stage(), history(noise(11))))

        assert "więc badanie się kończy" in text
        assert "okres zamrożony zostaje nieotwarty" in text


def test_capital_may_outgrow_the_order_cap() -> None:
    """Przez pół wieku konto rośnie; limit kwoty zlecenia nie może po cichu zmniejszać pozycji."""
    settings = stage(capital=Decimal(5_000_000))
    data = history(trending(3))
    [plan] = settings.strategies
    market = industry_market(settings, data, fees())

    relaxed, usual = (
        run_variant(settings, market, limits, plan, plan.base_params()).result
        for limits in (stage_policy(settings, policy()), policy())
    )

    assert len(relaxed.trades) > 20
    largest, capped = (
        max(t.trade.entry_price * t.trade.quantity for t in r.trades) for r in (relaxed, usual)
    )
    assert largest > 200_000
    assert capped <= policy().limits.max_order_notional * Decimal("1.01")
