"""Badanie strategii według jej karty: warianty, miary, kryteria bramki B2.

Zakres badania (daty, warianty, progi) pochodzi z pliku zapisanego przed pierwszym
uruchomieniem. Okres zamrożony jest dla tego modułu niedostępny: podanie choć jednej świecy
spoza okresu badawczego kończy się błędem.
"""

from __future__ import annotations

import hashlib
import itertools
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Self

from pydantic import Field, model_validator

from aurex_bots.core import (
    BotConfig,
    Candle,
    ConfigurationError,
    Instrument,
    KillSwitchLevel,
    Lifecycle,
    Liquidity,
    OrderSide,
)
from aurex_bots.core.config import load_yaml
from aurex_bots.core.models import DomainModel
from aurex_bots.core.types import PositiveAmount
from aurex_bots.processing import CostModel
from aurex_bots.quant_lab.metrics import (
    DAYS_PER_YEAR,
    FloatArray,
    annualised_sharpe,
    bootstrap_mean_interval,
    deflated_sharpe,
    max_drawdown,
    overfitting_probability,
    returns_from_equity,
)
from aurex_bots.quant_lab.turnover import DailyTurnover
from aurex_bots.risk import RiskPolicy
from aurex_bots.strategies import MomentumParams, TimeSeriesMomentum

if TYPE_CHECKING:
    from aurex_bots.quant_lab.backtest import BacktestResult


class Period(DomainModel):
    """Okres od północy ``start`` do północy ``end`` (dzień ``end`` już nie należy)."""

    start: date
    end: date

    @model_validator(mode="after")
    def _check(self) -> Self:
        if not self.start < self.end:
            msg = "Początek okresu musi być przed końcem"
            raise ValueError(msg)
        return self

    @property
    def start_ts(self) -> datetime:
        return datetime.combine(self.start, time(), tzinfo=UTC)

    @property
    def end_ts(self) -> datetime:
        return datetime.combine(self.end, time(), tzinfo=UTC)


class Criteria(DomainModel):
    min_dsr: float = Field(ge=0, le=1)
    max_pbo: float = Field(ge=0, le=1)
    min_trades: int = Field(ge=1)


class StudyConfig(DomainModel):
    strategy: str
    strategy_version: str
    card: str = Field(min_length=1, description="Karta strategii zapisana przed badaniem")
    capital: PositiveAmount
    research: Period
    frozen: Period
    base: MomentumParams
    horizon_scales: tuple[PositiveAmount, ...] = Field(min_length=1)
    stop_atr: tuple[PositiveAmount, ...] = Field(min_length=1)
    cscv_blocks: int = Field(ge=2)
    bootstrap_samples: int = Field(ge=1000)
    bootstrap_seed: int
    criteria: Criteria

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.research.end > self.frozen.start:
            msg = "Okres badawczy nie może zachodzić na zamrożony"
            raise ValueError(msg)
        if self.base not in self.variants():
            msg = "Wariant bazowy musi być jednym ze zgłoszonych wariantów"
            raise ValueError(msg)
        return self

    def variants(self) -> tuple[MomentumParams, ...]:
        found = []
        for scale, stop in itertools.product(self.horizon_scales, self.stop_atr):
            horizons = [h * scale for h in self.base.horizons_days]
            if any(h != int(h) for h in horizons):
                msg = f"Skala {scale} daje niecałkowite horyzonty"
                raise ValueError(msg)
            found.append(
                self.base.model_copy(
                    update={"horizons_days": tuple(int(h) for h in horizons), "stop_atr": stop}
                )
            )
        return tuple(found)


def load_study(path: Path) -> StudyConfig:
    return StudyConfig.model_validate(load_yaml(path, what="badania strategii"))


@dataclass(frozen=True, slots=True)
class StudyInput:
    """Jeden bot do zbadania razem z danymi do końca okresu badawczego."""

    bot: BotConfig
    instrument: Instrument
    costs: CostModel
    daily: Sequence[Candle]
    hourly: Sequence[Candle]


