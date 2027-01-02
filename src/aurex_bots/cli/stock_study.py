"""Komenda ``stocks backtest``: wszystkie warianty z karty, ocena i raport."""

from __future__ import annotations

import argparse
import multiprocessing
from collections.abc import Iterable
from concurrent.futures import ProcessPoolExecutor

from aurex_bots.cli.context import Context
from aurex_bots.cli.stock_history import load_panel
from aurex_bots.core import load_fee_schedule
from aurex_bots.market_data.stock_store import StockStore
from aurex_bots.quant_lab.stock_report import render_stock_report, write_stock_trades
from aurex_bots.quant_lab.stock_study import (
    StockStudyConfig,
    StockVariant,
    conclude,
    load_stock_study,
    run_variant,
    stock_market,
)
from aurex_bots.quant_lab.stocks import StockMarket
from aurex_bots.risk import RiskPolicy, load_policy

#: Dane badania w procesach potomnych; dziedziczone przez ``fork``, bez kopiowania.
_shared: tuple[StockStudyConfig, StockMarket, RiskPolicy] | None = None


def _run_shared(task: tuple[int, int]) -> StockVariant:
    if _shared is None:
        msg = "Proces nie dostał danych badania"
        raise RuntimeError(msg)
    config, market, policy = _shared
    plan = config.strategies[task[0]]
    return run_variant(config, market, policy, plan, plan.variants()[task[1]])


def run_all(
    config: StockStudyConfig, market: StockMarket, policy: RiskPolicy, *, jobs: int, ctx: Context
) -> dict[str, list[StockVariant]]:
    global _shared  # noqa: PLW0603 - jedyna droga przekazania danych bez kopiowania
    _shared = (config, market, policy)
    tasks = [(s, v) for s, p in enumerate(config.strategies) for v in range(len(p.variants()))]
    results: dict[str, list[StockVariant]] = {plan.name: [] for plan in config.strategies}

    def collect(variants: Iterable[StockVariant]) -> None:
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


def cmd_stocks_backtest(args: argparse.Namespace, ctx: Context) -> int:
    config, policy = load_stock_study(args.study), load_policy(args.policy)
    # Rejestr prób może próg tylko podnieść, nigdy obniżyć poniżej karty.
    trials = max(config.earlier_trials, args.earlier_trials)
    config = config.model_copy(update={"earlier_trials": trials})
    diagnostic = args.diagnostic_risk_pct is not None
    if diagnostic:
        config = config.model_copy(update={"risk_per_trade_pct": args.diagnostic_risk_pct})
    with StockStore(args.history, read_only=True) as store:
        panel, notes = load_panel(config, store)
        unlisted = {a.symbol for a in store.assets() if not a.active}
    for line in config.describe_gaps(notes.gaps):
        ctx.echo(line)
    market = stock_market(config, panel, load_fee_schedule(args.fees))
    ctx.echo(f"Spółek: {len(panel.symbols)}, sesji: {len(panel.days)}")
    study = conclude(config, market, run_all(config, market, policy, jobs=args.jobs, ctx=ctx))
    for item in study.strategies:
        ctx.echo(f"{item.plan.name}: {'przechodzi' if item.passed else 'nie przechodzi'}")
        for check in item.checks:
            mark = "OK" if check.passed else "NIE"
            ctx.echo(f"  {mark:<3} {check.name}: {check.value} (próg {check.threshold})")
    text = render_stock_report(
        study,
        market,
        policy,
        notes,
        unlisted=unlisted,
        generated_at=ctx.clock.now(),
        diagnostic=diagnostic,
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(text, encoding="utf-8")
    ctx.echo(f"Raport: {args.out}")
    if args.trades is not None:
        with args.trades.open("w", encoding="utf-8", newline="") as out:
            ctx.echo(f"Transakcji w {args.trades}: {write_stock_trades(study, out)}")
    return 0


__all__ = ["cmd_stocks_backtest", "run_all"]
