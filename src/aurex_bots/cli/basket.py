"""Komendy ``basket``: skład koszyka i badanie strategii na wielu parach."""

from __future__ import annotations

import argparse
import json
import multiprocessing
from collections.abc import Iterable, Mapping
from concurrent.futures import ProcessPoolExecutor
from decimal import Decimal

from aurex_bots.cli.context import Context
from aurex_bots.core import (
    Candle,
    ConfigurationError,
    FeeSchedule,
    Instrument,
    InstrumentStatus,
    InstrumentType,
    Liquidity,
    load_fee_schedule,
)
from aurex_bots.core.types import split_instrument_id
from aurex_bots.integration.kraken.parsers import parse_asset_pairs
from aurex_bots.market_data import MarketStore
from aurex_bots.processing import build_cost_model, load_cost_assumptions
from aurex_bots.quant_lab.basket import BasketMarket, HourlyBars
from aurex_bots.quant_lab.basket_report import render_basket_report, write_trades
from aurex_bots.quant_lab.basket_study import (
    BasketStudyConfig,
    BasketVariant,
    conclude,
    load_basket_study,
    refuse_frozen,
    run_variant,
)
from aurex_bots.quant_lab.evaluation import StrategyPlan
from aurex_bots.quant_lab.universe import Baskets, monthly_baskets
from aurex_bots.risk import RiskPolicy, load_policy

_HOUR = 3_600
_DAY = 86_400


def daily_candles(store: MarketStore, config: BasketStudyConfig) -> dict[str, list[Candle]]:
    """Świece dzienne wszystkich par do końca okresu badawczego; dalszych nie czytamy."""
    until = config.research.end_ts
    return {
        instrument_id: candles
        for instrument_id in store.instruments(_DAY)
        if (candles := store.candles(instrument_id, _DAY, end=until))
    }


def baskets_for(config: BasketStudyConfig, daily: Mapping[str, list[Candle]]) -> Baskets:
    period = config.research
    return monthly_baskets(config.universe, daily, period.start, period.end)


def members_of(baskets: Baskets) -> list[str]:
    return sorted({i for basket in baskets.values() for i in basket})


def cmd_basket_members(args: argparse.Namespace, ctx: Context) -> int:
    config = load_basket_study(args.study)
    with MarketStore(args.db) as store:
        baskets = baskets_for(config, daily_candles(store, config))
    for month, basket in baskets.items():
        names = ", ".join(i.partition("/")[0] for i in basket) or "brak"
        ctx.echo(f"{month:%Y-%m} ({len(basket)}): {names}")
    members = members_of(baskets)
    ctx.echo(f"\nPar, które choć raz były w koszyku: {len(members)}")
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text("\n".join(members) + "\n", encoding="utf-8")
        ctx.echo(f"Lista: {args.out}")
    return 0


def smallest_step(values: Iterable[Decimal]) -> Decimal:
    """Najmniejszy krok, w którym mieszczą się wszystkie wartości."""
    places = max(-int(v.normalize().as_tuple().exponent) for v in values)
    return Decimal(1).scaleb(-max(places, 0))


def _withdrawn_instrument(instrument_id: str, candles: list[Candle], taker: Decimal) -> Instrument:
    """Reguły pary, której Kraken już nie podaje: krok ceny i ilości odczytany z historii."""
    symbol, venue = split_instrument_id(instrument_id)
    base, _, quote = symbol.partition("/")
    size = min(smallest_step(c.volume for c in candles), Decimal("0.01"))
    return Instrument(
        instrument_id=instrument_id,
        venue=venue,
        symbol=symbol,
        type=InstrumentType.SPOT,
        base_currency=base,
        quote_currency=quote,
        price_increment=smallest_step(c.close for c in candles),
        size_increment=size,
        min_quantity=size,
        min_notional=Decimal(5),
        taker_fee_rate=taker,
    )


def _market(
    args: argparse.Namespace, ctx: Context, config: BasketStudyConfig, fees: FeeSchedule
) -> BasketMarket:
    raw = json.loads(args.pairs.read_text(encoding="utf-8"), parse_float=Decimal)
    listed = {p.instrument.instrument_id: p.instrument for p in parse_asset_pairs(raw, fees=fees)}
    assumed = {
        a.instrument_id: build_cost_model(a, fees) for a in load_cost_assumptions(args.assumptions)
    }
    hourly = {}
    with MarketStore(args.db) as store:
        daily = daily_candles(store, config)
        baskets = baskets_for(config, daily)
        members = members_of(baskets)
        for instrument_id in members:
            columns = store.ohlc_columns(instrument_id, _HOUR, end=config.research.end_ts)
            if len(columns["start"]) == 0:
                msg = f"Brak świec 1 h dla {instrument_id}"
                raise ConfigurationError(msg)
            hourly[instrument_id] = HourlyBars.from_columns(
                columns["start"], *(columns[c] for c in ("open", "high", "low", "close"))
            )
    costs = {i: assumed.get(i) or config.costs.model(i, fees) for i in members}
    instruments = {}
    for instrument_id in members:
        if instrument_id in listed:
            # Dzisiejsza blokada pary nie mówi nic o tym, czy dało się nią handlować dawniej.
            instruments[instrument_id] = listed[instrument_id].model_copy(
                update={"status": InstrumentStatus.ACTIVE}
            )
        else:
            taker = costs[instrument_id].fee_rate(Liquidity.TAKER)
            instruments[instrument_id] = _withdrawn_instrument(
                instrument_id, daily[instrument_id], taker
            )
    ctx.echo(
        f"Par w koszyku: {len(members)}, w tym dziś nienotowanych: "
        f"{sum(i not in listed for i in members)}"
    )
    return BasketMarket(
        instruments=instruments,
        costs=costs,
        daily={i: daily[i] for i in members},
        hourly=hourly,
        baskets=baskets,
    )