@dataclass(frozen=True, slots=True)
class Performance:
    final_equity: float
    total_return: float
    sharpe: float
    max_drawdown: float

    @classmethod
    def of(cls, equity: Sequence[float], *, days_per_year: int = DAYS_PER_YEAR) -> Self:
        return cls(
            final_equity=equity[-1],
            total_return=equity[-1] / equity[0] - 1,
            sharpe=annualised_sharpe(returns_from_equity(equity), days_per_year=days_per_year),
            max_drawdown=max_drawdown(equity),
        )


@dataclass(frozen=True, slots=True)
class Variant:
    params: MomentumParams
    result: BacktestResult
    performance: Performance
    returns: FloatArray

    @property
    def mean_r(self) -> float | None:
        trades = self.result.trades
        return sum(float(t.r_multiple) for t in trades) / len(trades) if trades else None

    @property
    def exposed_days(self) -> float:
        """Ułamek dni z otwartą pozycją."""
        points = self.result.equity
        return sum(p.exposure > 0 for p in points) / len(points)

    @property
    def halted_at(self) -> datetime | None:
        """Kiedy bot przestał otwierać pozycje na stałe; w symulacji nikt go nie wznawia."""
        for event in self.result.kill_switch_events:
            if event.level is not KillSwitchLevel.NONE and event.expires_at is None:
                return event.occurred_at
        return None

    def compounded_return(self) -> float:
        """Wynik, gdyby każda transakcja angażowała cały kapitał. Orientacyjnie, bez ``risk``."""
        value = 1.0
        for trade in self.result.trades:
            value *= 1 + float(trade.net_return)
        still_open = self.result.open_trade
        if still_open is not None:
            last = self.result.equity[-1]
            invested = still_open.entry_price * still_open.quantity
            value *= 1 + float((last.exposure - invested - still_open.costs) / invested)
        return value - 1


@dataclass(frozen=True, slots=True)
class Check:
    name: str
    value: float | None
    threshold: str
    passed: bool


@dataclass(frozen=True, slots=True)
class InstrumentStudy:
    source: StudyInput
    base: Variant
    variants: tuple[Variant, ...]
    benchmark: Performance
    benchmark_equity: tuple[tuple[datetime, float], ...]
    dsr: float
    pbo: float
    r_interval: tuple[float, float] | None
    checks: tuple[Check, ...]
    data_fingerprint: str

    @property
    def passed(self) -> bool:
        return all(c.passed for c in self.checks)


def _buy_and_hold(
    source: StudyInput, capital: Decimal, points: Sequence[datetime]
) -> tuple[tuple[datetime, float], ...]:
    """Kupno za cały kapitał na otwarciu okresu i sprzedaż na końcu, z tymi samymi kosztami."""
    turnover = DailyTurnover(source.daily)
    entry = next(c for c in source.hourly if c.start >= points[0]).open
    adv = turnover.average(points[0])
    cost = source.costs.estimate(
        OrderSide.BUY, capital / entry, entry, liquidity=Liquidity.TAKER, adv_notional=adv
    )
    quantity = capital / entry / (1 + cost.total / cost.notional)
    closes = {c.end: c.close for c in source.daily}
    values = [(points[0], capital)]
    values += [(ts, quantity * closes[ts]) for ts in points[1:]]
    exit_cost = source.costs.estimate(
        OrderSide.SELL,
        quantity,
        closes[points[-1]],
        liquidity=Liquidity.TAKER,
        adv_notional=turnover.average(points[-1]),
    )
    values[-1] = (points[-1], values[-1][1] - exit_cost.total)
    return tuple((ts, float(v)) for ts, v in values)


def _fingerprint(*series: Sequence[Candle]) -> str:
    digest = hashlib.sha256()
    for candle in itertools.chain(*series):
        values = (candle.open, candle.high, candle.low, candle.close, candle.volume)
        numbers = "|".join(format(v.normalize(), "f") for v in values)
        digest.update(f"{candle.interval}|{candle.start.isoformat()}|{numbers}\n".encode())
    return digest.hexdigest()[:16]


