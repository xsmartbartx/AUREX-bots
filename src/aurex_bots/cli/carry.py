"""Komendy ``carry``: dane perpetuali i badanie zarobku na finansowaniu."""

from __future__ import annotations

import argparse
from collections.abc import Iterable
from datetime import datetime, timedelta
from decimal import Decimal

from aurex_bots.cli.context import Context
from aurex_bots.core import ConfigurationError, load_fee_schedule
from aurex_bots.integration.kraken.futures import read_funding_archive
from aurex_bots.market_data import MarketStore
from aurex_bots.processing import build_cost_model, load_cost_assumptions
from aurex_bots.quant_lab.carry import CarryHistory, CarryInstrument
from aurex_bots.quant_lab.carry_report import render_carry_report, write_carry_fills
from aurex_bots.quant_lab.carry_study import (
    CarryStudyConfig,
    LegPlan,
    load_carry_study,
    run_carry_study,
)
from aurex_bots.quant_lab.turnover import DailyTurnover
from aurex_bots.risk import load_policy

_HOUR = 3_600
_DAY = 86_400


def _warmup_start(config: CarryStudyConfig) -> datetime:
    """Początek danych: najdłuższe okno sygnału przed okresem badawczym."""
    return config.research.start_ts - timedelta(days=max(config.grid.window_days))


def cmd_carry_fetch(args: argparse.Namespace, ctx: Context) -> int:
    """Dane tylko do końca okresu badawczego; zamrożonych nie zapisuje ani nie pokazuje."""
    config = load_carry_study(args.study)
    until = config.research.end_ts
    with ctx.futures_factory() as kraken, MarketStore(args.db) as store:
        for leg in config.legs:
            if args.funding_archive is None:
                every = kraken.funding(leg.venue_symbol, leg.perpetual)
            else:
                every = read_funding_archive(args.funding_archive, leg.venue_symbol, leg.perpetual)
            rates = [r for r in every if r.start < until]
            store.upsert_funding(rates)
            first = f"{rates[0].start:%d.%m.%Y %H:%M}" if rates else "brak"
            ctx.echo(f"{leg.perpetual}: stawek finansowania {len(rates)}, od {first}")
            written = 0
            pages = kraken.candles(
                "mark",
                leg.venue_symbol,
                leg.perpetual,
                _HOUR,
                start=_warmup_start(config),
                end=until,
            )
            for page in pages:
                written += store.upsert_candles(page, source="kraken_futures_mark")
            ctx.echo(f"{leg.perpetual}: świec 1 h {written}")
    return 0


def _column(
    values: Iterable[tuple[datetime, Decimal]], first: datetime, hours: int
) -> list[Decimal | None]:
    column: list[Decimal | None] = [None] * hours
    for ts, value in values:
        index = (ts - first) // timedelta(hours=1)
        if 0 <= index < hours:
            column[index] = value
    return column


def _history(store: MarketStore, leg: LegPlan, config: CarryStudyConfig) -> CarryHistory:
    first, end = _warmup_start(config), config.research.end_ts
    hours = (end - first) // timedelta(hours=1)
    spot = store.candles(leg.spot, _HOUR, start=first, end=end)
    perpetual = store.candles(leg.perpetual, _HOUR, start=first, end=end)
    funding = store.funding_rates(leg.perpetual, end=end)
    for name, found in (("świec spot", spot), ("świec", perpetual), ("finansowania", funding)):
        if not found:
            msg = f"{leg.perpetual}: brak {name} w bazie; uruchom najpierw `carry fetch`"
            raise ConfigurationError(msg)
    return CarryHistory(
        first=first,
        spot_open=_column(((c.start, c.open) for c in spot), first, hours),
        spot_close=_column(((c.start, c.close) for c in spot), first, hours),
        perpetual_open=_column(((c.start, c.open) for c in perpetual), first, hours),
        perpetual_high=_column(((c.start, c.high) for c in perpetual), first, hours),
        perpetual_close=_column(((c.start, c.close) for c in perpetual), first, hours),
        funding=_column(((r.start, r.rate) for r in funding), first, hours),
        relative_funding=_column(((r.start, r.relative_rate) for r in funding), first, hours),
    )


def _instruments(args: argparse.Namespace, config: CarryStudyConfig) -> list[CarryInstrument]:
    spot_fees = load_fee_schedule(args.fees)
    futures_fees = load_fee_schedule(args.futures_fees)
    assumed = {
        a.instrument_id: build_cost_model(a, spot_fees)
        for a in load_cost_assumptions(args.assumptions)
    }
    found = []
    with MarketStore(args.db) as store:
        for leg in config.legs:
            if leg.spot not in assumed:
                msg = f"Brak założeń kosztowych dla {leg.spot}"
                raise ConfigurationError(msg)
            daily = store.candles(leg.spot, _DAY, end=config.research.end_ts)
            found.append(
                CarryInstrument(
                    spot=leg.spot,
                    perpetual=leg.perpetual,
                    lot=leg.lot,
                    spot_costs=assumed[leg.spot],
                    perpetual_costs=config.perpetual_costs.model(leg.perpetual, futures_fees),
                    turnover=DailyTurnover(daily),
                    history=_history(store, leg, config),
                )
            )
    return found


def cmd_carry_backtest(args: argparse.Namespace, ctx: Context) -> int:
    config = load_carry_study(args.study)
    policy = load_policy(args.policy)
    if config.max_drawdown_pct != policy.limits.bot_max_drawdown_pct:
        msg = "Limit obsunięcia w badaniu różni się od polityki ryzyka"
        raise ConfigurationError(msg)
    instruments = _instruments(args, config)
    study = run_carry_study(config, instruments)
    ctx.echo(f"{config.strategy}: {'przechodzi' if study.passed else 'nie przechodzi'}")
    for check in study.checks:
        mark = "OK" if check.passed else "NIE"
        ctx.echo(f"  {mark:<3} {check.name}: {check.value} (próg {check.threshold})")
    text = render_carry_report(
        study,
        instruments,
        exposure_limit_pct=policy.limits.max_instrument_exposure_pct,
        generated_at=ctx.clock.now(),
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(text, encoding="utf-8")
    ctx.echo(f"Raport: {args.out}")
    if args.fills is not None:
        with args.fills.open("w", encoding="utf-8", newline="") as out:
            ctx.echo(f"Zleceń w {args.fills}: {write_carry_fills(study, out)}")
    return 0


__all__ = ["cmd_carry_backtest", "cmd_carry_fetch"]
