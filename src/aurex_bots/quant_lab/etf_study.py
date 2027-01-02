"""Badanie trendu na branżach według karty: długa historia, a po niej prawdziwe fundusze.

Etap 1 zamienia dzienne zwroty branż na tablicę cen i prowadzi bota tą samą drogą co badanie
akcji. Wynik strategii i rynku liczy się ponad stopę wolną od ryzyka, a gotówka ma zerową
nadwyżkę. Etap 2 ma tu tylko swój plan z karty: kod powstanie, gdy etap 1 przejdzie.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, ClassVar, NamedTuple, Self

import numpy as np
from pydantic import Field, model_validator

from aurex_bots.core import ConfigurationError, FeeSchedule
from aurex_bots.core.config import load_yaml
from aurex_bots.core.models import DomainModel
from aurex_bots.core.types import NonNegativeAmount, PositiveAmount
from aurex_bots.processing.stock_panel import FloatArray, StockPanel, column_index
from aurex_bots.quant_lab.evaluation import (
    Benchmark,
    PlanStudy,
    Registered,
    check_variants,
    month_interval,
)
from aurex_bots.quant_lab.metrics import (
    SESSIONS_PER_YEAR,
    annualised_sharpe,
    deflated_sharpe,
    overfitting_probability,
)
from aurex_bots.quant_lab.stock_study import (
    StockPlan,
    StockStrategyStudy,
    StockStudyConfig,
    StockVariant,
    fingerprint,
    run_variant,
    stock_market,
)
from aurex_bots.quant_lab.stocks import StockMarket, StockResult
from aurex_bots.quant_lab.study import Check, Performance, Period
from aurex_bots.risk import RiskPolicy
from aurex_bots.strategies.industry_trend import IndustryTrend, IndustryTrendParams

#: Cena branży zaczyna od 50 USD i dzieli się 2:1, gdy dojdzie do 100.
_FIRST_PRICE, _SPLIT_AT = 50.0, 100.0
#: Obrotu branż nie ma w danych; stała kwota wystarcza, bo wpływ zlecenia jest w poślizgu.
_TURNOVER = 1_000_000.0


class EtfPlan(StockPlan):
    """Osobny spis strategii: bot bierze swoje z :class:`StockPlan` i tej tam nie znajdzie."""

    registry: ClassVar[Mapping[str, Registered]] = {
        IndustryTrend.name: Registered(IndustryTrendParams, IndustryTrend, IndustryTrend.version)
    }


class EtfStage(StockStudyConfig):
    """Jeden etap: wspólna część karty razem z tym, co dotyczy tylko jego danych."""

    strategies: tuple[EtfPlan, ...] = Field(min_length=1, max_length=1)
    #: Czy limit obsunięcia zatrzymuje bota na stałe, tak jak na koncie.
    halt_on_drawdown: bool


class IndustryStage(EtfStage):
    """Etap 1: zwroty branż z biblioteki Kennetha Frencha."""

    source: str = Field(min_length=1)
    industries_file: str = Field(min_length=1)
    factors_file: str = Field(min_length=1)
    #: Wcześniejsze lata, tylko informacyjnie.
    background: Period
    #: Roczna opłata funduszu, odejmowana od zwrotów branż.
    fund_fee_pct: NonNegativeAmount = Field(lt=100)

    @model_validator(mode="after")
    def _check_background(self) -> Self:
        if not self.history_start < self.background.start < self.background.end:
            msg = "Lata informacyjne potrzebują wcześniejszych danych na rozbieg"
            raise ValueError(msg)
        if self.background.end > self.research.start:
            msg = "Lata informacyjne nie mogą zachodzić na okres oceny"
            raise ValueError(msg)
        return self


class FundStage(EtfStage):
    """Etap 2: fundusze wybrane po nazwach."""

    symbols: tuple[str, ...] = Field(min_length=1)
    #: Fundusze liczone razem do limitu na jeden instrument.
    counted_together: dict[str, tuple[str, ...]]
    min_turnover: PositiveAmount

    @model_validator(mode="after")
    def _check_symbols(self) -> Self:
        if len(set(self.symbols)) != len(self.symbols):
            msg = "Fundusze nie mogą się powtarzać"
            raise ValueError(msg)
        if not {s for g in self.counted_together.values() for s in g} <= set(self.symbols):
            msg = "Razem liczą się tylko fundusze z koszyka"
            raise ValueError(msg)
        return self


class EtfStudyConfig(DomainModel):
    stage1: IndustryStage
    stage2: FundStage


def load_etf_study(path: Path) -> EtfStudyConfig:
    raw = load_yaml(path, what="badania na funduszach ETF")
    if not isinstance(raw, dict) or not {"stage1", "stage2"} <= set(raw):
        msg = f"{path}: badanie musi mieć etapy stage1 i stage2"
        raise ConfigurationError(msg)
    stages: dict[str, Any] = {name: raw.pop(name) for name in ("stage1", "stage2")}
    return EtfStudyConfig.model_validate({n: {**raw, **stage} for n, stage in stages.items()})


def stage_policy(stage: EtfStage, policy: RiskPolicy) -> RiskPolicy:
    """Polityka ryzyka etapu; bez trwałego zatrzymania tylko tam, gdzie mówi tak karta.

    Przez pół wieku limit obsunięcia przekroczy prawie każdy portfel akcji, a limit kwoty
    zlecenia konto, które rośnie. Twarde pułapy polityki zostają w mocy dla każdego bota: omija
    je tylko ta symulacja, bo ``model_copy`` nie sprawdza wartości.
    """
    if stage.halt_on_drawdown:
        return policy
    limits = policy.limits.model_copy(
        update={
            "bot_max_drawdown_pct": Decimal(100),
            "account_max_drawdown_pct": Decimal(100),
            "max_order_notional": Decimal(10) ** 15,
        }
    )
    return policy.model_copy(update={"limits": limits})


# --- dane ------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class IndustryHistory:
    """Dzienne zwroty jako ułamki; ``NaN`` to dzień, w którym branża nie ma danych."""

    days: tuple[date, ...]
    names: tuple[str, ...]
    returns: FloatArray
    #: Cały rynek akcji, razem ze stopą wolną od ryzyka.
    market: FloatArray
    risk_free: FloatArray

    def until(self, day: date) -> IndustryHistory:
        rows = sum(d < day for d in self.days)
        return IndustryHistory(
            self.days[:rows],
            self.names,
            self.returns[:rows],
            self.market[:rows],
            self.risk_free[:rows],
        )

    def rows(self, period: Period) -> slice:
        """Sesje okresu; przed pierwszą musi być co najmniej jedna."""
        inside = [i for i, d in enumerate(self.days) if period.start <= d < period.end]
        if not inside or inside[0] == 0:
            msg = f"Brak danych sprzed i z okresu od {period.start}"
            raise ConfigurationError(msg)
        return slice(inside[0], inside[-1] + 1)


def industry_levels(stage: IndustryStage, history: IndustryHistory) -> FloatArray:
    """Wartość jednego dolara w każdej branży po opłacie funduszu; brak danych to brak zmiany."""
    daily_fee = (1 - float(stage.fund_fee_pct) / 100) ** (1 / SESSIONS_PER_YEAR)
    growth = (1 + history.returns) * daily_fee
    return np.asarray(np.cumprod(np.where(np.isnan(growth), 1.0, growth), axis=0), dtype=np.float64)


def industry_market(
    stage: IndustryStage, history: IndustryHistory, fees: FeeSchedule
) -> StockMarket:
    """Każda branża to jeden szereg cen, w którym cała świeca jest ceną zamknięcia.

    Strategia widzi dane do sesji ``t``, a zlecenie wykonuje się po cenie otwarcia ``t+1``, czyli
    tutaj po zamknięciu ``t+1``.
    """
    value = _FIRST_PRICE * industry_levels(stage, history)
    split, parts = np.ones_like(value), np.ones(value.shape[1])
    for row, now in enumerate(value):
        split[row] = np.where((now / parts >= _SPLIT_AT) & ~np.isnan(history.returns[row]), 2, 1)
        parts = parts * split[row]
    price = np.where(np.isnan(history.returns), np.nan, value / np.cumprod(split, axis=0))
    panel = StockPanel(
        days=history.days,
        symbols=tuple(name.upper() for name in history.names),
        open=price,
        high=price,
        low=price,
        close=price,
        volume=_TURNOVER / price,
        split=split,
        dividend=np.zeros_like(price),
        market=np.cumprod(1 + history.market),
    )
    return stock_market(stage, panel, fees)


# --- wynik ponad stopę wolną od ryzyka -------------------------------------------------------


def above_cash(variant: StockVariant, risk_free: FloatArray, capital: Decimal) -> StockVariant:
    """Zwroty konta bez tego, co zainwestowana część zarobiłaby w bonach skarbowych.

    Konto w symulacji nie płaci odsetek od gotówki, więc odejmujemy stopę tylko od pozycji. To
    ten sam wynik, jaki dałoby odjęcie jej od całego konta, w którym gotówka leży w bonach.
    """
    points = variant.result.equity
    if len(points) != len(risk_free) + 1:
        msg = "Stopa wolna od ryzyka musi mieć te same sesje co wynik"
        raise ConfigurationError(msg)
    equity = np.array([float(p.equity) for p in points])
    invested = np.array([float(p.exposure) for p in points[:-1]]) / equity[:-1]
    returns = equity[1:] / equity[:-1] - 1 - invested * risk_free
    return replace(
        variant,
        returns=returns,
        performance=Performance.of(_grow(returns, capital), days_per_year=SESSIONS_PER_YEAR),
    )


def _grow(returns: FloatArray, capital: Decimal) -> tuple[float, ...]:
    return tuple((float(capital) * np.cumprod(np.concatenate([[1.0], 1 + returns]))).tolist())


def trades_above_cash(
    stage: IndustryStage, history: IndustryHistory, result: StockResult
) -> list[tuple[datetime, float]]:
    """Chwila wejścia i wynik w R, pomniejszony o bony za czas trzymania.

    Bony liczą się od bieżącej wartości pozycji, tak samo jak w zwrotach konta.
    """
    levels = industry_levels(stage, history)
    before = np.vstack([levels[:1], levels[:-1]])
    earned = np.cumsum(before * history.risk_free[:, None], axis=0)
    row_of = {day: i for i, day in enumerate(history.days)}
    columns = column_index([name.upper() for name in history.names])
    found = []
    for item in result.trades:
        trade, column = item.trade, columns[item.symbol]
        if trade.closed_at is None:
            continue
        first, last = (
            # Sesja w Nowym Jorku kończy się przed północą UTC, więc data jest ta sama.
            row_of[at.date()]
            for at in (trade.opened_at, trade.closed_at)
        )
        units = float(trade.entry_price * trade.quantity) / levels[first, column]
        cash = units * (earned[last, column] - earned[first, column])
        found.append((trade.opened_at, (float(trade.net_pnl) - cash) / float(trade.planned_risk)))
    return found


class Comparison(NamedTuple):
    """Sharpe roczny ponad stopę wolną od ryzyka w jednym okresie."""

    label: str
    ours: float
    market: float


class Breach(NamedTuple):
    """Zejście poniżej limitu obsunięcia, do powrotu na szczyt."""

    started: datetime
    deepest: float
    recovered: datetime | None


def breaches(days: Sequence[datetime], equity: Sequence[float], limit: float) -> list[Breach]:
    """Obsunięcia konta większe niż ``limit`` (ułamek): kiedy, jak głęboko, kiedy odrobione."""
    found: list[Breach] = []
    peak, started, deepest = equity[0], None, 0.0
    for day, value in zip(days, equity, strict=True):
        if value >= peak:
            if started is not None:
                found.append(Breach(started, deepest, day))
            peak, started, deepest = value, None, 0.0
            continue
        fallen = 1 - value / peak
        if started is None and fallen >= limit:
            started = day
        deepest = max(deepest, fallen)
    return [*found, Breach(started, deepest, None)] if started is not None else found


@dataclass(frozen=True, slots=True)
class LongStudy:
    """Wynik etapu 1."""

    config: IndustryStage
    study: StockStrategyStudy
    benchmark: Benchmark
    #: Wyniki transakcji wariantu bazowego w R, ponad stopę wolną od ryzyka.
    r_values: tuple[float, ...]
    halves: tuple[Comparison, ...]
    #: Informacyjnie: dekady, zwroty miesięczne i lata sprzed okresu oceny.
    decades: tuple[Comparison, ...]
    monthly: Comparison
    background: Comparison | None
    breaches: tuple[Breach, ...]
    days: tuple[datetime, ...]
    data_fingerprint: str


def _compare(
    label: str,
    days: Sequence[date],
    ours: FloatArray,
    market: FloatArray,
    where: Callable[[date], bool],
) -> Comparison:
    chosen = np.array([where(d) for d in days])
    return Comparison(
        label,
        *(annualised_sharpe(r[chosen], days_per_year=SESSIONS_PER_YEAR) for r in (ours, market)),
    )


def _by_month(days: Sequence[date], returns: FloatArray) -> FloatArray:
    months = [(d.year, d.month) for d in days]
    starts = [i for i, m in enumerate(months) if i == 0 or m != months[i - 1]]
    return np.asarray(np.multiply.reduceat(1 + returns, starts) - 1, dtype=np.float64)


def assess_long(
    stage: IndustryStage,
    history: IndustryHistory,
    market: StockMarket,
    policy: RiskPolicy,
    results: Mapping[str, Sequence[StockVariant]],
    *,
    background: Comparison | None = None,
) -> LongStudy:
    """Kryteria etapu 1 na gotowych wynikach wszystkich wariantów."""
    check_variants(stage.strategies, results)
    [plan] = stage.strategies
    rows = history.rows(stage.research)
    cash = history.risk_free[rows]
    days = history.days[rows]
    variants = tuple(above_cash(v, cash, stage.capital) for v in results[plan.name])
    base = next(v for v in variants if v.label == plan.label(plan.base_params()))
    index = history.market[rows] - cash
    hold = _grow(index, stage.capital)
    benchmark = Benchmark("rynek", Performance.of(hold, days_per_year=SESSIONS_PER_YEAR), hold)

    def compare(label: str, where: Callable[[date], bool]) -> Comparison:
        return _compare(label, days, base.returns, index, where)

    middle, limits = stage.second_half_from, stage.criteria
    halves = (
        compare(f"{days[0].year}-{middle.year - 1}", lambda d: d < middle),
        compare(f"{middle.year}-{days[-1].year}", lambda d: d >= middle),
    )
    everything = [v.returns for v in variants]
    dsr = deflated_sharpe(
        base.returns,
        everything,
        earlier_trials=stage.earlier_trials,
        min_variance=1 / (len(base.returns) - 1),
    )
    pbo = overfitting_probability(everything, blocks=stage.cscv_blocks)
    trades = trades_above_cash(stage, history, base.result)
    interval = month_interval(stage, trades)
    whole = Comparison("cały okres", base.performance.sharpe, benchmark.performance.sharpe)
    checks = (
        Check("Deflated Sharpe Ratio", dsr, f"≥ {limits.min_dsr}", dsr >= limits.min_dsr),
        Check("PBO (przeuczenie)", pbo, f"< {limits.max_pbo}", pbo < limits.max_pbo),
        *(
            # Różnicę ocenia pełna liczba, próg w raporcie jest zaokrąglony.
            Check(
                f"Sharpe wyższy niż rynek, {c.label}",
                c.ours,
                f"> {c.market:.2f}",
                c.ours > c.market,
            )
            for c in (whole, *halves)
        ),
        Check(
            "Średni wynik w R ponad bony, dolna granica 95%",
            interval[0] if interval else None,
            "> 0",
            interval is not None and interval[0] > 0,
        ),
    )
    account = [(p.ts, float(p.equity)) for p in base.result.equity]
    before_middle = [value for ts, value in account if ts.date() < middle][-1]
    return LongStudy(
        config=stage,
        study=PlanStudy(
            plan=plan,
            base=base,
            variants=variants,
            dsr=dsr,
            pbo=pbo,
            r_interval=interval,
            second_half_profit=account[-1][1] - before_middle,
            checks=checks,
        ),
        benchmark=benchmark,
        r_values=tuple(r for _, r in trades),
        halves=halves,
        decades=tuple(
            compare(f"{max(first, days[0].year)}-{min(first + 9, days[-1].year)}", _decade(first))
            for first in range(days[0].year // 10 * 10, days[-1].year + 1, 10)
        ),
        monthly=Comparison(
            "zwroty miesięczne",
            *(
                annualised_sharpe(_by_month(days, r), days_per_year=12)
                for r in (base.returns, index)
            ),
        ),
        background=background,
        breaches=tuple(
            breaches(
                [ts for ts, _ in account],
                [value for _, value in account],
                float(policy.limits.bot_max_drawdown_pct) / 100,
            )
        ),
        days=tuple(ts for ts, _ in account),
        data_fingerprint=fingerprint(market),
    )


def _decade(first: int) -> Callable[[date], bool]:
    return lambda day: first <= day.year <= first + 9


def background_years(
    stage: IndustryStage, history: IndustryHistory, policy: RiskPolicy, fees: FeeSchedule
) -> Comparison:
    """Sam wariant bazowy na latach sprzed okresu oceny, tylko informacyjnie."""
    early = history.until(stage.background.end)
    # Druga połowa służy tylko ocenie, a tu jej nie ma.
    years = stage.model_copy(update={"research": stage.background})
    [plan] = stage.strategies
    rows = early.rows(stage.background)
    variant = above_cash(
        run_variant(
            years,
            industry_market(years, early, fees),
            stage_policy(stage, policy),
            plan,
            plan.base_params(),
        ),
        early.risk_free[rows],
        stage.capital,
    )
    days = early.days[rows]
    index = early.market[rows] - early.risk_free[rows]
    return _compare(f"{days[0].year}-{days[-1].year}", days, variant.returns, index, lambda _: True)


__all__ = [
    "Breach",
    "Comparison",
    "EtfStudyConfig",
    "FundStage",
    "IndustryHistory",
    "IndustryStage",
    "LongStudy",
    "above_cash",
    "assess_long",
    "background_years",
    "breaches",
    "industry_levels",
    "industry_market",
    "load_etf_study",
    "stage_policy",
    "trades_above_cash",
]
