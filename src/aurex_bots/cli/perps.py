"""Komendy ``perps``: dane kontraktów perpetual i badanie strategii w obie strony."""

from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from aurex_bots.cli.basket import (
    baskets_for,
    daily_candles,
    members_of,
    run_study,
    smallest_step,
    study_for,
)
from aurex_bots.cli.context import Context
from aurex_bots.core import (
    Candle,
    ConfigurationError,
    Instrument,
    InstrumentType,
    Liquidity,
    load_fee_schedule,
)
from aurex_bots.core.types import split_instrument_id
from aurex_bots.integration.kraken import KrakenFuturesClient
from aurex_bots.integration.kraken.futures import (
    CandleKind,
    funding_archive_symbols,
    parse_futures_instruments,
    perpetual_id,
    read_funding_archive,
)
from aurex_bots.market_data import MarketStore
from aurex_bots.market_data.candles import resample
from aurex_bots.processing import build_cost_model, load_cost_assumptions
from aurex_bots.quant_lab.basket import BasketMarket, HourlyBars, HourlyFunding
from aurex_bots.quant_lab.basket_study import BasketStudyConfig, load_basket_study

_HOUR = 3_600
_DAY = 86_400
_KINDS: tuple[CandleKind, CandleKind] = ("mark", "trade")
#: Pierwszy kontrakt ``PF_`` ruszył 22.03.2022.
_FIRST_CONTRACTS = datetime(2022, 3, 1, tzinfo=UTC)


def cmd_perps_instruments(args: argparse.Namespace, ctx: Context) -> int:
    with ctx.futures_factory() as kraken:
        raw = kraken.instruments()
    count = len(parse_futures_instruments(raw, Decimal(0)))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(raw, default=str, indent=1), encoding="utf-8")
    ctx.echo(f"Zapisano listę kontraktów do {args.out}, w tym perpetuali {count}")
    return 0


def merge_mark_and_trades(mark: Sequence[Candle], trades: Sequence[Candle]) -> list[Candle]:
    """Ceny ze świec rozliczeniowych, obrót ze świec transakcji; bez transakcji obrót to zero."""
    volumes = {c.start: c.volume for c in trades}
    return [c.model_copy(update={"volume": volumes.get(c.start, Decimal(0))}) for c in mark]


def _resume_from(store: MarketStore, instrument_id: str, interval_s: int) -> datetime:
    """Przerwane pobieranie zaczyna od ostatniej zapisanej świecy."""
    known = store.candle_range(instrument_id, interval_s)
    return known[1] if known else _FIRST_CONTRACTS


def _fetch_hours(
    kraken: KrakenFuturesClient, store: MarketStore, symbol: str, *, until: datetime
) -> int:
    instrument_id = perpetual_id(symbol)
    start = _resume_from(store, instrument_id, _HOUR)
    if start + timedelta(hours=1) >= until:
        return 0
    mark, trades = (
        [
            candle
            for page in kraken.candles(kind, symbol, instrument_id, _HOUR, start=start, end=until)
            for candle in page
        ]
        for kind in _KINDS
    )
    return store.upsert_candles(merge_mark_and_trades(mark, trades), source="kraken_futures")


def cmd_perps_fetch(args: argparse.Namespace, ctx: Context) -> int:
    """Obrót dzienny wszystkich kontraktów, potem godziny i finansowanie tych z koszyka.

    Dane tylko do końca okresu badawczego; zamrożonych nie zapisuje ani nie pokazuje.
    """
    config = load_basket_study(args.study)
    until = config.research.end_ts
    symbols = {perpetual_id(s): s for s in funding_archive_symbols(args.funding_archive)}
    with ctx.futures_factory() as kraken, MarketStore(args.db) as store:
        for instrument_id, symbol in symbols.items():
            if instrument_id.partition("/")[0] in config.universe.excluded:
                continue
            start = _resume_from(store, instrument_id, _DAY)
            if start + timedelta(days=1) >= until:
                continue
            for page in kraken.candles(
                "trade", symbol, instrument_id, _DAY, start=start, end=until
            ):
                store.upsert_candles(page, source="kraken_futures_trade")
        daily = daily_candles(store, config)
        members = members_of(baskets_for(config, daily))
        ctx.echo(f"Kontraktów z obrotem: {len(daily)}, w koszyku choć raz: {len(members)}")
        for instrument_id in members:
            symbol = symbols[instrument_id]
            hours = _fetch_hours(kraken, store, symbol, until=until)
            every = read_funding_archive(args.funding_archive, symbol, instrument_id)
            rates = store.upsert_funding([r for r in every if r.start < until])
            ctx.echo(f"{instrument_id}: świec 1 h {hours}, stawek finansowania {rates}")
    return 0


def _withdrawn(instrument_id: str, trades: Sequence[Candle], taker: Decimal) -> Instrument:
    """Kontrakt, którego Kraken już nie podaje: krok ceny z historii, krok ilości 1 sztuka."""
    symbol, venue = split_instrument_id(instrument_id)
    return Instrument(
        instrument_id=instrument_id,
        venue=venue,
        symbol=symbol,
        type=InstrumentType.PERPETUAL,
        base_currency=symbol.partition("/")[0],
        quote_currency="USD",
        price_increment=smallest_step(c.close for c in trades),
        size_increment=Decimal(1),
        min_quantity=Decimal(1),
        taker_fee_rate=taker,
    )


def _market(args: argparse.Namespace, ctx: Context, config: BasketStudyConfig) -> BasketMarket:
    fees = load_fee_schedule(args.fees)
    assumed = {
        a.instrument_id: build_cost_model(a, fees) for a in load_cost_assumptions(args.assumptions)
    }
    raw = json.loads(args.instruments.read_text(encoding="utf-8"), parse_float=Decimal)
    listed = parse_futures_instruments(raw, Decimal(0))
    until = config.research.end_ts
    instruments, costs, daily, hourly, funding = {}, {}, {}, {}, {}
    with MarketStore(args.db) as store:
        turnover = daily_candles(store, config)
        baskets = baskets_for(config, turnover)
        members = members_of(baskets)
        for name in members:
            costs[name] = assumed.get(name) or config.costs.model(name, fees, config.market)
            taker = costs[name].fee_rate(Liquidity.TAKER)
            instruments[name] = (
                listed[name].model_copy(update={"taker_fee_rate": taker})
                if name in listed
                else _withdrawn(name, turnover[name], taker)
            )
            candles = store.candles(name, _HOUR, end=until)
            rates = store.funding_rates(name, end=until)
            if not candles or not rates:
                msg = f"{name}: brak świec 1 h albo finansowania; uruchom `perps fetch`"
                raise ConfigurationError(msg)
            daily[name] = resample(candles, _DAY)
            hourly[name] = HourlyBars.from_candles(candles)
            funding[name] = HourlyFunding.from_rates(rates)
    gone = sum(i not in listed for i in members)
    ctx.echo(f"Kontraktów w koszyku: {len(members)}, w tym dziś nienotowanych: {gone}")
    return BasketMarket(
        instruments=instruments,
        costs=costs,
        daily=daily,
        hourly=hourly,
        baskets=baskets,
        funding=funding,
    )


def cmd_perps_backtest(args: argparse.Namespace, ctx: Context) -> int:
    config = study_for(args, InstrumentType.PERPETUAL)
    return run_study(args, ctx, config, _market(args, ctx, config))


__all__ = [
    "cmd_perps_backtest",
    "cmd_perps_fetch",
    "cmd_perps_instruments",
    "merge_mark_and_trades",
]
