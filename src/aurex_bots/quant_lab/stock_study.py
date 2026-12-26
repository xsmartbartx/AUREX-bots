"""Badanie strategii na akcjach z USA według karty zapisanej przed wynikiem.

Ocenę opisuje moduł :mod:`evaluation`. Dochodzi do niej porównanie z trzymaniem indeksu, bo na
rosnącym rynku zarabia prawie wszystko, co kupuje akcje. Okres zamrożony jest dla tego modułu
niedostępny.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime
from pathlib import Path
from typing import ClassVar, Self

import numpy as np
from pydantic import Field, field_validator, model_validator

from aurex_bots.core import BotConfig, ConfigurationError, FeeSchedule, Lifecycle
from aurex_bots.core.config import load_yaml
from aurex_bots.core.models import BotRiskConfig, DomainModel
from aurex_bots.processing.stock_panel import StockPanel
from aurex_bots.quant_lab.basket_study import DefaultCosts
from aurex_bots.quant_lab.evaluation import (
    Benchmark,
    PlanStudy,
    Registered,
    StrategyPlan,
    StudySettings,
    StudyVariant,
    assess_all,
)
from aurex_bots.quant_lab.metrics import SESSIONS_PER_YEAR, returns_from_equity
from aurex_bots.quant_lab.stocks import (
    VENUE,
    StockExecution,
    StockMarket,
    StockResult,
    domain_symbol,
    run_stock_backtest,
)
from aurex_bots.quant_lab.study import Performance
from aurex_bots.risk import RiskPolicy
from aurex_bots.strategies.stocks import (
    Breakout,
    BreakoutParams,
    MomentumRotation,
    MomentumRotationParams,
    Pullback,
    PullbackParams,
    StockUniverseRules,
    liquid_universe,
)


class StockPlan(StrategyPlan):
    registry: ClassVar[Mapping[str, Registered]] = {
        MomentumRotation.name: Registered(
            MomentumRotationParams, MomentumRotation, MomentumRotation.version
        ),
        Pullback.name: Registered(PullbackParams, Pullback, Pullback.version),
        Breakout.name: Registered(BreakoutParams, Breakout, Breakout.version),
    }


class StockUniverseConfig(StockUniverseRules):
    """Reguły koszyka oraz to, co nie jest spółką: fundusze i noty giełdowe."""

    #: Wyrażenia regularne, bez rozróżniania wielkości liter.
    excluded_names: tuple[str, ...] = ()
    excluded_symbols: tuple[str, ...] = ()

    @field_validator("excluded_names")
    @classmethod
    def _compiles(cls, patterns: tuple[str, ...]) -> tuple[str, ...]:
        for pattern in patterns:
            try:
                re.compile(pattern)
            except re.error as exc:
                msg = f"Niepoprawny wzorzec nazwy {pattern!r}: {exc}"
                raise ValueError(msg) from exc
        return patterns

    def is_company(self, symbol: str, name: str) -> bool:
        return symbol not in self.excluded_symbols and not any(
            re.search(p, name, re.IGNORECASE) for p in self.excluded_names
        )


class KnownGap(DomainModel):
    """Spółka z cenami surowymi, ale bez skorygowanych, o której wiadomo, skąd ten brak."""

    symbol: str = Field(min_length=1)
    reason: str = Field(min_length=1)


class StockStudyConfig(StudySettings):
    #: Od tego dnia są dane; do ``research.start`` służą tylko do rozbiegu wskaźników.
    history_start: date
    #: Indeks do filtru rynku i do porównania; bot go nie kupuje.
    market_symbol: str = Field(min_length=1)
    universe: StockUniverseConfig
    execution: StockExecution
    costs: DefaultCosts
    strategies: tuple[StockPlan, ...] = Field(min_length=1)
    #: Luki, z którymi badanie wolno policzyć; każda inna je zatrzymuje.
    known_gaps: tuple[KnownGap, ...] = ()

    @model_validator(mode="after")
    def _check_history(self) -> Self:
        if self.history_start >= self.research.start:
            msg = "Dane muszą zaczynać się przed okresem badawczym"
            raise ValueError(msg)
        if len({g.symbol for g in self.known_gaps}) != len(self.known_gaps):
            msg = "Spółka jest na liście znanych luk więcej niż raz"
            raise ValueError(msg)
        return self

    def describe_gaps(self, symbols: Collection[str]) -> list[str]:
        """Zdania o znanych lukach, które naprawdę są w danych."""
        return [
            f"Znana luka w historii, {g.symbol}: {g.reason}"
            for g in self.known_gaps
            if g.symbol in symbols
        ]


def load_stock_study(path: Path) -> StockStudyConfig:
    return StockStudyConfig.model_validate(load_yaml(path, what="badania na akcjach"))


type StockVariant = StudyVariant[StockResult]
type StockStrategyStudy = PlanStudy[StockResult]


@dataclass(frozen=True, slots=True)
class StockStudy:
    config: StockStudyConfig
    strategies: tuple[StockStrategyStudy, ...]
    benchmark: Benchmark
    #: PBO, gdyby wybierać najlepszy wariant spośród wszystkich strategii naraz.
    overall_pbo: float
    days: tuple[datetime, ...]
    data_fingerprint: str


def refuse_frozen(config: StockStudyConfig, panel: StockPanel) -> None:
    if panel.days[-1] >= config.research.end:
        msg = (
            f"Dane sięgają {panel.days[-1]}, a okres badawczy kończy się przed "
            f"{config.research.end}. Okres zamrożony jest nietykalny."
        )
        raise ConfigurationError(msg)


def stock_market(config: StockStudyConfig, panel: StockPanel, fees: FeeSchedule) -> StockMarket:
    """Dane wspólne dla wszystkich wariantów; odmawia, gdy sięgają okresu zamrożonego."""
    refuse_frozen(config, panel)
    if config.market_symbol in panel.symbols:
        msg = f"{config.market_symbol} to indeks odniesienia, nie może być w koszyku"
        raise ConfigurationError(msg)
    return StockMarket(
        panel=panel,
        eligible=liquid_universe(panel, config.universe),
        costs=config.costs.model(f"ANY.{VENUE}", fees),
    )


def _bot(
    config: StockStudyConfig, plan: StrategyPlan, policy: RiskPolicy, symbols: Sequence[str]
) -> BotConfig:
    """Jeden bot na całym koncie, z limitami strat równymi polityce."""
    limits = policy.limits
    return BotConfig(
        bot_id=plan.name.replace("_", "-") + "-study",
        strategy=plan.name,
        strategy_version=plan.version,
        lifecycle=Lifecycle.BACKTEST,
        venue=VENUE,
        account="stock-study",
        instruments=tuple(domain_symbol(s) for s in symbols),
        risk=BotRiskConfig(
            risk_per_trade_pct=config.risk_per_trade_pct,
            daily_loss_limit_pct=limits.bot_daily_loss_pct,
            max_drawdown_pct=limits.bot_max_drawdown_pct,
            max_effective_leverage=limits.max_effective_leverage,
            max_orders_per_minute=limits.max_orders_per_minute,
        ),
    )


def _first_row(config: StockStudyConfig, panel: StockPanel) -> int:
    """Wiersz pierwszej sesji okresu badawczego."""
    row = next((i for i, d in enumerate(panel.days) if d >= config.research.start), None)
    if row is None or row == 0:
        msg = f"Brak danych sprzed i z okresu badawczego od {config.research.start}"
        raise ConfigurationError(msg)
    return row


def run_variant(
    config: StockStudyConfig,
    market: StockMarket,
    policy: RiskPolicy,
    plan: StrategyPlan,
    params: DomainModel,
) -> StockVariant:
    panel = market.panel
    refuse_frozen(config, panel)
    strategy = plan.registry[plan.name].make(params)
    before = _first_row(config, panel)
    if before < strategy.warmup:
        msg = f"{plan.name}: potrzeba {strategy.warmup} sesji rozbiegu, a jest {before}"
        raise ConfigurationError(msg)
    result = run_stock_backtest(
        market,
        strategy.prepare(panel, market.eligible),
        bot=_bot(config, plan, policy, panel.symbols),
        policy=policy,
        rules=config.execution,
        capital=config.capital,
        trade_from=config.research.start,
        trade_until=config.research.end,
    )
    equity = [float(p.equity) for p in result.equity]
    return StudyVariant(
        label=plan.label(params),
        # Decyzje liczy raport, ale tylko w wariancie bazowym, a zajmują po kilkadziesiąt MB.
        result=result if params == plan.base_params() else replace(result, decisions=()),
        performance=Performance.of(equity, days_per_year=SESSIONS_PER_YEAR),
        returns=returns_from_equity(equity),
    )


def hold_index(config: StockStudyConfig, panel: StockPanel) -> Benchmark:
    """Cały kapitał w indeksie od zamknięcia przed okresem, z dywidendami i bez kosztów."""
    values = panel.market[_first_row(config, panel) - 1 :]
    equity = tuple(float(v) for v in values / values[0] * float(config.capital))
    return Benchmark(
        f"trzymanie {config.market_symbol}",
        Performance.of(equity, days_per_year=SESSIONS_PER_YEAR),
        equity,
    )


def fingerprint(market: StockMarket) -> str:
    """Skrót danych i składu koszyka, żeby dało się sprawdzić, że badanie użyło tych samych."""
    panel, digest = market.panel, hashlib.sha256()
    digest.update("|".join(d.isoformat() for d in panel.days).encode())
    digest.update("|".join(panel.symbols).encode())
    for values in (
        panel.open,
        panel.high,
        panel.low,
        panel.close,
        panel.volume,
        panel.split,
        panel.dividend,
        panel.market,
    ):
        # Różne zapisy NaN to ta sama informacja: brak handlu.
        digest.update(np.where(np.isnan(values), -1.0, values).tobytes())
    digest.update(np.packbits(market.eligible).tobytes())
    return digest.hexdigest()[:16]


def conclude(
    config: StockStudyConfig,
    market: StockMarket,
    results: Mapping[str, Sequence[StockVariant]],
) -> StockStudy:
    """Ocena wszystkich strategii, gdy policzone są wszystkie warianty każdej z nich."""
    benchmark = hold_index(config, market.panel)
    studies, overall_pbo = assess_all(config, results, hurdle=benchmark)
    days = tuple(p.ts for p in studies[0].base.result.equity)
    if len(days) != len(benchmark.equity):
        msg = "Bot i indeks muszą mieć te same sesje"
        raise ConfigurationError(msg)
    return StockStudy(
        config=config,
        strategies=studies,
        benchmark=benchmark,
        overall_pbo=overall_pbo,
        days=days,
        data_fingerprint=fingerprint(market),
    )


__all__ = [
    "KnownGap",
    "StockPlan",
    "StockStrategyStudy",
    "StockStudy",
    "StockStudyConfig",
    "StockUniverseConfig",
    "StockVariant",
    "conclude",
    "fingerprint",
    "hold_index",
    "load_stock_study",
    "refuse_frozen",
    "run_variant",
    "stock_market",
]
