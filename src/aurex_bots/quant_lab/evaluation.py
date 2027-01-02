"""Wspólna ocena strategii z kart zapisanych przed wynikiem, niezależna od rynku.

Ocenie podlega wariant bazowy każdej strategii. Do Deflated Sharpe Ratio liczą się wszystkie
warianty wszystkich strategii i próby z wcześniejszych badań, bo każda z nich była szansą na
przypadkowy sukces.
"""

from __future__ import annotations

import itertools
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any, ClassVar, NamedTuple, Protocol, Self

from pydantic import Field, model_validator

from aurex_bots.core import (
    ConfigurationError,
    Initiator,
    KillSwitchEvent,
    KillSwitchLevel,
    RiskDecision,
)
from aurex_bots.core.models import DomainModel
from aurex_bots.core.types import Identifier, Percent, PositiveAmount, SemVer
from aurex_bots.quant_lab.metrics import (
    FloatArray,
    bootstrap_cluster_mean_interval,
    deflated_sharpe,
    overfitting_probability,
)
from aurex_bots.quant_lab.study import Check, Criteria, Performance, Period
from aurex_bots.quant_lab.trades import Trade
from aurex_bots.strategy_runtime import EquityPoint


class Registered(NamedTuple):
    """Strategia dostępna w badaniu: model parametrów, konstruktor i wersja z kodu."""

    params: type[DomainModel]
    make: Callable[[Any], Any]
    version: str


class StrategyPlan(DomainModel):
    """Co karta mówi o jednej strategii: wariant bazowy i siatka wariantów."""

    registry: ClassVar[Mapping[str, Registered]] = {}

    name: Identifier
    version: SemVer
    card: str = Field(min_length=1)
    base: dict[str, Any]
    grid: dict[str, tuple[Any, ...]] = Field(min_length=1)

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.name not in self.registry:
            msg = f"Nieznana strategia {self.name}"
            raise ValueError(msg)
        if self.version != self.registry[self.name].version:
            msg = f"Karta {self.name} {self.version}, a w kodzie {self.registry[self.name].version}"
            raise ValueError(msg)
        if self.base_params() not in self.variants():
            msg = f"{self.name}: wariant bazowy musi być jednym ze zgłoszonych wariantów"
            raise ValueError(msg)
        return self

    def base_params(self) -> DomainModel:
        return self.registry[self.name].params.model_validate(self.base)

    def variants(self) -> tuple[DomainModel, ...]:
        names = tuple(self.grid)
        return tuple(
            self.registry[self.name].params.model_validate(
                {**self.base, **dict(zip(names, values, strict=True))}
            )
            for values in itertools.product(*self.grid.values())
        )

    def label(self, params: DomainModel) -> str:
        """Tylko to, czym warianty się różnią, np. ``entry_days=50, stop_atr=3``."""
        return ", ".join(f"{name}={getattr(params, name)}" for name in self.grid)


class StudySettings(DomainModel):
    """Część karty wspólna dla każdego rynku: okresy, próby i progi."""

    card: str = Field(min_length=1)
    capital: PositiveAmount
    risk_per_trade_pct: Percent
    research: Period
    frozen: Period
    second_half_from: date
    strategies: tuple[StrategyPlan, ...] = Field(min_length=1)
    earlier_trials: int = Field(ge=0)
    cscv_blocks: int = Field(ge=2)
    bootstrap_samples: int = Field(ge=1000)
    bootstrap_seed: int
    criteria: Criteria

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.research.end > self.frozen.start:
            msg = "Okres badawczy nie może zachodzić na zamrożony"
            raise ValueError(msg)
        if not self.research.start < self.second_half_from < self.research.end:
            msg = "Druga połowa musi zaczynać się wewnątrz okresu badawczego"
            raise ValueError(msg)
        names = [s.name for s in self.strategies]
        if len(set(names)) != len(names):
            msg = "Strategie nie mogą się powtarzać"
            raise ValueError(msg)
        return self

    @property
    def trials(self) -> int:
        """Wszystkie próby, które mogły przypadkiem dać dobry wynik."""
        return self.earlier_trials + sum(len(s.variants()) for s in self.strategies)


class TradeRecord(Protocol):
    @property
    def trade(self) -> Trade: ...


class BacktestOutcome(Protocol):
    """Co ocena i raport muszą wiedzieć o wyniku backtestu."""

    @property
    def trades(self) -> Sequence[TradeRecord]: ...

    @property
    def open_trades(self) -> Sequence[TradeRecord]: ...

    @property
    def equity(self) -> Sequence[EquityPoint]: ...

    @property
    def decisions(self) -> Sequence[RiskDecision]: ...

    @property
    def kill_switch_events(self) -> Sequence[KillSwitchEvent]: ...


@dataclass(frozen=True, slots=True)
class StudyVariant[R: BacktestOutcome]:
    label: str
    result: R
    performance: Performance
    returns: FloatArray

    @property
    def r_values(self) -> list[float]:
        return [float(t.trade.r_multiple) for t in self.result.trades]

    @property
    def exposed_days(self) -> float:
        points = self.result.equity
        return sum(p.exposure > 0 for p in points) / len(points)

    @property
    def exposure_share(self) -> tuple[float, float]:
        """Średni i największy udział pozycji w kapitale."""
        shares = [float(p.exposure / p.equity) for p in self.result.equity]
        return sum(shares) / len(shares), max(shares)

    @property
    def halt(self) -> KillSwitchEvent | None:
        """Trwałe zatrzymanie bota przez ``risk``; w symulacji nikt go nie wznawia."""
        for event in self.result.kill_switch_events:
            permanent = event.level is not KillSwitchLevel.NONE and event.expires_at is None
            if permanent and event.initiator is Initiator.RISK_ENGINE:
                return event
        return None


