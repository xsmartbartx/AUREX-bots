"""Badanie na akcjach: konfiguracja z karty, warianty, porównanie z indeksem, okres zamrożony."""

from __future__ import annotations

import csv
import io
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from pydantic import ValidationError

from aurex_bots.core import ConfigurationError, FeeSchedule, load_fee_schedule
from aurex_bots.processing.stock_history import HistoryNotes
from aurex_bots.processing.stock_panel import StockPanel
from aurex_bots.quant_lab.stock_report import render_stock_report, write_stock_trades
from aurex_bots.quant_lab.stock_study import (
    StockStudy,
    StockStudyConfig,
    StockVariant,
    conclude,
    fingerprint,
    hold_index,
    load_stock_study,
    run_variant,
    stock_market,
)
from aurex_bots.quant_lab.stocks import StockMarket
from aurex_bots.risk import RiskPolicy, load_policy
from tests.unit.stock_panels import panel, sessions

ROOT = Path(__file__).resolve().parents[3]
SESSIONS = 260
WARMUP = 40
DAYS = sessions(SESSIONS)
AFTER = DAYS[-1] + timedelta(days=1)


def fees() -> FeeSchedule:
    return load_fee_schedule(ROOT / "config/fees/alpaca-stocks.yaml")


def policy() -> RiskPolicy:
    return load_policy(ROOT / "config/risk-policy-stocks.yaml")


def config(**overrides: Any) -> StockStudyConfig:
    common = {"slots": 5, "trend_days": 20, "atr_days": 10, "cooldown_days": 2}
    card = "docs/strategies/stock-study-2026-12.md"
    data: dict[str, Any] = {
        "card": card,
        "capital": 100_000,
        "risk_per_trade_pct": "0.5",
        "history_start": DAYS[0],
        "research": {"start": DAYS[WARMUP], "end": AFTER},
        "frozen": {"start": AFTER, "end": AFTER + timedelta(days=365)},
        "second_half_from": DAYS[150],
        "market_symbol": "SPY",
        "universe": {"size": 8, "min_price": 1, "turnover_days": 10, "min_history_days": 20},
        "execution": {
            "entry_limit_pct": 1,
            "stop_extra_bps": 20,
            "dividend_tax_pct": 15,
            "delisting": {
                "after_sessions": 5,
                "haircut_pct": 1,
                "failure_drop_pct": 50,
                "failure_window": 63,
                "failure_haircut_pct": 95,
            },
        },
        "costs": {
            "half_spread_bps": 3,
            "slippage": {"base_bps": 5, "impact_bps": 50},
            "latency_ms": 0,
            "source": "test",
        },
        "strategies": [
            {
                "name": "stock_breakout",
                "version": "0.1.0",
                "card": card,
                "base": {**common, "stop_atr": 3, "entry_days": 20, "exit_days": 10},
                "grid": {"entry_days": [10, 20], "stop_atr": [2, 3]},
            },
            {
                "name": "stock_pullback",
                "version": "0.1.0",
                "card": card,
                "base": {
                    **common,
                    "stop_atr": 3,
                    "rsi_days": 2,
                    "entry_rsi": 20,
                    "exit_mean_days": 5,
                    "max_holding_days": 10,
                },
                "grid": {"entry_rsi": [10, 20]},
            },
        ],
        "earlier_trials": 64,
        "cscv_blocks": 4,
        "bootstrap_samples": 1000,
        "bootstrap_seed": 1,
        "criteria": {"min_dsr": 0.95, "max_pbo": 0.25, "min_trades": 200},
    }
    return StockStudyConfig.model_validate(data | overrides)


def prices(*, market: Sequence[float] | None = None) -> StockPanel:
    random = np.random.default_rng(5)
    closes = 50 * np.exp(np.cumsum(random.normal(0.001, 0.02, size=(SESSIONS, 10)), axis=0))
    opens = closes * np.exp(random.normal(0, 0.004, size=closes.shape))
    high, low = np.maximum(opens, closes) * 1.005, np.minimum(opens, closes) * 0.995
    return panel(
        {
            f"S{i}": list(zip(opens[:, i], high[:, i], low[:, i], closes[:, i], strict=True))
            for i in range(10)
        },
        market=market,
    )


@pytest.fixture(scope="module")
def market() -> StockMarket:
    return stock_market(config(), prices(), fees())


def all_variants(
    settings: StockStudyConfig, market: StockMarket
) -> dict[str, Sequence[StockVariant]]:
    return {
        plan.name: [run_variant(settings, market, policy(), plan, p) for p in plan.variants()]
        for plan in settings.strategies
    }


