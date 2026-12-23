"""Badanie kilku strategii na wspólnym koszyku par, według kart zapisanych przed wynikiem.

Ocenę opisuje moduł :mod:`evaluation`. Okres zamrożony jest dla tego modułu niedostępny.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import ClassVar

from pydantic import Field

from aurex_bots.core import (
    BotConfig,
    ConfigurationError,
    FeeSchedule,
    InstrumentType,
    Lifecycle,
    Liquidity,
    OrderSide,
)
from aurex_bots.core.config import load_yaml
from aurex_bots.core.models import BotRiskConfig, DomainModel
from aurex_bots.core.money import HUNDRED
from aurex_bots.core.types import (
    NonNegativeAmount,
    Percent,
    PositiveAmount,
    split_instrument_id,
)
from aurex_bots.processing import CostModel, SlippageModel
from aurex_bots.quant_lab.basket import (
    BasketMarket,
    BasketResult,
    ExecutionRules,
    run_basket_backtest,
)
from aurex_bots.quant_lab.evaluation import (
    Benchmark,
    PlanStudy,
    Registered,
    StrategyPlan,
    StudySettings,
    StudyVariant,
    assess_all,
)
from aurex_bots.quant_lab.metrics import (
    returns_from_equity,
)
from aurex_bots.quant_lab.study import Performance
from aurex_bots.quant_lab.turnover import DailyTurnover
from aurex_bots.quant_lab.universe import UniverseRules
from aurex_bots.risk import RiskPolicy
from aurex_bots.strategies import (
    DonchianLongShort,
    DonchianParams,
    DonchianTrend,
    RangeReversion,
    ReversionLongShort,
    ReversionParams,
    SqueezeBreakout,
    SqueezeParams,
)
from aurex_bots.strategy_runtime.basket import BasketSettings


class BasketPlan(StrategyPlan):
    registry: ClassVar[Mapping[str, Registered]] = {
        DonchianTrend.name: Registered(DonchianParams, DonchianTrend, DonchianTrend.version),
        SqueezeBreakout.name: Registered(SqueezeParams, SqueezeBreakout, SqueezeBreakout.version),
        RangeReversion.name: Registered(ReversionParams, RangeReversion, RangeReversion.version),
        DonchianLongShort.name: Registered(
            DonchianParams, DonchianLongShort, DonchianLongShort.version
        ),
        ReversionLongShort.name: Registered(
            ReversionParams, ReversionLongShort, ReversionLongShort.version
        ),
    }


class ExecutionConfig(DomainModel):
    entry_limit_pct: NonNegativeAmount
    stop_extra_bps: NonNegativeAmount
    delisted_after_days: int = Field(ge=1)
    delisted_haircut_pct: Percent
    trim_above: PositiveAmount

    def rules(self) -> ExecutionRules:
        return ExecutionRules(
            host=BasketSettings(entry_limit_pct=self.entry_limit_pct, trim_above=self.trim_above),
            stop_extra_bps=self.stop_extra_bps,
            delisted_after_days=self.delisted_after_days,
            delisted_haircut_pct=self.delisted_haircut_pct,
        )


class DefaultCosts(DomainModel):
    """Założenia dla par bez własnego wpisu w pliku kosztów."""

    half_spread_bps: NonNegativeAmount
    slippage: SlippageModel
    latency_ms: int = Field(ge=0)
    source: str = Field(min_length=1)

    def model(
        self,
        instrument_id: str,
        fees: FeeSchedule,
        market: InstrumentType = InstrumentType.SPOT,
    ) -> CostModel:
        return CostModel(
            instrument_id=instrument_id,
            instrument_type=market,
            fees=fees,
            volume_30d=Decimal(0),
            half_spread_bps=self.half_spread_bps,
            slippage=self.slippage,
            latency_ms=self.latency_ms,
            funding_rate_per_8h=Decimal(0),
        )


class BasketStudyConfig(StudySettings):
    market: InstrumentType = InstrumentType.SPOT
    universe: UniverseRules
    execution: ExecutionConfig
    costs: DefaultCosts
    strategies: tuple[BasketPlan, ...] = Field(min_length=1)


def load_basket_study(path: Path) -> BasketStudyConfig:
    return BasketStudyConfig.model_validate(load_yaml(path, what="badania na koszyku"))


type BasketVariant = StudyVariant[BasketResult]
type StrategyStudy = PlanStudy[BasketResult]


@dataclass(frozen=True, slots=True)
class BasketStudy:
    config: BasketStudyConfig
    strategies: tuple[StrategyStudy, ...]
    benchmarks: tuple[Benchmark, ...]
    #: PBO, gdyby wybierać najlepszy wariant spośród wszystkich strategii naraz.
    overall_pbo: float
    days: tuple[datetime, ...]
    data_fingerprint: str


def _bot(config: BasketStudyConfig, plan: StrategyPlan, instrument_ids: Iterable[str]) -> BotConfig:
    """Bot badania: jeden kapitał na cały koszyk, limity strat równe polityce."""
    symbols, venues = zip(*(split_instrument_id(i) for i in sorted(instrument_ids)), strict=True)
    if len(set(venues)) != 1:
        msg = "Koszyk musi pochodzić z jednej giełdy"
        raise ConfigurationError(msg)
    return BotConfig(
        bot_id=plan.name.replace("_", "-") + "-basket",
        strategy=plan.name,
        strategy_version=plan.version,
        lifecycle=Lifecycle.BACKTEST,
        venue=venues[0],
        account="sub-basket-study",
        instruments=symbols,
        risk=BotRiskConfig(
            risk_per_trade_pct=config.risk_per_trade_pct,
            daily_loss_limit_pct=Decimal(2),
            max_drawdown_pct=Decimal(10),
            max_effective_leverage=Decimal(2),
            max_orders_per_minute=10,
        ),
    )


def _basket_policy(policy: RiskPolicy, instrument_ids: Iterable[str]) -> RiskPolicy:
    """Cały koszyk to jedna grupa skorelowana: limit ekspozycji dotyczy sumy pozycji."""
    return policy.model_copy(update={"correlation_groups": {"basket": tuple(instrument_ids)}})


def run_variant(
    config: BasketStudyConfig,
    market: BasketMarket,
    policy: RiskPolicy,
    plan: StrategyPlan,
    params: DomainModel,
) -> BasketVariant:
    make = plan.registry[plan.name].make
    result = run_basket_backtest(
        market,
        bot=_bot(config, plan, market.instruments),
        policy=_basket_policy(policy, market.instruments),
        rules=config.execution.rules(),
        capital=config.capital,
        trade_from=config.research.start,
        trade_until=config.research.end,
        new_strategy=lambda: make(params),
    )
    equity = [float(p.equity) for p in result.equity]
    return StudyVariant(
        label=plan.label(params),
        result=result,
        performance=Performance.of(equity),
        returns=returns_from_equity(equity),
    )


def refuse_frozen(config: BasketStudyConfig, market: BasketMarket) -> None:
    limit = config.research.end_ts
    for instrument_id in market.instruments:
        ends = [market.daily[instrument_id][-1].end, market.hourly[instrument_id].end]
        if instrument_id in market.funding:
            ends.append(market.funding[instrument_id].end)
        latest = max(ends)
        if latest > limit:
            msg = (
                f"Dane {instrument_id} sięgają {latest.isoformat()}, a okres badawczy kończy się "
                f"{config.research.end}. Okres zamrożony jest nietykalny."
            )
            raise ConfigurationError(msg)


def _hold(
    config: BasketStudyConfig,
    market: BasketMarket,
    days: Sequence[datetime],
    targets: Mapping[date, tuple[str, ...]],
) -> tuple[float, ...]:
    """Cały kapitał w równych częściach w parach z ``targets``, wymiana pierwszego dnia miesiąca.

    Wykonanie po cenie zamknięcia z chwili wymiany, z pełnym kosztem taker od każdej zmiany.
    Instrument wycofany z giełdy schodzi po ostatniej cenie z tym samym potrąceniem co u bota.
    """
    haircut = config.execution.delisted_haircut_pct / HUNDRED
    closes = {i: {c.end: c.close for c in market.daily[i]} for i in market.instruments}
    turnover = {i: DailyTurnover(market.daily[i]) for i in market.instruments}
    cash, held, prices = config.capital, dict[str, Decimal](), dict[str, Decimal]()
    values = []
    for index, day in enumerate(days):
        for instrument_id in market.instruments:
            prices[instrument_id] = closes[instrument_id].get(
                day, prices.get(instrument_id, Decimal(0))
            )
        value = cash + sum((q * prices[i] for i, q in held.items()), start=Decimal(0))
        month = day.date().replace(day=1)
        if index < len(days) - 1 and (index == 0 or day.day == 1) and targets.get(month):
            basket = targets[month]
            # Zapas na koszty wymiany: pozycje liczone od 98% wartości, reszta w gotówce.
            share = value * Decimal("0.98") / len(basket)
            wanted = {i: share / prices[i] for i in basket}
            for instrument_id in sorted({*held, *wanted}):
                change = wanted.get(instrument_id, Decimal(0)) - held.get(instrument_id, Decimal(0))
                if change == 0:
                    continue
                adv_notional = turnover[instrument_id].average(day)
                if adv_notional == 0:
                    cash -= change * prices[instrument_id] * (1 - haircut)
                    continue
                cost = market.costs[instrument_id].estimate(
                    OrderSide.BUY if change > 0 else OrderSide.SELL,
                    abs(change),
                    prices[instrument_id],
                    liquidity=Liquidity.TAKER,
                    adv_notional=adv_notional,
                )
                cash -= change * prices[instrument_id] + cost.total
            held = wanted
            value = cash + sum((q * prices[i] for i, q in held.items()), start=Decimal(0))
        values.append(float(value))
    return tuple(values)


def _benchmarks(
    config: BasketStudyConfig, market: BasketMarket, days: Sequence[datetime]
) -> tuple[Benchmark, ...]:
    bitcoin = next((i for i in market.instruments if i.startswith("BTC/")), None)
    note = " (bez finansowania)" if config.market is InstrumentType.PERPETUAL else ""
    found = []
    if bitcoin is not None:
        first = {days[0].date().replace(day=1): (bitcoin,)}
        found.append((f"Trzymanie BTC{note}", _hold(config, market, days, first)))
    found.append((f"Trzymanie koszyka{note}", _hold(config, market, days, market.baskets)))
    return tuple(Benchmark(name, Performance.of(equity), equity) for name, equity in found)


def fingerprint(market: BasketMarket) -> str:
    """Skrót danych i składu koszyka, żeby dało się sprawdzić, że badanie użyło tych samych."""
    digest = hashlib.sha256()
    for instrument_id in sorted(market.instruments):
        digest.update(instrument_id.encode())
        for c in market.daily[instrument_id]:
            numbers = "|".join(
                str(v.normalize()) for v in (c.open, c.high, c.low, c.close, c.volume)
            )
            digest.update(f"{c.start.isoformat()}|{numbers}\n".encode())
        bars = market.hourly[instrument_id]
        digest.update(bars.first.isoformat().encode())
        for column in (bars.open, bars.high, bars.low, bars.close):
            digest.update(column.tobytes())
        if instrument_id in market.funding:
            funding = market.funding[instrument_id]
            digest.update(funding.first.isoformat().encode())
            digest.update(funding.rate.tobytes())
    for month, basket in sorted(market.baskets.items()):
        digest.update(f"{month}|{'|'.join(basket)}\n".encode())
    return digest.hexdigest()[:16]


def conclude(
    config: BasketStudyConfig,
    market: BasketMarket,
    results: Mapping[str, Sequence[BasketVariant]],
) -> BasketStudy:
    """Ocena wszystkich strategii, gdy policzone są wszystkie warianty każdej z nich."""
    studies, overall_pbo = assess_all(config, results)
    days = tuple(p.ts for p in studies[0].base.result.equity)
    return BasketStudy(
        config=config,
        strategies=studies,
        benchmarks=_benchmarks(config, market, days),
        overall_pbo=overall_pbo,
        days=days,
        data_fingerprint=fingerprint(market),
    )


__all__ = [
    "BasketPlan",
    "BasketStudy",
    "BasketStudyConfig",
    "BasketVariant",
    "DefaultCosts",
    "StrategyStudy",
    "conclude",
    "fingerprint",
    "load_basket_study",
    "refuse_frozen",
    "run_variant",
]
