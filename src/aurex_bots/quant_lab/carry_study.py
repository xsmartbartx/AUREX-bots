"""Badanie zarobku na finansowaniu według karty zapisanej przed pobraniem danych.

Ocenie podlega wariant bazowy i jego nadwyżka ponad bony skarbowe. Okres zamrożony jest dla
tego modułu niedostępny.
"""

from __future__ import annotations

import hashlib
import itertools
import math
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time
from decimal import Decimal
from pathlib import Path
from typing import Self

import numpy as np
from pydantic import Field, model_validator

from aurex_bots.core import ConfigurationError, FeeSchedule, FeeTier, InstrumentType, Liquidity
from aurex_bots.core.config import load_yaml
from aurex_bots.core.models import DomainModel
from aurex_bots.core.types import (
    Amount,
    Identifier,
    InstrumentId,
    NonNegativeAmount,
    Percent,
    PositiveAmount,
    SemVer,
    Symbol,
)
from aurex_bots.processing import CostModel, SlippageModel
from aurex_bots.quant_lab.carry import (
    CarryInstrument,
    CarryResult,
    MarginRules,
    run_carry_backtest,
)
from aurex_bots.quant_lab.markdown import percent
from aurex_bots.quant_lab.metrics import (
    DAYS_PER_YEAR,
    FloatArray,
    annualised_sharpe,
    bootstrap_mean_interval,
    deflated_sharpe,
    overfitting_probability,
    returns_from_equity,
)
from aurex_bots.quant_lab.study import Check, Performance, Period
from aurex_bots.strategies import CarryParams, FundingCarry

_HUNDRED = Decimal(100)
#: Próg wejścia i wyjścia, którego żadna średnia stawka nie przekroczy w dół.
_ALWAYS = Decimal(-1_000_000)


class LegPlan(DomainModel):
    spot: InstrumentId
    perpetual: InstrumentId
    venue_symbol: Symbol
    lot: PositiveAmount


class MarginConfig(DomainModel):
    spot_share_pct: Percent
    rebalance_below_pct: Percent
    maintenance_pct: Percent


class PerpetualCosts(DomainModel):
    half_spread_bps: NonNegativeAmount
    slippage: SlippageModel
    latency_ms: int = Field(ge=0)
    source: str = Field(min_length=1)

    def model(self, instrument_id: str, fees: FeeSchedule) -> CostModel:
        """Bez stałej stawki finansowania: symulator nalicza je co godzinę z historii."""
        return CostModel(
            instrument_id=instrument_id,
            instrument_type=InstrumentType.PERPETUAL,
            fees=fees,
            volume_30d=Decimal(0),
            half_spread_bps=self.half_spread_bps,
            slippage=self.slippage,
            latency_ms=self.latency_ms,
            funding_rate_per_8h=Decimal(0),
        )


class CarryBase(DomainModel):
    window_days: int = Field(ge=1)
    enter_annual_pct: Amount
    exit_annual_pct: Amount


class CarryGrid(DomainModel):
    window_days: tuple[int, ...] = Field(min_length=1)
    enter_annual_pct: tuple[Amount, ...] = Field(min_length=1)


class CarryCriteria(DomainModel):
    min_dsr: float = Field(ge=0, le=1)
    max_pbo: float = Field(ge=0, le=1)
    min_days_in_position: int = Field(ge=1)