@dataclass(frozen=True, slots=True)
class PlanStudy[R: BacktestOutcome]:
    """Ocena jednej strategii."""

    plan: StrategyPlan
    base: StudyVariant[R]
    variants: tuple[StudyVariant[R], ...]
    dsr: float
    pbo: float
    r_interval: tuple[float, float] | None
    second_half_profit: float
    checks: tuple[Check, ...]

    @property
    def passed(self) -> bool:
        return all(c.passed for c in self.checks)


@dataclass(frozen=True, slots=True)
class Benchmark:
    name: str
    performance: Performance
    equity: tuple[float, ...]


def month_interval(
    settings: StudySettings, results: Iterable[tuple[datetime, float]]
) -> tuple[float, float] | None:
    """Przedział ufności średniej z losowania całych miesięcy wejścia w transakcje."""
    months: defaultdict[tuple[int, int], list[float]] = defaultdict(list)
    for opened, value in results:
        months[opened.year, opened.month].append(value)
    if len(months) < 2:
        return None
    return bootstrap_cluster_mean_interval(
        list(months.values()), samples=settings.bootstrap_samples, seed=settings.bootstrap_seed
    )


def _assess[R: BacktestOutcome](
    settings: StudySettings,
    plan: StrategyPlan,
    variants: Sequence[StudyVariant[R]],
    all_returns: Sequence[FloatArray],
    hurdle: Benchmark | None,
) -> PlanStudy[R]:
    base = next(v for v in variants if v.label == plan.label(plan.base_params()))
    dsr = deflated_sharpe(base.returns, all_returns, earlier_trials=settings.earlier_trials)
    pbo = overfitting_probability([v.returns for v in variants], blocks=settings.cscv_blocks)
    interval = month_interval(
        settings, ((t.trade.opened_at, float(t.trade.r_multiple)) for t in base.result.trades)
    )
    boundary = datetime.combine(settings.second_half_from, datetime.min.time(), tzinfo=UTC)
    # Stan na północ: na giełdzie akcji to zamknięcie ostatniej sesji pierwszej połowy.
    middle = [p for p in base.result.equity if p.ts <= boundary][-1]
    late_profit = float(base.result.equity[-1].equity - middle.equity)
    limits = settings.criteria
    trades = len(base.result.trades)
    checks: tuple[Check, ...] = (
        Check("Deflated Sharpe Ratio", dsr, f"≥ {limits.min_dsr}", dsr >= limits.min_dsr),
        Check("PBO (przeuczenie)", pbo, f"< {limits.max_pbo}", pbo < limits.max_pbo),
        Check("Liczba transakcji", trades, f"≥ {limits.min_trades}", trades >= limits.min_trades),
        Check(
            "Średni wynik w R, dolna granica 95%",
            interval[0] if interval else None,
            "> 0",
            interval is not None and interval[0] > 0,
        ),
        Check(
            f"Zysk netto od {settings.second_half_from:%d.%m.%Y} (USD)",
            late_profit,
            "> 0",
            late_profit > 0,
        ),
    )
    if hurdle is not None:
        ours, theirs = base.performance.sharpe, hurdle.performance.sharpe
        # Różnicę ocenia pełna liczba, próg w raporcie jest zaokrąglony.
        checks += (
            Check(f"Sharpe wyższy niż {hurdle.name}", ours, f"> {theirs:.2f}", ours > theirs),
        )
    return PlanStudy(
        plan=plan,
        base=base,
        variants=tuple(variants),
        dsr=dsr,
        pbo=pbo,
        r_interval=interval,
        second_half_profit=late_profit,
        checks=checks,
    )


def check_variants[R: BacktestOutcome](
    plans: Iterable[StrategyPlan], results: Mapping[str, Sequence[StudyVariant[R]]]
) -> None:
    """Odmawia oceny, gdy wyniki to nie wszystkie zgłoszone warianty we właściwej kolejności."""
    for plan in plans:
        expected = [plan.label(p) for p in plan.variants()]
        if [v.label for v in results.get(plan.name, ())] != expected:
            msg = f"{plan.name}: wyniki nie odpowiadają zgłoszonym wariantom"
            raise ConfigurationError(msg)


def assess_all[R: BacktestOutcome](
    settings: StudySettings,
    results: Mapping[str, Sequence[StudyVariant[R]]],
    *,
    hurdle: Benchmark | None = None,
) -> tuple[tuple[PlanStudy[R], ...], float]:
    """Ocena każdej strategii oraz PBO wyboru najlepszego wariantu spośród wszystkich naraz.

    ``hurdle`` to punkt odniesienia, który strategia musi pobić, np. trzymanie indeksu.
    """
    check_variants(settings.strategies, results)
    everything = [v.returns for plan in settings.strategies for v in results[plan.name]]
    studies = tuple(
        _assess(settings, plan, results[plan.name], everything, hurdle)
        for plan in settings.strategies
    )
    return studies, overfitting_probability(everything, blocks=settings.cscv_blocks)


__all__ = [
    "BacktestOutcome",
    "Benchmark",
    "PlanStudy",
    "Registered",
    "StrategyPlan",
    "StudySettings",
    "StudyVariant",
    "TradeRecord",
    "assess_all",
    "check_variants",
    "month_interval",
]