@pytest.fixture(scope="module")
def study(market: StockMarket) -> StockStudy:
    return conclude(config(), market, all_variants(config(), market))


class TestCard:
    def test_file_matches_the_card(self) -> None:
        study = load_stock_study(ROOT / "config/research/stocks-2026-12.yaml")

        assert (ROOT / study.card).is_file()
        assert study.trials == 27 + 64
        assert study.research.end == study.frozen.start == date(2025, 12, 22)
        assert study.frozen.end == date(2026, 12, 22)
        assert study.universe.size == 200
        # Rozbieg musi się zmieścić między początkiem danych a pierwszą decyzją.
        trading_days = (study.research.start - study.history_start).days * 252 / 365
        needed = [p.registry[p.name].make(v).warmup for p in study.strategies for v in p.variants()]
        assert max(*needed, study.universe.min_history_days) < trading_days

    def test_policy_keeps_the_agreed_limits(self) -> None:
        limits = policy().limits

        assert limits.max_risk_per_trade_pct == Decimal("0.5")
        assert limits.max_effective_leverage == 1
        assert limits.max_instrument_exposure_pct == 10
        assert policy().group_of("GOOG.ALPACA") == ("GOOG.ALPACA", "GOOGL.ALPACA")

    @pytest.mark.parametrize(
        ("name", "company"),
        [
            ("Apple Inc. Common Stock", True),
            ("Digital Realty Trust, Inc.", True),
            ("Northern Trust Corporation", True),
            ("The Charles Schwab Corporation", True),
            ("3M Company", True),
            ("SPDR S&P 500 ETF Trust", False),
            ("Invesco QQQ Trust, Series 1", False),
            ("ProShares UltraPro QQQ", False),
            ("Direxion Daily Semiconductor Bull 3X Shares", False),
            ("iPath Series B S&P 500 VIX Short-Term Futures ETN", False),
            ("Grayscale Bitcoin Trust", False),
        ],
    )
    def test_funds_are_recognised_by_name(self, name: str, *, company: bool) -> None:
        universe = load_stock_study(ROOT / "config/research/stocks-2026-12.yaml").universe

        assert universe.is_company("ANY", name) is company

    def test_symbol_can_be_excluded_by_hand(self) -> None:
        universe = {**config().universe.model_dump(), "excluded_symbols": ["ABC"]}

        assert not config(universe=universe).universe.is_company("ABC", "ABC Inc.")

    def test_bad_pattern_and_missing_history_are_refused(self) -> None:
        universe = {**config().universe.model_dump(), "excluded_names": ["("]}
        with pytest.raises(ValidationError, match="Niepoprawny wzorzec"):
            config(universe=universe)
        with pytest.raises(ValidationError, match="przed okresem badawczym"):
            config(history_start=DAYS[WARMUP])

    def test_known_gap_needs_a_reason_and_is_listed_once(self) -> None:
        gap = {"symbol": "DOW", "reason": "Powód."}
        with pytest.raises(ValidationError, match="więcej niż raz"):
            config(known_gaps=[gap, gap])
        with pytest.raises(ValidationError, match="reason"):
            config(known_gaps=[{"symbol": "DOW", "reason": ""}])

    def test_study_knows_only_the_gap_from_its_report(self) -> None:
        gaps = load_stock_study(ROOT / "config/research/stocks-2026-12.yaml").known_gaps
        assert [g.symbol for g in gaps] == ["DOW"]


class TestFrozenPeriod:
    def test_one_session_too_many_is_refused(self) -> None:
        end = DAYS[-1]
        settings = config(
            research={"start": DAYS[WARMUP], "end": end},
            frozen={"start": end, "end": end + timedelta(days=365)},
        )

        with pytest.raises(ConfigurationError, match="nietykalny"):
            stock_market(settings, prices(), fees())
        stock_market(settings, prices().until(end), fees())

    def test_variant_checks_it_again(self, market: StockMarket) -> None:
        end = DAYS[-1]
        settings = config(
            research={"start": DAYS[WARMUP], "end": end},
            frozen={"start": end, "end": end + timedelta(days=365)},
        )
        plan = settings.strategies[0]

        with pytest.raises(ConfigurationError, match="nietykalny"):
            run_variant(settings, market, policy(), plan, plan.base_params())