class CarryStudyConfig(DomainModel):
    strategy: Identifier
    strategy_version: SemVer
    card: str = Field(min_length=1)
    capital: PositiveAmount
    legs: tuple[LegPlan, ...] = Field(min_length=1)
    research: Period
    frozen: Period
    second_half_from: date
    last_year_from: date
    base: CarryBase
    grid: CarryGrid
    min_funding_coverage_pct: Percent
    margin: MarginConfig
    max_drawdown_pct: Percent
    perpetual_costs: PerpetualCosts
    cash_rate_pct: dict[int, NonNegativeAmount]
    earlier_trials: int = Field(ge=0)
    block_days: int = Field(ge=2)
    cscv_blocks: int = Field(ge=2)
    bootstrap_samples: int = Field(ge=1000)
    bootstrap_seed: int
    criteria: CarryCriteria

    @model_validator(mode="after")
    def _check(self) -> Self:
        if (self.strategy, self.strategy_version) != (FundingCarry.name, FundingCarry.version):
            msg = f"Karta {self.strategy} {self.strategy_version} nie odpowiada kodowi strategii"
            raise ValueError(msg)
        if self.research.end > self.frozen.start:
            msg = "Okres badawczy nie może zachodzić na zamrożony"
            raise ValueError(msg)
        if self.base_params() not in self.variants():
            msg = "Wariant bazowy musi być jednym ze zgłoszonych wariantów"
            raise ValueError(msg)
        years = range(self.research.start.year, self.research.end.year + 1)
        if missing := [y for y in years if y not in self.cash_rate_pct]:
            msg = f"Brak oprocentowania bonów dla lat: {missing}"
            raise ValueError(msg)
        return self

    def params(self, window_days: int, enter_annual_pct: Decimal) -> CarryParams:
        return CarryParams(
            window_days=window_days,
            enter_annual_pct=enter_annual_pct,
            exit_annual_pct=self.base.exit_annual_pct,
            min_coverage_pct=self.min_funding_coverage_pct,
        )

    def base_params(self) -> CarryParams:
        return self.params(self.base.window_days, self.base.enter_annual_pct)

    def always_params(self) -> CarryParams:
        """Obie nogi trzymane cały czas, bez patrzenia na stawkę."""
        return self.base_params().model_copy(
            update={"enter_annual_pct": _ALWAYS, "exit_annual_pct": _ALWAYS}
        )

    def variants(self) -> tuple[CarryParams, ...]:
        pairs = itertools.product(self.grid.window_days, self.grid.enter_annual_pct)
        return tuple(self.params(window, enter) for window, enter in pairs)

    def rules(self) -> MarginRules:
        return MarginRules(
            spot_share=self.margin.spot_share_pct / _HUNDRED,
            rebalance_below=self.margin.rebalance_below_pct / _HUNDRED,
            maintenance=self.margin.maintenance_pct / _HUNDRED,
            max_drawdown=self.max_drawdown_pct / _HUNDRED,
        )


def load_carry_study(path: Path) -> CarryStudyConfig:
    return CarryStudyConfig.model_validate(load_yaml(path, what="badania finansowania"))


def label(params: CarryParams) -> str:
    if params.enter_annual_pct == _ALWAYS:
        return "cały czas, bez sygnału"
    return f"okno {params.window_days} dni, wejście od {params.enter_annual_pct}%"


@dataclass(frozen=True, slots=True)
class CarryVariant:
    label: str
    params: CarryParams
    result: CarryResult
    performance: Performance
    #: Dzienna nadwyżka ponad bony skarbowe od kapitału zajętego pozycją, ułamek kapitału.
    excess: FloatArray
    #: To samo w walucie konta.
    excess_amounts: FloatArray

    @property
    def excess_sharpe(self) -> float:
        return annualised_sharpe(self.excess)

    @property
    def days_in_position(self) -> int:
        return sum(p.engaged > 0 for p in self.result.points)

    def excess_since(self, day: date) -> float:
        """Nadwyżka od północy ``day``: pierwszy zwrot kończy się dobę później."""
        boundary = datetime.combine(day, time(), tzinfo=UTC)
        points = self.result.points[1:]
        return math.fsum(
            a for p, a in zip(points, self.excess_amounts, strict=True) if p.ts > boundary
        )


@dataclass(frozen=True, slots=True)
class CarryStudy:
    config: CarryStudyConfig
    base: CarryVariant
    variants: tuple[CarryVariant, ...]
    always: CarryVariant
    #: Wariant bazowy przy innych kosztach; nie wchodzi do oceny.
    sensitivities: tuple[CarryVariant, ...]
    dsr_daily: float
    dsr_blocks: float
    pbo: float
    monthly_interval: tuple[float, float]
    checks: tuple[Check, ...]
    data_fingerprint: str

    @property
    def passed(self) -> bool:
        return all(c.passed for c in self.checks)


