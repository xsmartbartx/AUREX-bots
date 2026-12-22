"""Badanie na koszyku: warianty z karty, ocena, punkt odniesienia i raport."""

from __future__ import annotations

import csv
import io
import math
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from pydantic import ValidationError

from aurex_bots.core import (
    Candle,
    ConfigurationError,
    Initiator,
    InstrumentType,
    KillSwitchEvent,
    KillSwitchLevel,
)
from aurex_bots.quant_lab.basket import BasketMarket
from aurex_bots.quant_lab.basket_report import render_basket_report, write_trades
from aurex_bots.quant_lab.basket_study import (
    BasketStudy,
    BasketStudyConfig,
    BasketVariant,
    conclude,
    fingerprint,
    load_basket_study,
    refuse_frozen,
    run_variant,
)
from aurex_bots.risk import RiskPolicy
from aurex_bots.strategies import DonchianParams
from tests import factories as f
from tests.unit.quant_lab.helpers import BTC, HOUR, START, day, hourly_market
from tests.unit.quant_lab.test_basket import ETH, basket_market

ROOT = Path(__file__).resolve().parents[3]
DAYS = 160
NOW = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)


def config(**overrides: Any) -> BasketStudyConfig:
    data: dict[str, Any] = {
        "card": "docs/strategies/basket-study-2026-12.md",
        "capital": 10_000,
        "risk_per_trade_pct": "0.25",
        "research": {"start": day(20).date(), "end": day(DAYS).date()},
        "frozen": {"start": day(DAYS).date(), "end": day(DAYS + 100).date()},
        "second_half_from": day(90).date(),
        "universe": {
            "max_instruments": 2,
            "min_daily_turnover": 1,
            "lookback_days": 10,
            "min_active_days": 5,
        },
        "execution": {
            "entry_limit_pct": "0.5",
            "stop_extra_bps": 50,
            "delisted_after_days": 3,
            "delisted_haircut_pct": 10,
            "trim_above": "1.2",
        },
        "costs": {
            "half_spread_bps": 10,
            "slippage": {"base_bps": 10, "impact_bps": 60},
            "latency_ms": 500,
            "source": "test",
        },
        "strategies": [
            {
                "name": "donchian_trend",
                "version": "0.1.0",
                "card": "docs/strategies/donchian-trend.md",
                "base": {"entry_days": 6, "atr_days": 3, "stop_atr": 2},
                "grid": {"entry_days": [4, 6], "stop_atr": [2, 3]},
            },
            {
                "name": "range_reversion",
                "version": "0.1.0",
                "card": "docs/strategies/range-reversion.md",
                "base": {
                    "mean_days": 5,
                    "regime_days": 8,
                    "max_efficiency": "0.9",
                    "entry_sigma": 1,
                    "atr_days": 3,
                },
                "grid": {"entry_sigma": ["0.5", 1]},
            },
        ],
        "earlier_trials": 9,
        "cscv_blocks": 4,
        "bootstrap_samples": 1000,
        "bootstrap_seed": 1,
        "criteria": {"min_dsr": 0.95, "max_pbo": 0.25, "min_trades": 200},
    }
    return BasketStudyConfig.model_validate(data | overrides)


def wave(phase: float, *, days: int = DAYS) -> list[Candle]:
    """Cena faluje o 15% co 25 dni i powoli rośnie: i trend, i powrót do średniej ma transakcje."""
    overrides = {}
    price = "1000.0"
    for index in range(days * 24):
        angle = 2 * math.pi * (index / 24 / 25 + phase)
        close = f"{1000 * (1 + index / 24 / 1000) * (1 + 0.15 * math.sin(angle)):.1f}"
        low, high = sorted((price, close), key=Decimal)
        overrides[START + index * HOUR] = (price, high, low, close)
        price = close
    return hourly_market(days, overrides)


def policy() -> RiskPolicy:
    return f.policy()


@pytest.fixture(scope="module")
def market() -> BasketMarket:
    return basket_market({BTC: wave(0.0), ETH: wave(0.3)})


