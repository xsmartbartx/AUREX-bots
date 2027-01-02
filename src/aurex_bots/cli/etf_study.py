"""Komendy ``stocks industries`` i ``stocks industries-backtest``: etap 1 badania branż.

Dane to dwa pliki z biblioteki Kennetha Frencha, pobrane ręcznie. Dzień, na którym kończy się
czytanie, pochodzi z pliku badania i nie da się go zmienić z komendy.
"""

from __future__ import annotations

import argparse
import itertools
from datetime import timedelta
from pathlib import Path

import numpy as np

from aurex_bots.cli.context import Context
from aurex_bots.cli.stock_study import run_all
from aurex_bots.core import ConfigurationError, load_fee_schedule
from aurex_bots.market_data.french import read_daily_returns
from aurex_bots.quant_lab.etf_report import render_long_report
from aurex_bots.quant_lab.etf_study import (
    IndustryHistory,
    IndustryStage,
    assess_long,
    background_years,
    industry_market,
    load_etf_study,
    stage_policy,
)
from aurex_bots.risk import load_policy

#: Pierwsza tabela pliku branż. Druga, z równymi wagami, ma w tytule „Equal Weighted”.
_INDUSTRIES = "Average Value Weighted Returns -- Daily"
#: Plik czynników nie ma tytułu, tylko nagłówek kolumn.
_FACTORS = "Mkt-RF"


def load_industries(stage: IndustryStage, folder: Path) -> IndustryHistory:
    """Dane do ostatniego dnia okresu oceny; oba pliki muszą mieć te same sesje."""
    last = stage.research.end - timedelta(days=1)
    industries = read_daily_returns(folder / stage.industries_file, title=_INDUSTRIES, last=last)
    factors = read_daily_returns(folder / stage.factors_file, title=_FACTORS, last=last)
    if industries.days != factors.days or industries.days[0] != stage.history_start:
        msg = f"Pliki mają różne sesje albo nie zaczynają się {stage.history_start}"
        raise ConfigurationError(msg)
    risk_free = factors.column("RF")
    market = factors.column("Mkt-RF") + risk_free
    if np.isnan(market).any():
        msg = "Rynek i stopa wolna od ryzyka muszą mieć wartość w każdej sesji"
        raise ConfigurationError(msg)
    return IndustryHistory(industries.days, industries.names, industries.values, market, risk_free)


def cmd_industries(args: argparse.Namespace, ctx: Context) -> int:
    """Kontrola danych przed wynikiem: daty, braki i kolumny, bez zwrotów."""
    stage = load_etf_study(args.study).stage1
    history = load_industries(stage, args.data)
    days, missing = history.days, np.isnan(history.returns)
    ctx.echo(f"Sesji: {len(days)}, od {days[0]} do {days[-1]}. Dalej nie czytałem.")
    ctx.echo(f"Branż: {len(history.names)}: {', '.join(history.names)}")
    gaps = sorted(((b - a).days, a, b) for a, b in itertools.pairwise(days))[-3:]
    ctx.echo("Najdłuższe przerwy: " + ", ".join(f"{a} do {b} ({n} dni)" for n, a, b in gaps[::-1]))
    assessed = len(days[history.rows(stage.research)])
    ctx.echo(f"Niedziel: {sum(d.weekday() == 6 for d in days)}, sesji w okresie oceny: {assessed}")
    for column, name in enumerate(history.names):
        if missing[:, column].any():
            known = np.flatnonzero(~missing[:, column])
            inside = int(missing[known[0] : known[-1] + 1, column].sum())
            ctx.echo(
                f"  {name}: od {days[known[0]]} do {days[known[-1]]}, braków w środku {inside}"
            )
    return 0


def cmd_industries_backtest(args: argparse.Namespace, ctx: Context) -> int:
    stage, policy = load_etf_study(args.study).stage1, load_policy(args.policy)
    fees = load_fee_schedule(args.fees)
    history = load_industries(stage, args.data)
    market = industry_market(stage, history, fees)
    relaxed = stage_policy(stage, policy)
    ctx.echo(f"Branż: {len(history.names)}, sesji: {len(history.days)}")
    results = run_all(stage, market, relaxed, jobs=args.jobs, ctx=ctx)
    study = assess_long(
        stage,
        history,
        market,
        policy,
        results,
        background=background_years(stage, history, policy, fees),
    )
    ctx.echo(f"Etap 1 {'przechodzi' if study.study.passed else 'nie przechodzi'}")
    for check in study.study.checks:
        ctx.echo(
            f"  {'OK' if check.passed else 'NIE':<3} {check.name}: {check.value} "
            f"(próg {check.threshold})"
        )
    gaps = int(np.isnan(history.returns[history.rows(stage.research)]).sum())
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(
        render_long_report(study, policy, gaps=gaps, generated_at=ctx.clock.now()),
        encoding="utf-8",
    )
    ctx.echo(f"Raport: {args.out}")
    return 0


__all__ = ["cmd_industries", "cmd_industries_backtest", "load_industries"]