def _run(
    config: CarryStudyConfig, instruments: Sequence[CarryInstrument], params: CarryParams, name: str
) -> CarryVariant:
    result = run_carry_backtest(
        instruments,
        params,
        config.rules(),
        capital=config.capital,
        start=config.research.start_ts,
        end=config.research.end_ts,
    )
    points = result.points
    equity = [float(p.equity) for p in points]
    # Doba kończąca się o północy należy do dnia, w którym się zaczęła.
    interest = np.asarray(
        [
            float(p.engaged * config.cash_rate_pct[before.ts.year]) / 100 / DAYS_PER_YEAR
            for before, p in itertools.pairwise(points)
        ]
    )
    amounts = np.diff(np.asarray(equity)) - interest
    return CarryVariant(
        label=name,
        params=params,
        result=result,
        performance=Performance.of(equity),
        excess=returns_from_equity(equity) - interest / np.asarray(equity[:-1]),
        excess_amounts=amounts,
    )


def _blocks(returns: FloatArray, days: int) -> FloatArray:
    """Sumy zwrotów z kolejnych ``days`` dni; niepełny blok odcinamy z początku."""
    count = len(returns) // days
    return np.asarray(returns[-count * days :].reshape(count, days).sum(axis=1), dtype=np.float64)


def _monthly(variant: CarryVariant) -> list[float]:
    months: defaultdict[tuple[int, int], list[float]] = defaultdict(list)
    for (before, _), value in zip(
        itertools.pairwise(variant.result.points), variant.excess, strict=True
    ):
        months[before.ts.year, before.ts.month].append(float(value))
    return [math.fsum(values) for values in months.values()]


def refuse_frozen(config: CarryStudyConfig, instruments: Sequence[CarryInstrument]) -> None:
    for item in instruments:
        if item.history.end > config.research.end_ts:
            msg = (
                f"Dane {item.spot} sięgają {item.history.end.isoformat()}, a okres badawczy "
                f"kończy się {config.research.end}. Okres zamrożony jest nietykalny."
            )
            raise ConfigurationError(msg)


def fingerprint(instruments: Sequence[CarryInstrument]) -> str:
    """Skrót danych, żeby dało się sprawdzić, że badanie użyło tych samych."""
    digest = hashlib.sha256()
    for item in instruments:
        history = item.history
        digest.update(f"{item.spot}|{item.perpetual}|{history.first.isoformat()}\n".encode())
        for column in (
            history.spot_open,
            history.spot_close,
            history.perpetual_open,
            history.perpetual_high,
            history.perpetual_close,
            history.funding,
            history.relative_funding,
        ):
            digest.update(
                "|".join("" if v is None else str(v.normalize()) for v in column).encode()
            )
    return digest.hexdigest()[:16]


def _free(model: CostModel) -> CostModel:
    tier = FeeTier(min_volume=Decimal(0), taker_rate=Decimal(0), maker_rate=Decimal(0))
    return model.model_copy(
        update={
            "fees": model.fees.model_copy(update={"tiers": (tier,)}),
            "half_spread_bps": Decimal(0),
            "slippage": SlippageModel(base_bps=Decimal(0), impact_bps=Decimal(0)),
        }
    )


def _doubled(model: CostModel) -> CostModel:
    slippage = model.slippage
    return model.model_copy(
        update={
            "half_spread_bps": model.half_spread_bps * 2,
            "slippage": SlippageModel(
                base_bps=slippage.base_bps * 2, impact_bps=slippage.impact_bps * 2
            ),
        }
    )