def results(market: BasketMarket) -> dict[str, Sequence[BasketVariant]]:
    settings = config()
    return {
        plan.name: [run_variant(settings, market, policy(), plan, p) for p in plan.variants()]
        for plan in settings.strategies
    }


@pytest.fixture(scope="module")
def study(market: BasketMarket) -> BasketStudy:
    return conclude(config(), market, results(market))


def test_study_runs_all_declared_variants(study: BasketStudy) -> None:
    trend, reversion = study.strategies
    assert [v.label for v in trend.variants] == [
        "entry_days=4, stop_atr=2",
        "entry_days=4, stop_atr=3",
        "entry_days=6, stop_atr=2",
        "entry_days=6, stop_atr=3",
    ]
    assert trend.base is trend.variants[2]
    assert reversion.base is reversion.variants[1]
    assert study.config.trials == 9 + 4 + 2
    assert all(v.result.trades for s in study.strategies for v in s.variants)
    assert (study.days[0], study.days[-1]) == (day(20), day(DAYS))


def test_equity_reconciles_with_trades(study: BasketStudy) -> None:
    for item in study.strategies:
        for variant in item.variants:
            result = variant.result
            expected = Decimal(10_000) + sum(t.trade.net_pnl for t in result.trades)
            last = result.equity[-1]
            if not result.trims:
                for still_open in result.open_trades:
                    t = still_open.trade
                    expected -= t.entry_price * t.quantity + t.costs
                assert last.equity == expected + last.exposure
            assert variant.performance.final_equity == float(last.equity)


def test_criteria_describe_the_base_variant(study: BasketStudy) -> None:
    item = study.strategies[0]
    checks = {c.name: c for c in item.checks}
    assert checks["Liczba transakcji"].value == len(item.base.result.trades)
    assert not checks["Liczba transakcji"].passed
    assert not item.passed
    boundary = next(p for p in item.base.result.equity if p.ts == day(90))
    late = float(item.base.result.equity[-1].equity - boundary.equity)
    assert item.second_half_profit == late
    assert item.r_interval is not None
    assert item.r_interval[0] < np.mean(item.base.r_values) < item.r_interval[1]


def test_benchmarks_hold_with_costs(study: BasketStudy, market: BasketMarket) -> None:
    bitcoin, basket = study.benchmarks
    closes = {c.end: c.close for c in market.daily[BTC]}
    growth = closes[day(DAYS)] / closes[day(20)]
    # 98% kapitału w BTC; 0,4% opłaty (od ceny z poślizgiem) i 5 punktów spreadu z poślizgiem.
    paid = Decimal(9_800) * (Decimal("0.004") * Decimal("1.0005") + Decimal("0.0005"))
    expected = Decimal(9_800) * growth + 200 - paid
    assert bitcoin.equity[-1] == pytest.approx(float(expected), abs=1e-6)
    assert basket.equity[0] == bitcoin.equity[0]
    assert basket.equity[-1] != bitcoin.equity[-1]
    assert len(basket.equity) == len(study.days)


def test_benchmark_sells_a_withdrawn_instrument_with_the_haircut(study: BasketStudy) -> None:
    """Po miesiącu bez obrotu nie ma z czego policzyć poślizgu; zostaje potrącenie jak u bota."""
    flat = basket_market({BTC: hourly_market(DAYS), ETH: hourly_market(DAYS)})
    withdrawn = [
        c if c.start < day(59) else c.model_copy(update={"volume": Decimal(0)})
        for c in flat.daily[ETH]
    ]
    market = replace(
        flat,
        daily={**flat.daily, ETH: withdrawn},
        baskets={m: (BTC,) if m >= day(91).date() else b for m, b in flat.baskets.items()},
    )
    results = {item.plan.name: item.variants for item in study.strategies}

    def held_with(haircut: int) -> list[float]:
        execution = {**config().model_dump()["execution"], "delisted_haircut_pct": haircut}
        return list(conclude(config(execution=execution), market, results).benchmarks[1].equity)

    mild, harsh = held_with(10), held_with(20)
    exchange = study.days.index(day(91))
    assert mild[:exchange] == harsh[:exchange]
    # Przy ostatniej wymianie ETH dostało 49% kapitału i od tego czasu cena stoi.
    lost = 0.49 * mild[study.days.index(day(59))] * 0.10
    assert mild[exchange] - harsh[exchange] == pytest.approx(lost, abs=1e-6)