class TestStudy:
    def test_every_variant_trades_the_whole_period(self, study: StockStudy) -> None:
        assert [len(s.variants) for s in study.strategies] == [4, 2]
        assert len(study.days) == SESSIONS - WARMUP + 1
        assert all(len(s.base.result.trades) > 0 for s in study.strategies)

    def test_index_starts_with_the_same_capital_and_sessions(self, study: StockStudy) -> None:
        assert study.benchmark.equity[0] == 100_000
        assert len(study.benchmark.equity) == len(study.days)
        rising = np.linspace(100, 200, SESSIONS)
        assert study.benchmark.performance.total_return == pytest.approx(
            rising[-1] / rising[WARMUP - 1] - 1
        )

    def test_sharpe_uses_252_sessions(self, study: StockStudy) -> None:
        base = study.strategies[0].base
        daily = base.returns.mean() / base.returns.std(ddof=1)

        assert base.performance.sharpe == pytest.approx(daily * 252**0.5)

    def test_strategy_must_beat_the_index(self, market: StockMarket, study: StockStudy) -> None:
        # Indeks rośnie w teście prawie bez wahań, więc nie da się go pobić.
        hurdles = [s.checks[-1] for s in study.strategies]
        assert {c.name for c in hurdles} == {"Sharpe wyższy niż trzymanie SPY"}
        assert not any(c.passed for c in hurdles)

        falling = prices(market=[200.0 - 0.1 * i for i in range(SESSIONS)])
        weak = stock_market(config(), falling, fees())
        results = {name: list(v) for name, v in all_variants(config(), market).items()}
        judged = conclude(config(), weak, results)
        ours = [s.base.performance.sharpe for s in judged.strategies]
        theirs = hold_index(config(), falling).performance.sharpe
        assert [s.checks[-1].passed for s in judged.strategies] == [v > theirs for v in ours]
        assert any(s.checks[-1].passed for s in judged.strategies)

    def test_too_little_history_is_refused(self) -> None:
        settings = config(research={"start": DAYS[10], "end": AFTER})
        market = stock_market(settings, prices(), fees())
        plan = settings.strategies[0]

        with pytest.raises(ConfigurationError, match="rozbiegu"):
            run_variant(settings, market, policy(), plan, plan.base_params())

    def test_index_cannot_be_in_the_basket(self) -> None:
        with pytest.raises(ConfigurationError, match="indeks"):
            stock_market(config(), panel({"SPY": [100] * 60}), fees())

    def test_fingerprint_notices_any_change(self, market: StockMarket) -> None:
        changed = prices()
        changed.volume[100, 3] += 1

        assert fingerprint(market) == fingerprint(stock_market(config(), prices(), fees()))
        assert fingerprint(market) != fingerprint(stock_market(config(), changed, fees()))


class TestReport:
    @staticmethod
    def render(study: StockStudy, market: StockMarket, *, diagnostic: bool = False) -> str:
        return render_stock_report(
            study,
            market,
            policy(),
            HistoryNotes(splits=3, dividends=21, repaired=2, dropped=5),
            unlisted={"S0", "S1", "NIGDY"},
            generated_at=datetime(2026, 12, 23, 12, 0, tzinfo=UTC),
            diagnostic=diagnostic,
        )

    def test_report_states_the_verdict_and_every_variant(
        self, study: StockStudy, market: StockMarket
    ) -> None:
        text = self.render(study, market)

        assert "Żadna strategia nie spełnia wszystkich kryteriów" in text
        assert "nie gwarantuje zysku" in text
        assert "liczy 70 prób: 6 z tego badania i 64 z wcześniejszych" in text
        assert "| Sharpe wyższy niż trzymanie SPY | >" in text
        assert "Trzymanie SPY" in text
        assert text.count("(bazowy)") == 2
        for item in study.strategies:
            section = text.split(f"### `{item.plan.name}`")[1].split("\n## ")[0].split("\n### ")[0]
            assert section.count("\n| ") == 2 + len(item.variants)
        assert "w tym dziś nienotowanych: 2" in text
        assert "Splitów: 3, dywidend i wydzieleń: 21" in text
        assert study.data_fingerprint in text
        assert text == self.render(study, market)

    def test_diagnostic_is_not_a_verdict(self, study: StockStudy, market: StockMarket) -> None:
        text = self.render(study, market, diagnostic=True)

        assert "To diagnostyka, a nie ocena strategii" in text
        assert "nie idzie na konto" not in text

    def test_trades_are_exported_for_every_strategy(self, study: StockStudy) -> None:
        out = io.StringIO()
        count = write_stock_trades(study, out)
        rows = list(csv.DictReader(io.StringIO(out.getvalue())))

        assert count == len(rows) == sum(len(s.base.result.trades) for s in study.strategies)
        total = sum(float(r["netto_usd"]) for r in rows)
        expected = sum(t.trade.net_pnl for s in study.strategies for t in s.base.result.trades)
        assert total == pytest.approx(float(expected), abs=0.01 * count)