def _refuse_frozen(source: StudyInput, config: StudyConfig) -> None:
    latest = max(c.end for c in itertools.chain(source.daily, source.hourly))
    if latest > config.research.end_ts:
        msg = (
            f"Dane {source.instrument.instrument_id} sięgają {latest.isoformat()}, a okres "
            f"badawczy kończy się {config.research.end}. Okres zamrożony jest nietykalny."
        )
        raise ConfigurationError(msg)


def _checks(
    config: StudyConfig,
    base: Variant,
    dsr: float,
    pbo: float,
    interval: tuple[float, float] | None,
) -> tuple[Check, ...]:
    limits = config.criteria
    trades = len(base.result.trades)
    return (
        Check("Deflated Sharpe Ratio", dsr, f"≥ {limits.min_dsr}", dsr >= limits.min_dsr),
        Check("PBO (przeuczenie)", pbo, f"< {limits.max_pbo}", pbo < limits.max_pbo),
        Check("Liczba transakcji", trades, f"≥ {limits.min_trades}", trades >= limits.min_trades),
        Check(
            "Średni wynik w R, dolna granica 95%",
            interval[0] if interval else None,
            "> 0",
            interval is not None and interval[0] > 0,
        ),
    )


def run_study(
    config: StudyConfig,
    source: StudyInput,
    policy: RiskPolicy,
    *,
    progress: Callable[[MomentumParams], None] = lambda _params: None,
) -> InstrumentStudy:
    # Silnik z pandas zajmuje około 190 MB, a z tego modułu korzysta też działający bot na akcje.
    from aurex_bots.quant_lab.backtest import BacktestSetup, run_backtest  # noqa: PLC0415

    strategy = TimeSeriesMomentum
    if (config.strategy, config.strategy_version) != (strategy.name, strategy.version):
        msg = (
            f"Badanie dotyczy {config.strategy} {config.strategy_version}, "
            f"a w kodzie jest {strategy.name} {strategy.version}"
        )
        raise ConfigurationError(msg)
    _refuse_frozen(source, config)
    setup = BacktestSetup(
        bot=source.bot.model_copy(update={"lifecycle": Lifecycle.BACKTEST}),
        instrument=source.instrument,
        policy=policy,
        costs=source.costs,
        capital=config.capital,
        trade_from=config.research.start_ts,
        trade_until=config.research.end_ts,
    )
    variants = []
    for params in config.variants():
        progress(params)
        result = run_backtest(
            setup, TimeSeriesMomentum(params), daily=source.daily, hourly=source.hourly
        )
        equity = [float(p.equity) for p in result.equity]
        variants.append(
            Variant(
                params=params,
                result=result,
                performance=Performance.of(equity),
                returns=returns_from_equity(equity),
            )
        )
    base = next(v for v in variants if v.params == config.base)
    dsr = deflated_sharpe(base.returns, [v.returns for v in variants])
    pbo = overfitting_probability([v.returns for v in variants], blocks=config.cscv_blocks)
    r_values = [float(t.r_multiple) for t in base.result.trades]
    interval = (
        bootstrap_mean_interval(
            r_values, samples=config.bootstrap_samples, seed=config.bootstrap_seed
        )
        if len(r_values) > 1
        else None
    )
    held = _buy_and_hold(source, config.capital, [p.ts for p in base.result.equity])
    return InstrumentStudy(
        source=source,
        base=base,
        variants=tuple(variants),
        benchmark=Performance.of([v for _, v in held]),
        benchmark_equity=held,
        dsr=dsr,
        pbo=pbo,
        r_interval=interval,
        checks=_checks(config, base, dsr, pbo, interval),
        data_fingerprint=_fingerprint(source.daily, source.hourly),
    )


__all__ = [
    "Check",
    "Criteria",
    "InstrumentStudy",
    "Performance",
    "Period",
    "StudyConfig",
    "StudyInput",
    "Variant",
    "load_study",
    "run_study",
]