def test_report_states_failure_and_lists_everything(
    study: BasketStudy, market: BasketMarket
) -> None:
    text = render_basket_report(study, market, policy(), generated_at=NOW)
    assert "Żadna strategia nie spełnia wszystkich kryteriów" in text
    assert "nie gwarantuje zysku" in text
    assert "liczy 15 prób: 6 z tego badania i 9 z wcześniejszych" in text
    assert text.count("(bazowy)") == 2
    for item in study.strategies:
        section = text.split(f"### `{item.plan.name}`")[1].split("\n## ")[0].split("\n### ")[0]
        assert section.count("\n| ") == 2 + len(item.variants)
    assert study.data_fingerprint in text
    assert "| 2024 |" in text
    assert text == render_basket_report(study, market, policy(), generated_at=NOW)
    # Kapitał na końcu zawiera też pozycje otwarte, których nie ma w statystykach transakcji.
    row = next(line for line in text.splitlines() if line.startswith("| Pozycje wciąż otwarte"))
    trend, reversion = (item.base.result for item in study.strategies)
    paper = reversion.equity[-1].equity - 10_000 - sum(t.trade.net_pnl for t in reversion.trades)
    assert not trend.open_trades
    assert reversion.open_trades
    assert row.split(" | ")[1:] == ["0", f"{len(reversion.open_trades)} ({paper:.0f} USD) |"]
    # Opłata, spread i poślizg z modelu, a wynik przed kosztami minus koszty daje wynik po.
    assert "Opłata taker 0,40%" in text


def test_report_says_when_the_bot_was_halted(study: BasketStudy, market: BasketMarket) -> None:
    def event(*, until: datetime | None) -> KillSwitchEvent:
        return KillSwitchEvent(
            event_id="ks-1",
            scope="bot",
            previous_level=KillSwitchLevel.NONE,
            level=KillSwitchLevel.PAUSE_BOT,
            trigger="obsunięcie bota",
            initiator=Initiator.RISK_ENGINE,
            occurred_at=day(55),
            bot_id="donchian-trend-basket",
            expires_at=until,
        )

    trend, *others = study.strategies
    timed = event(until=day(56))
    lasting = event(until=None)

    def render(*events: KillSwitchEvent, diagnostic: bool = False) -> str:
        result = replace(trend.base.result, kill_switch_events=events)
        halted = replace(trend, base=replace(trend.base, result=result))
        changed = replace(study, strategies=(halted, *others))
        return render_basket_report(
            changed, market, policy(), generated_at=NOW, diagnostic=diagnostic
        )

    # Zatrzymanie 25% drogi od 20. do 160. dnia; pauza do północy to nie zatrzymanie.
    assert "zatrzymał bota 25.02.2024, więc przez 75% okresu" in render(timed, lasting)
    assert "zatrzymał bota" not in render(timed)
    diagnostic = render(diagnostic=True)
    assert "To diagnostyka, a nie ocena strategii" in diagnostic
    assert "nie idzie do paper" not in diagnostic


def test_trades_are_exported_for_every_strategy(study: BasketStudy) -> None:
    out = io.StringIO()
    count = write_trades(study, out)
    rows = list(csv.DictReader(io.StringIO(out.getvalue())))
    assert count == len(rows) == sum(len(s.base.result.trades) for s in study.strategies)
    assert {r["strategia"] for r in rows} == {"donchian_trend", "range_reversion"}
    assert {r["para"] for r in rows} == {"BTC/USD", "ETH/USD"}
    total = sum(float(r["netto_usd"]) for r in rows)
    expected = sum(t.trade.net_pnl for s in study.strategies for t in s.base.result.trades)
    assert total == pytest.approx(float(expected), abs=0.01 * count)


def test_incomplete_results_are_refused(market: BasketMarket) -> None:
    complete = results(market)
    missing: Mapping[str, Sequence[BasketVariant]] = {
        **complete,
        "donchian_trend": complete["donchian_trend"][1:],
    }
    with pytest.raises(ConfigurationError, match="nie odpowiadają"):
        conclude(config(), market, missing)