#: Dane badania w procesach potomnych; dziedziczone przez ``fork``, bez kopiowania.
_shared: tuple[BasketStudyConfig, BasketMarket, RiskPolicy] | None = None


def _run_shared(task: tuple[int, int]) -> BasketVariant:
    if _shared is None:
        msg = "Proces nie dostał danych badania"
        raise RuntimeError(msg)
    config, market, policy = _shared
    plan = config.strategies[task[0]]
    return run_variant(config, market, policy, plan, plan.variants()[task[1]])


def _run_all(
    config: BasketStudyConfig,
    market: BasketMarket,
    policy: RiskPolicy,
    *,
    jobs: int,
    ctx: Context,
) -> dict[str, list[BasketVariant]]:
    global _shared  # noqa: PLW0603 - jedyna droga przekazania danych bez kopiowania
    _shared = (config, market, policy)
    tasks = [(s, v) for s, plan in enumerate(config.strategies) for v in range(_count(plan))]
    results: dict[str, list[BasketVariant]] = {plan.name: [] for plan in config.strategies}

    def collect(variants: Iterable[BasketVariant]) -> None:
        for (index, _), variant in zip(tasks, variants, strict=True):
            name = config.strategies[index].name
            results[name].append(variant)
            # Bez wyniku: liczby pokazuje dopiero raport, gdy policzone są wszystkie warianty.
            ctx.echo(f"  {name}: {variant.label}, transakcji {len(variant.result.trades)}")

    try:
        if jobs == 1:
            collect(map(_run_shared, tasks))
        else:
            fork = multiprocessing.get_context("fork")
            with ProcessPoolExecutor(jobs, mp_context=fork) as pool:
                collect(pool.map(_run_shared, tasks))
    finally:
        _shared = None
    return results


def _count(plan: StrategyPlan) -> int:
    return len(plan.variants())


def study_for(args: argparse.Namespace, market: InstrumentType) -> BasketStudyConfig:
    """Badanie z pliku, z ryzykiem diagnostycznym, jeśli podano je w komendzie."""
    config = load_basket_study(args.study)
    if config.market is not market:
        msg = f"To badanie dotyczy rynku {config.market}, a komenda {market}"
        raise ConfigurationError(msg)
    if args.diagnostic_risk_pct is not None:
        config = config.model_copy(update={"risk_per_trade_pct": args.diagnostic_risk_pct})
    return config


def cmd_basket_backtest(args: argparse.Namespace, ctx: Context) -> int:
    config = study_for(args, InstrumentType.SPOT)
    return run_study(args, ctx, config, _market(args, ctx, config, load_fee_schedule(args.fees)))


def run_study(
    args: argparse.Namespace, ctx: Context, config: BasketStudyConfig, market: BasketMarket
) -> int:
    """Liczy wszystkie warianty, ocenia i zapisuje raport."""
    policy = load_policy(args.policy)
    refuse_frozen(config, market)
    study = conclude(config, market, _run_all(config, market, policy, jobs=args.jobs, ctx=ctx))
    for item in study.strategies:
        ctx.echo(f"{item.plan.name}: {'przechodzi' if item.passed else 'nie przechodzi'}")
        for check in item.checks:
            mark = "OK" if check.passed else "NIE"
            ctx.echo(f"  {mark:<3} {check.name}: {check.value} (próg {check.threshold})")
    text = render_basket_report(
        study,
        market,
        policy,
        generated_at=ctx.clock.now(),
        diagnostic=args.diagnostic_risk_pct is not None,
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(text, encoding="utf-8")
    ctx.echo(f"Raport: {args.out}")
    if args.trades is not None:
        with args.trades.open("w", encoding="utf-8", newline="") as out:
            ctx.echo(f"Transakcji w {args.trades}: {write_trades(study, out)}")
    return 0


__all__ = [
    "baskets_for",
    "cmd_basket_backtest",
    "cmd_basket_members",
    "daily_candles",
    "members_of",
    "run_study",
    "smallest_step",
    "study_for",
]