def _sensitivities(
    instruments: Sequence[CarryInstrument],
) -> list[tuple[str, list[CarryInstrument]]]:
    maker = instruments[0].spot_costs.fee_rate(Liquidity.MAKER)
    return [
        (
            f"spot maker {percent(maker, 2)}",
            [replace(i, spot_liquidity=Liquidity.MAKER) for i in instruments],
        ),
        (
            "podwójny spread i poślizg",
            [
                replace(
                    i,
                    spot_costs=_doubled(i.spot_costs),
                    perpetual_costs=_doubled(i.perpetual_costs),
                )
                for i in instruments
            ],
        ),
        (
            "bez żadnych kosztów",
            [
                replace(i, spot_costs=_free(i.spot_costs), perpetual_costs=_free(i.perpetual_costs))
                for i in instruments
            ],
        ),
    ]


def _checks(
    config: CarryStudyConfig, base: CarryVariant, dsr: float, pbo: float, low: float
) -> tuple[Check, ...]:
    limits = config.criteria
    second = base.excess_since(config.second_half_from)
    last = base.excess_since(config.last_year_from)
    failures = base.result.liquidations + (base.result.halted_at is not None)
    days = base.days_in_position
    return (
        Check("Deflated Sharpe Ratio nadwyżki", dsr, f"≥ {limits.min_dsr}", dsr >= limits.min_dsr),
        Check("PBO (przeuczenie)", pbo, f"< {limits.max_pbo}", pbo < limits.max_pbo),
        Check("Miesięczna nadwyżka, dolna granica 95% (%)", low * 100, "> 0", low > 0),
        Check(f"Nadwyżka od {config.second_half_from:%d.%m.%Y} (USD)", second, "> 0", second > 0),
        Check(f"Nadwyżka od {config.last_year_from:%d.%m.%Y} (USD)", last, "> 0", last > 0),
        Check("Likwidacje i limit obsunięcia (liczba)", failures, "0", failures == 0),
        Check(
            "Dni z otwartą pozycją (liczba)",
            days,
            f"≥ {limits.min_days_in_position}",
            days >= limits.min_days_in_position,
        ),
    )


def run_carry_study(config: CarryStudyConfig, instruments: Sequence[CarryInstrument]) -> CarryStudy:
    expected = [(leg.spot, leg.perpetual) for leg in config.legs]
    if [(i.spot, i.perpetual) for i in instruments] != expected:
        msg = "Instrumenty nie odpowiadają karcie badania"
        raise ConfigurationError(msg)
    refuse_frozen(config, instruments)
    variants = tuple(_run(config, instruments, p, label(p)) for p in config.variants())
    always = _run(config, instruments, config.always_params(), label(config.always_params()))
    base = next(v for v in variants if v.params == config.base_params())
    sensitivities = tuple(
        _run(config, changed, config.base_params(), name)
        for name, changed in _sensitivities(instruments)
    )

    trials = [v.excess for v in (*variants, always)]
    earlier = config.earlier_trials
    dsr_daily = deflated_sharpe(base.excess, trials, earlier_trials=earlier)
    blocks = config.block_days
    dsr_blocks = deflated_sharpe(
        _blocks(base.excess, blocks), [_blocks(t, blocks) for t in trials], earlier_trials=earlier
    )
    pbo = overfitting_probability([v.excess for v in variants], blocks=config.cscv_blocks)
    interval = bootstrap_mean_interval(
        _monthly(base), samples=config.bootstrap_samples, seed=config.bootstrap_seed
    )
    return CarryStudy(
        config=config,
        base=base,
        variants=variants,
        always=always,
        sensitivities=sensitivities,
        dsr_daily=dsr_daily,
        dsr_blocks=dsr_blocks,
        pbo=pbo,
        monthly_interval=interval,
        checks=_checks(config, base, min(dsr_daily, dsr_blocks), pbo, interval[0]),
        data_fingerprint=fingerprint(instruments),
    )


__all__ = [
    "CarryStudy",
    "CarryStudyConfig",
    "CarryVariant",
    "fingerprint",
    "label",
    "load_carry_study",
    "refuse_frozen",
    "run_carry_study",
]