def test_frozen_period_is_refused(market: BasketMarket) -> None:
    refuse_frozen(config(), market)
    longer = basket_market({BTC: wave(0.0, days=DAYS + 1), ETH: wave(0.3)})
    with pytest.raises(ConfigurationError, match="nietykalny"):
        refuse_frozen(config(), longer)


def test_fingerprint_depends_on_data(market: BasketMarket) -> None:
    same = basket_market({BTC: wave(0.0), ETH: wave(0.3)})
    other = basket_market({BTC: wave(0.0), ETH: wave(0.31)})
    assert fingerprint(market) == fingerprint(same) != fingerprint(other)


def test_repository_study_matches_the_card() -> None:
    settings = load_basket_study(ROOT / "config/research/basket-2026-12.yaml")
    assert settings.research.start == date(2017, 1, 1)
    assert settings.research.end == settings.frozen.start == date(2025, 12, 21)
    assert settings.trials == 36
    assert settings.risk_per_trade_pct == Decimal("0.25")
    assert (settings.universe.max_instruments, settings.universe.min_active_days) == (20, 80)
    assert settings.universe.min_daily_turnover == 1_000_000
    assert {"USDT", "EUR", "PAXG", "WBTC"} <= settings.universe.excluded
    assert not {"BTC", "ETH", "LUNA"} & settings.universe.excluded
    rules = settings.execution.rules()
    assert rules.host.entry_limit_pct == Decimal("0.5")
    assert (rules.stop_extra_bps, rules.delisted_haircut_pct) == (50, 10)
    assert (settings.criteria.min_dsr, settings.criteria.max_pbo) == (0.95, 0.25)
    assert settings.criteria.min_trades == 200
    trend, squeeze, reversion = settings.strategies
    assert trend.base_params() == DonchianParams()
    for plan in settings.strategies:
        assert len(plan.variants()) == 9
        assert (ROOT / plan.card).is_file()
        # Wartości domyślne w kodzie to wariant bazowy z karty.
        assert plan.base_params() == type(plan.base_params())()
    assert [p.name for p in (squeeze, reversion)] == ["squeeze_breakout", "range_reversion"]


def test_repository_perpetual_study_matches_the_card() -> None:
    settings = load_basket_study(ROOT / "config/research/perpetuals-2026-12.yaml")
    assert settings.market is InstrumentType.PERPETUAL
    assert (settings.research.start, settings.research.end) == (
        date(2022, 7, 1),
        date(2025, 12, 21),
    )
    assert settings.frozen.start == settings.research.end
    assert settings.trials == 64
    assert settings.risk_per_trade_pct == Decimal("0.10")
    assert (
        settings.criteria
        == load_basket_study(ROOT / "config/research/basket-2026-12.yaml").criteria
    )
    assert {"EUR", "USDT", "PAXG", "SPYX", "ETHBTC"} <= settings.universe.excluded
    trend, reversion = settings.strategies
    assert (trend.name, reversion.name) == ("donchian_long_short", "reversion_long_short")
    for plan in settings.strategies:
        assert len(plan.variants()) == 9
        assert (ROOT / plan.card).is_file()
        assert plan.base_params() == type(plan.base_params())()


def test_config_rejects_inconsistent_study() -> None:
    good = config().model_dump()
    plan = good["strategies"][0]
    bad: list[tuple[dict[str, Any], str]] = [
        ({"frozen": {"start": day(100).date(), "end": day(300).date()}}, "zachodzić"),
        ({"second_half_from": day(10).date()}, "Druga połowa"),
        ({"strategies": [plan, plan]}, "powtarzać"),
        ({"strategies": [plan | {"version": "0.2.0"}]}, "a w kodzie 0.1.0"),
        ({"strategies": [plan | {"name": "unknown"}]}, "Nieznana strategia"),
        ({"strategies": [plan | {"grid": {"entry_days": [8, 10]}}]}, "wariant bazowy"),
    ]
    for override, match in bad:
        with pytest.raises(ValidationError, match=match):
            config(**override)
