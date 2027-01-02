"""Komendy ``aurex-bots``: dane, historia, koszty, backtest, boty na niby i dziennik.

Zlecenia trafiają wyłącznie na giełdę na niby albo na konto paper w Alpace.
"""

from __future__ import annotations

import argparse
import asyncio
import json
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from aurex_bots.cli.alert_setup import cmd_alerts_setup
from aurex_bots.cli.context import Context
from aurex_bots.cli.live import LEVELS, cmd_backup, cmd_halt, cmd_paper_run, cmd_watchdog_run
from aurex_bots.cli.observe import cmd_alerts_chats, cmd_alerts_test, metrics_address
from aurex_bots.cli.stocks import (
    cmd_stocks_keys,
    cmd_stocks_kill,
    cmd_stocks_resume,
    cmd_stocks_status,
    cmd_stocks_unlock,
    key_hint,
)
from aurex_bots.core import (
    AurexBotsError,
    ConfigurationError,
    Liquidity,
    OrderSide,
    Quote,
    ensure_utc,
    load_fee_schedule,
)
from aurex_bots.integration.kraken import (
    KrakenApiError,
    Subscription,
    instrument_id_for,
)
from aurex_bots.integration.kraken.parsers import (
    OHLC_INTERVALS,
    parse_asset_pairs,
)
from aurex_bots.integration.kraken.symbols import normalize_asset
from aurex_bots.integration.kraken.ws import Connected, Disconnected
from aurex_bots.integration.kraken.ws_messages import (
    Heartbeat,
    SubscriptionResult,
    TickerEvent,
)
from aurex_bots.ledger import Ledger, LedgerError, build_daily_report, export_fills
from aurex_bots.market_data import (
    FreshnessMonitor,
    MarketStore,
    QualityThresholds,
    backfill_trades,
    build_report,
    import_ohlcvt,
)
from aurex_bots.market_data.ohlcvt import OhlcvtEntry, list_entries
from aurex_bots.processing import (
    build_cost_model,
    calibrate_half_spread_bps,
    load_cost_assumptions,
)
from aurex_bots.risk import load_bot_config, load_policy

DEFAULT_DB = Path("data/market.duckdb")
DEFAULT_PAIRS = Path("data/kraken/asset_pairs.json")
DEFAULT_CONTRACTS = Path("data/kraken/futures_instruments.json")
DEFAULT_FEES = Path("config/fees/kraken-spot.yaml")
DEFAULT_ASSUMPTIONS = Path("config/costs/kraken-spot.example.yaml")
#: Poza repozytorium, żeby klucze nie trafiły do niego nawet przez pomyłkę.
DEFAULT_KEYS = Path.home() / ".config" / "aurex-bots"
DEFAULT_STOCKS_BOT = Path("config/bots/stocks-paper-01.yaml")
DEFAULT_STOCKS_STUDY = Path("config/research/stocks-2026-12.yaml")
#: Domyślne mapowanie nazw plików OHLCVT Krakena na instrumenty AUREX.
DEFAULT_OHLCVT_PAIRS = {"XBTUSD": "BTC/USD.KRAKEN", "ETHUSD": "ETH/USD.KRAKEN"}


# --- pomocnicze -------------------------------------------------------------------------


def instrument_arg(value: str) -> str:
    """``BTC/USD`` albo ``BTC/USD.KRAKEN`` → ``BTC/USD.KRAKEN``."""
    text = value.strip().upper()
    return text if text.endswith(".KRAKEN") else instrument_id_for(text)


def utc_arg(value: str) -> datetime:
    """Data ``2026-10-01`` albo czas ISO; bez strefy oznacza UTC."""
    parsed = datetime.fromisoformat(value)
    return ensure_utc(parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC))


def _json_default(value: object) -> str:
    if isinstance(value, Decimal):
        return str(value)
    raise TypeError(type(value).__name__)


# --- kraken -------------------------------------------------------------------------------


def cmd_instruments(args: argparse.Namespace, ctx: Context) -> int:
    params = {"pair": args.pairs} if args.pairs else None
    with ctx.rest_factory() as kraken:
        raw = kraken.public("AssetPairs", params)
    pairs = parse_asset_pairs(raw, fees=load_fee_schedule(args.fees))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(raw, default=_json_default, indent=1), encoding="utf-8")
    ctx.echo(f"{'instrument':<20} {'altname':<10} {'tick':>10} {'min qty':>12} {'taker':>7} status")
    for pair in pairs:
        inst = pair.instrument
        ctx.echo(
            f"{inst.instrument_id:<20} {pair.altname:<10} {inst.price_increment!s:>10} "
            f"{inst.min_quantity!s:>12} {inst.taker_fee_rate * 100:>6}% {pair.raw_status}"
        )
    ctx.echo(f"\nZapisano {len(pairs)} par do {args.out}")
    return 0


async def _collect_quotes(
    ctx: Context, instrument_id: str, seconds: float, on_event: Callable[[Any], None]
) -> list[Quote]:
    symbol = instrument_id.removesuffix(".KRAKEN")
    client = ctx.ws_factory([Subscription("ticker", (symbol,), {"event_trigger": "bbo"})])
    quotes: list[Quote] = []
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    events = client.events()
    try:
        while (remaining := deadline - loop.time()) > 0:
            try:
                event = await asyncio.wait_for(anext(events), timeout=remaining)
            except (TimeoutError, StopAsyncIteration):
                break
            if isinstance(event, SubscriptionResult) and not event.success:
                raise KrakenApiError([event.error or f"odmowa subskrypcji {symbol}"])
            on_event(event)
            if isinstance(event, TickerEvent):
                quotes.extend(u.quote for u in event.updates)
    finally:
        await events.aclose()
    return quotes


def cmd_stream(args: argparse.Namespace, ctx: Context) -> int:
    monitor = FreshnessMonitor(ctx.clock, max_age=timedelta(seconds=args.max_age))

    def show(event: Any) -> None:
        if isinstance(event, Connected):
            monitor.on_connected()
            ctx.echo(f"{event.at:%H:%M:%S} połączono z {event.url}")
        elif isinstance(event, Disconnected):
            monitor.on_disconnected()
            ctx.echo(f"{event.at:%H:%M:%S} rozłączono ({event.reason}), próba {event.attempt}")
        elif isinstance(event, Heartbeat):
            monitor.on_message(event.received_at)
        elif isinstance(event, TickerEvent):
            for update in event.updates:
                monitor.on_quote(update.quote)
                q = update.quote
                fresh = "świeże" if monitor.is_fresh(q.instrument_id) else "NIEŚWIEŻE"
                ctx.echo(
                    f"{q.received_at:%H:%M:%S} {q.instrument_id} bid {q.bid} ask {q.ask} "
                    f"(spread {q.half_spread_bps * 2:.2f} bps, {fresh})"
                )

    asyncio.run(_collect_quotes(ctx, args.instrument, args.seconds, show))
    return 0


def cmd_calibrate_spread(args: argparse.Namespace, ctx: Context) -> int:
    quotes = asyncio.run(_collect_quotes(ctx, args.instrument, args.seconds, lambda _: None))
    if not quotes:
        ctx.echo("Brak kwotowań: sprawdź połączenie z ws.kraken.com")
        return 1
    median = calibrate_half_spread_bps(quotes)
    ctx.echo(
        f"{args.instrument}: mediana połowy spreadu {median:.4f} bps z {len(quotes)} kwotowań "
        f"({args.seconds:g} s). Wpisz ją jako half_spread_bps w założeniach kosztowych."
    )
    return 0


def cmd_record_fixtures(args: argparse.Namespace, ctx: Context) -> int:
    out: Path = args.out
    out.mkdir(parents=True, exist_ok=True)
    with ctx.rest_factory() as kraken:
        calls: dict[str, tuple[str, dict[str, str | int]]] = {
            "asset_pairs": ("AssetPairs", {"pair": "XBTUSD,ETHUSD"}),
            "ohlc_60": (
                "OHLC",
                {
                    "pair": "XBTUSD",
                    "interval": 60,
                    "since": int((ctx.clock.now() - timedelta(hours=6)).timestamp()),
                },
            ),
            "trades": ("Trades", {"pair": "XBTUSD", "count": 20}),
            "ticker": ("Ticker", {"pair": "XBTUSD"}),
        }
        for name, (endpoint, params) in calls.items():
            result = kraken.public(endpoint, params)
            payload = {"error": [], "result": result}
            text = json.dumps(payload, default=_json_default, indent=1)
            (out / f"{name}.json").write_text(text + "\n", encoding="utf-8")
            ctx.echo(f"Zapisano {out / f'{name}.json'}")
    return 0


# --- historia -----------------------------------------------------------------------------


def _store(args: argparse.Namespace) -> MarketStore:
    return MarketStore(args.db)


def _pairs_quoted_in(quote: str, entries: Sequence[OhlcvtEntry]) -> dict[str, str]:
    """Wszystkie pary do ``quote`` z nazw plików, także te, których Kraken już nie notuje."""
    return {
        e.pair: instrument_id_for(f"{normalize_asset(e.pair.removesuffix(quote))}/{quote}")
        for e in entries
        if e.pair.endswith(quote) and e.pair != quote
    }


def cmd_import_ohlcvt(args: argparse.Namespace, ctx: Context) -> int:
    pairs = dict(DEFAULT_OHLCVT_PAIRS)
    if args.quote:
        pairs = _pairs_quoted_in(args.quote.upper(), list_entries(args.source))
    if args.only is not None:
        wanted = {line.strip() for line in args.only.read_text(encoding="utf-8").splitlines()}
        missing = wanted - {"", *pairs.values()}
        if missing:
            msg = f"Brak w archiwum: {', '.join(sorted(missing))}"
            raise ConfigurationError(msg)
        pairs = {altname: i for altname, i in pairs.items() if i in wanted}
    for item in args.pair or []:
        altname, _, instrument = item.partition("=")
        pairs[altname.upper()] = instrument_arg(instrument)
    intervals = set(args.interval) if args.interval else None
    with _store(args) as store:
        results = import_ohlcvt(
            store, args.source, pairs=pairs, imported_at=ctx.clock.now(), intervals=intervals
        )
    for r in results:
        ctx.echo(
            f"{r.file}: {r.instrument_id} {r.interval_s // 60} min, zapisano {r.rows_written}, "
            f"odrzucono {r.rows_rejected}"
        )
    if not results:
        ctx.echo("Nie znaleziono pasujących plików (oczekiwane nazwy np. XBTUSD_60.csv)")
        return 1
    return 0


def cmd_fetch_ohlc(args: argparse.Namespace, ctx: Context) -> int:
    with ctx.rest_factory() as kraken, _store(args) as store:
        page = kraken.ohlc(args.instrument, args.interval)
        written = store.upsert_candles(page.candles, source="kraken_rest")
    first = page.candles[0].start if page.candles else None
    ctx.echo(
        f"{args.instrument}: zapisano {written} zamkniętych świec od {first} (REST, maks. 720)"
    )
    return 0


def cmd_backfill_trades(args: argparse.Namespace, ctx: Context) -> int:
    until = args.until or ctx.clock.now()

    def progress(pages: int, last: datetime | None) -> None:
        if pages % 50 == 0:
            ctx.echo(f"  strona {pages}, ostatnia transakcja {last}")

    with ctx.rest_factory() as kraken, _store(args) as store:
        if args.restart:
            store.clear_checkpoint(f"trades:{args.instrument}")
        result = backfill_trades(
            kraken, store, args.instrument, since=args.since, until=until, clock=ctx.clock,
            max_pages=args.max_pages, on_page=progress,
        )  # fmt: skip
        built = {
            interval: store.build_candles_from_trades(
                args.instrument, interval * 60, start=args.since, end=result.complete_until
            )
            for interval in args.build
        }
    state = "zakończone"
    if not result.finished:
        state = f"kompletne do {result.complete_until} (resztę pobierzesz tą samą komendą)"
    ctx.echo(
        f"{args.instrument}: {result.pages} stron, {result.trades_saved} nowych transakcji, "
        f"ostatnia {result.last_trade_at}; {state}"
    )
    for interval, count in built.items():
        ctx.echo(f"  nowe świece {interval} min z transakcji: {count}")
    return 0


def cmd_report(args: argparse.Namespace, ctx: Context) -> int:
    thresholds = QualityThresholds(
        min_coverage_pct=Decimal(str(args.min_coverage)), min_days=args.days
    )
    with _store(args) as store:
        report = build_report(
            store, args.instrument, args.interval * 60, now=ctx.clock.now(), thresholds=thresholds
        )
    ctx.echo(report.to_markdown())
    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
        stem = f"quality_{args.instrument.replace('/', '-').replace('.', '_')}_{args.interval}m"
        (args.out / f"{stem}.md").write_text(report.to_markdown(), encoding="utf-8")
        (args.out / f"{stem}.json").write_text(report.to_json() + "\n", encoding="utf-8")
        ctx.echo(f"Zapisano {args.out / stem}.md i .json")
    return 0 if report.passed else 2


def cmd_export_parquet(args: argparse.Namespace, ctx: Context) -> int:
    with _store(args) as store:
        count = store.export_parquet(args.instrument, args.interval * 60, args.out)
    ctx.echo(f"Wyeksportowano {count} świec do {args.out}")
    return 0


# --- koszty -------------------------------------------------------------------------------


def cmd_costs(args: argparse.Namespace, ctx: Context) -> int:
    assumptions = {a.instrument_id: a for a in load_cost_assumptions(args.assumptions)}
    if args.instrument not in assumptions:
        ctx.echo(f"Brak {args.instrument} w założeniach kosztowych {args.assumptions}")
        return 1
    fees = load_fee_schedule(args.fees)
    model = build_cost_model(assumptions[args.instrument], fees)
    notional = Decimal(args.notional)
    adv = Decimal(args.adv)
    cost = model.estimate(
        OrderSide.BUY, notional, Decimal(1), liquidity=Liquidity.TAKER, adv_notional=adv
    )
    ctx.echo(f"{args.instrument}, zlecenie taker o nominale {notional}:")
    ctx.echo(f"  opłata    {cost.fee:.4f} ({model.fee_rate(Liquidity.TAKER) * 100}%)")
    ctx.echo(f"  spread    {cost.spread:.4f}")
    ctx.echo(f"  poślizg   {cost.slippage:.4f}")
    ctx.echo(f"  razem     {cost.total:.4f} ({cost.total_bps:.2f} bps)")
    ctx.echo(f"  w obie strony: {model.round_trip_bps(notional, adv_notional=adv):.2f} bps")
    ctx.echo(f"  latencja w backteście: {model.latency_ms} ms")
    ctx.echo(f"  cennik: {fees.source}, sprawdzony {fees.checked_on}")
    return 0


# --- backtest -----------------------------------------------------------------------------


def cmd_backtest(args: argparse.Namespace, ctx: Context) -> int:
    # NautilusTrader ładuje się długo, więc tylko tutaj, a nie przy każdej komendzie.
    from aurex_bots.quant_lab.report import render_report  # noqa: PLC0415
    from aurex_bots.quant_lab.study import StudyInput, load_study, run_study  # noqa: PLC0415

    config = load_study(args.study)
    policy = load_policy(args.policy)
    fees = load_fee_schedule(args.fees)
    assumptions = {a.instrument_id: a for a in load_cost_assumptions(args.assumptions)}
    raw_pairs = json.loads(args.pairs.read_text(encoding="utf-8"), parse_float=Decimal)
    instruments = {
        p.instrument.instrument_id: p.instrument for p in parse_asset_pairs(raw_pairs, fees=fees)
    }
    studies = []
    for path in args.bot:
        bot = load_bot_config(path)
        if args.diagnostic_risk_pct is not None:
            risk = bot.risk.model_copy(update={"risk_per_trade_pct": args.diagnostic_risk_pct})
            bot = bot.model_copy(update={"risk": risk})
        instrument_id = bot.instrument_ids[0]
        # Zapytanie kończy się razem z okresem badawczym: danych zamrożonych nie czytamy.
        with _store(args) as store:
            daily, hourly = (
                store.candles(instrument_id, interval, end=config.research.end_ts)
                for interval in (86_400, 3_600)
            )
        ctx.echo(f"{instrument_id}: {len(daily)} świec dziennych, {len(hourly)} godzinowych")
        source = StudyInput(
            bot=bot,
            instrument=instruments[instrument_id],
            costs=build_cost_model(assumptions[instrument_id], fees),
            daily=daily,
            hourly=hourly,
        )
        study = run_study(
            config,
            source,
            policy,
            progress=lambda p: ctx.echo(f"  horyzonty {p.horizons_days}, stop {p.stop_atr} ATR"),
        )
        for check in study.checks:
            mark = "OK" if check.passed else "NIE"
            ctx.echo(f"  {mark:<3} {check.name}: {check.value} (próg {check.threshold})")
        studies.append(study)
    text = render_report(
        config,
        policy,
        studies,
        generated_at=ctx.clock.now(),
        diagnostic=args.diagnostic_risk_pct is not None,
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(text, encoding="utf-8")
    ctx.echo(f"Raport: {args.out}")
    return 0


# --- dziennik -----------------------------------------------------------------------------


def _ledger(args: argparse.Namespace, ctx: Context) -> Ledger:
    """Otwiera istniejący dziennik po sprawdzeniu, że nikt go nie zmienił."""
    if not args.ledger.is_file():
        msg = f"Nie ma dziennika {args.ledger}"
        raise LedgerError(msg)
    ledger = Ledger(args.ledger, ctx.clock)
    try:
        ledger.verify()
    except BaseException:
        ledger.close()
        raise
    return ledger


def cmd_ledger_verify(args: argparse.Namespace, ctx: Context) -> int:
    with _ledger(args, ctx) as ledger:
        ctx.echo(f"Dziennik spójny, zdarzeń: {ledger.verify()}")
        if args.copy is not None:
            if not args.copy.is_file():
                msg = f"Brak kopii {args.copy}"
                raise ConfigurationError(msg)
            with Ledger(args.copy, ctx.clock) as copy:
                copy.verify()
                ctx.echo(f"Zawiera całą kopię, zdarzeń: {ledger.verify_contains(copy)}")
    return 0


def cmd_ledger_report(args: argparse.Namespace, ctx: Context) -> int:
    day = args.day or (ctx.clock.now() - timedelta(days=1)).date()
    with _ledger(args, ctx) as ledger:
        reports = [
            build_daily_report(ledger, bot_id, day, quote_currency=args.currency).to_markdown()
            for bot_id in ledger.bots()
        ]
    text = "\n".join(reports)
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text, encoding="utf-8")
    ctx.echo(text)
    return 0


def cmd_ledger_export(args: argparse.Namespace, ctx: Context) -> int:
    with _ledger(args, ctx) as ledger:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        with args.out.open("w", encoding="utf-8", newline="") as out:
            count = export_fills(ledger, out, year=args.year)
    ctx.echo(f"Zapisano transakcji: {count}, plik {args.out}")
    return 0


# --- parser -------------------------------------------------------------------------------


def _add_kraken(groups: Any) -> None:
    kraken = groups.add_parser("kraken", help="dane publiczne Krakena").add_subparsers(
        dest="command", required=True
    )
    p = kraken.add_parser("instruments", help="pary i reguły handlu (AssetPairs)")
    p.add_argument("--pairs", help="np. XBTUSD,ETHUSD (domyślnie wszystkie)")
    p.add_argument("--out", type=Path, default=DEFAULT_PAIRS)
    p.add_argument("--fees", type=Path, default=DEFAULT_FEES, help="cennik opłat")
    p.set_defaults(func=cmd_instruments)

    p = kraken.add_parser("stream", help="kwotowania na żywo i świeżość danych")
    p.add_argument("--instrument", type=instrument_arg, default="BTC/USD.KRAKEN")
    p.add_argument("--seconds", type=float, default=30)
    p.add_argument("--max-age", type=float, default=5, help="próg świeżości w sekundach")
    p.set_defaults(func=cmd_stream)

    p = kraken.add_parser("calibrate-spread", help="mediana połowy spreadu z kwotowań")
    p.add_argument("--instrument", type=instrument_arg, required=True)
    p.add_argument("--seconds", type=float, default=600)
    p.set_defaults(func=cmd_calibrate_spread)

    p = kraken.add_parser("record-fixtures", help="nagraj odpowiedzi REST do testów")
    p.add_argument("--out", type=Path, default=Path("tests/fixtures/kraken/recorded"))
    p.set_defaults(func=cmd_record_fixtures)


def _add_history(groups: Any) -> None:
    history = groups.add_parser("history", help="historia świec").add_subparsers(
        dest="command", required=True
    )
    p = history.add_parser("import-ohlcvt", help="import plików Kraken OHLCVT (ZIP/katalog/CSV)")
    p.add_argument("source", type=Path)
    p.add_argument("--pair", action="append", help="ALTNAME=INSTRUMENT, np. SOLUSD=SOL/USD")
    p.add_argument("--quote", help="wszystkie pary do tej waluty, np. USD, także wycofane")
    p.add_argument("--only", type=Path, help="plik z listą instrumentów (z `basket members`)")
    p.add_argument("--interval", type=int, action="append", help="minuty, np. 60 (powtarzalne)")
    p.set_defaults(func=cmd_import_ohlcvt)

    p = history.add_parser("fetch-ohlc", help="ostatnie 720 świec z REST")
    p.add_argument("--instrument", type=instrument_arg, required=True)
    p.add_argument("--interval", type=int, choices=OHLC_INTERVALS, default=60)
    p.set_defaults(func=cmd_fetch_ohlc)

    p = history.add_parser("backfill-trades", help="uzupełnij historię z transakcji (wznawialne)")
    p.add_argument("--instrument", type=instrument_arg, required=True)
    p.add_argument("--since", type=utc_arg, required=True)
    p.add_argument("--until", type=utc_arg)
    p.add_argument("--max-pages", type=int)
    p.add_argument("--restart", action="store_true", help="zignoruj zapisany kursor")
    p.add_argument("--build", type=int, action="append", default=[], help="zbuduj świece (min)")
    p.set_defaults(func=cmd_backfill_trades)

    p = history.add_parser("report", help="raport jakości danych (Markdown i JSON)")
    p.add_argument("--instrument", type=instrument_arg, required=True)
    p.add_argument("--interval", type=int, default=60)
    p.add_argument("--days", type=int, default=730)
    p.add_argument("--min-coverage", type=float, default=99.0)
    p.add_argument("--out", type=Path)
    p.set_defaults(func=cmd_report)

    p = history.add_parser("export-parquet", help="eksport świec do Parquet")
    p.add_argument("--instrument", type=instrument_arg, required=True)
    p.add_argument("--interval", type=int, default=60)
    p.add_argument("--out", type=Path, required=True)
    p.set_defaults(func=cmd_export_parquet)


def _add_costs(groups: Any) -> None:
    p = groups.add_parser("costs", help="koszt zlecenia z modelu kosztów")
    p.add_argument("--instrument", type=instrument_arg, required=True)
    p.add_argument("--notional", required=True, help="nominał w walucie kwotowanej")
    p.add_argument("--adv", required=True, help="średni dzienny obrót w walucie kwotowanej")
    p.add_argument("--assumptions", type=Path, default=DEFAULT_ASSUMPTIONS)
    p.add_argument("--fees", type=Path, default=DEFAULT_FEES)
    p.set_defaults(func=cmd_costs)


def _add_backtest(groups: Any) -> None:
    p = groups.add_parser("backtest", help="badanie strategii według jej karty (bramka B2)")
    p.add_argument("--study", type=Path, required=True, help="np. config/research/….yaml")
    p.add_argument("--bot", type=Path, action="append", required=True, help="powtarzalne")
    p.add_argument("--policy", type=Path, default=Path("config/risk-policy.yaml"))
    p.add_argument("--assumptions", type=Path, default=DEFAULT_ASSUMPTIONS)
    p.add_argument("--fees", type=Path, default=DEFAULT_FEES)
    p.add_argument("--pairs", type=Path, default=DEFAULT_PAIRS, help="reguły handlu (AssetPairs)")
    p.add_argument(
        "--diagnostic-risk-pct",
        type=Decimal,
        help="inne ryzyko na transakcję; raport jest wtedy diagnostyką, a nie oceną",
    )
    p.add_argument("--out", type=Path, default=Path("reports/backtest.md"))
    p.set_defaults(func=cmd_backtest)


def _cmd_basket_backtest(args: argparse.Namespace, ctx: Context) -> int:
    from aurex_bots.cli.basket import cmd_basket_backtest  # noqa: PLC0415 - ładuje się długo

    return cmd_basket_backtest(args, ctx)


def _cmd_basket_members(args: argparse.Namespace, ctx: Context) -> int:
    from aurex_bots.cli.basket import cmd_basket_members  # noqa: PLC0415 - ładuje się długo

    return cmd_basket_members(args, ctx)


def _add_basket(groups: Any) -> None:
    basket = groups.add_parser("basket", help="strategie na koszyku par").add_subparsers(
        dest="command", required=True
    )
    members = basket.add_parser("members", help="skład koszyka miesiąc po miesiącu")
    members.add_argument("--out", type=Path, help="zapisz listę wszystkich par koszyka")
    members.set_defaults(func=_cmd_basket_members)
    run = basket.add_parser("backtest", help="badanie wszystkich strategii i wariantów z kart")
    run.add_argument("--assumptions", type=Path, default=DEFAULT_ASSUMPTIONS)
    run.add_argument("--fees", type=Path, default=DEFAULT_FEES)
    run.add_argument("--pairs", type=Path, default=DEFAULT_PAIRS, help="reguły handlu")
    run.add_argument("--out", type=Path, default=Path("reports/basket.md"))
    _add_study_run(run)
    run.set_defaults(func=_cmd_basket_backtest)
    for command in (members, run):
        command.add_argument("--study", type=Path, required=True, help="np. config/research/….yaml")


def _cmd_carry_fetch(args: argparse.Namespace, ctx: Context) -> int:
    from aurex_bots.cli.carry import cmd_carry_fetch  # noqa: PLC0415 - ładuje się długo

    return cmd_carry_fetch(args, ctx)


def _cmd_carry_backtest(args: argparse.Namespace, ctx: Context) -> int:
    from aurex_bots.cli.carry import cmd_carry_backtest  # noqa: PLC0415 - ładuje się długo

    return cmd_carry_backtest(args, ctx)


def _add_carry(groups: Any) -> None:
    carry = groups.add_parser("carry", help="zarobek na finansowaniu perpetuali").add_subparsers(
        dest="command", required=True
    )
    fetch = carry.add_parser("fetch", help="historia finansowania i cen perpetuali (publiczna)")
    fetch.add_argument(
        "--funding-archive",
        type=Path,
        help="ZIP z pełną historią stawek ze strony Krakena; API oddaje tylko ostatni rok",
    )
    fetch.set_defaults(func=_cmd_carry_fetch)
    run = carry.add_parser("backtest", help="badanie wszystkich wariantów z karty")
    run.add_argument("--policy", type=Path, default=Path("config/risk-policy.yaml"))
    run.add_argument("--assumptions", type=Path, default=DEFAULT_ASSUMPTIONS)
    run.add_argument("--fees", type=Path, default=DEFAULT_FEES)
    run.add_argument("--futures-fees", type=Path, default=Path("config/fees/kraken-futures.yaml"))
    run.add_argument("--out", type=Path, default=Path("reports/funding-carry.md"))
    run.add_argument("--fills", type=Path, help="zapisz zlecenia wariantu bazowego (CSV)")
    run.set_defaults(func=_cmd_carry_backtest)
    for command in (fetch, run):
        command.add_argument(
            "--study", type=Path, default=Path("config/research/funding-carry.yaml")
        )


def _cmd_perps_instruments(args: argparse.Namespace, ctx: Context) -> int:
    from aurex_bots.cli.perps import cmd_perps_instruments  # noqa: PLC0415 - ładuje się długo

    return cmd_perps_instruments(args, ctx)


def _cmd_perps_fetch(args: argparse.Namespace, ctx: Context) -> int:
    from aurex_bots.cli.perps import cmd_perps_fetch  # noqa: PLC0415 - ładuje się długo

    return cmd_perps_fetch(args, ctx)


def _cmd_perps_backtest(args: argparse.Namespace, ctx: Context) -> int:
    from aurex_bots.cli.perps import cmd_perps_backtest  # noqa: PLC0415 - ładuje się długo

    return cmd_perps_backtest(args, ctx)


def _add_perps(groups: Any) -> None:
    perps = groups.add_parser("perps", help="strategie na kontraktach perpetual").add_subparsers(
        dest="command", required=True
    )
    listing = perps.add_parser("instruments", help="zapisz dzisiejsze reguły kontraktów")
    listing.add_argument("--out", type=Path, default=DEFAULT_CONTRACTS)
    listing.set_defaults(func=_cmd_perps_instruments)
    fetch = perps.add_parser("fetch", help="historia kontraktów, także wycofanych (wznawialne)")
    fetch.add_argument(
        "--funding-archive", type=Path, required=True, help="ZIP z historią stawek Krakena"
    )
    fetch.set_defaults(func=_cmd_perps_fetch)
    run = perps.add_parser("backtest", help="badanie wszystkich strategii i wariantów z karty")
    run.add_argument("--instruments", type=Path, default=DEFAULT_CONTRACTS)
    run.add_argument("--assumptions", type=Path, default=Path("config/costs/kraken-futures.yaml"))
    run.add_argument("--fees", type=Path, default=Path("config/fees/kraken-futures.yaml"))
    run.add_argument("--out", type=Path, default=Path("reports/perpetuals.md"))
    _add_study_run(run)
    run.set_defaults(func=_cmd_perps_backtest)
    for command in (fetch, run):
        command.add_argument(
            "--study", type=Path, default=Path("config/research/perpetuals-2026-12.yaml")
        )


def _add_study_run(run: argparse.ArgumentParser) -> None:
    """Opcje wspólne badań na koszyku: na spocie, na perpetualach i na akcjach."""
    run.add_argument("--policy", type=Path, default=Path("config/risk-policy.yaml"))
    run.add_argument("--jobs", type=int, default=1, help="ile wariantów liczyć naraz")
    run.add_argument("--trades", type=Path, help="zapisz transakcje wariantów bazowych (CSV)")
    run.add_argument(
        "--diagnostic-risk-pct",
        type=Decimal,
        help="inne ryzyko na transakcję; raport jest wtedy diagnostyką, a nie oceną",
    )


def _add_ledger(groups: Any) -> None:
    ledger = groups.add_parser("ledger", help="dziennik zdarzeń bota").add_subparsers(
        dest="command", required=True
    )
    p = ledger.add_parser("report", help="raport dzienny (doba UTC)")
    p.add_argument("--day", type=date.fromisoformat, help="domyślnie wczoraj")
    p.add_argument("--currency", default="USD")
    p.add_argument("--out", type=Path)
    p.set_defaults(func=cmd_ledger_report)

    q = ledger.add_parser("export", help="transakcje do rozliczeń (CSV)")
    q.add_argument("--year", type=int, help="rok według UTC; domyślnie wszystkie")
    q.add_argument("--out", type=Path, required=True)
    q.set_defaults(func=cmd_ledger_export)

    r = ledger.add_parser("verify", help="sprawdź, czy nikt nie zmienił dziennika")
    r.add_argument("--copy", type=Path, help="kopia dziennika: wykryje też ucięty koniec")
    r.set_defaults(func=cmd_ledger_verify)
    for command in (p, q, r):
        command.add_argument("--ledger", type=Path, required=True, help="…/ledger.sqlite")


def _add_paper(groups: Any) -> None:
    paper = groups.add_parser("paper", help="bot na prawdziwych cenach, zlecenia na niby")
    paper_commands = paper.add_subparsers(dest="command", required=True)
    run = paper_commands.add_parser("run", help="uruchom bota (Ctrl+C zatrzymuje)")
    run.set_defaults(func=cmd_paper_run)
    halt = paper_commands.add_parser("halt", help="kill switch: pauza albo zamknięcie pozycji")
    levels = "1 pauza bota, 2 pauza konta, 3 zamknięcie pozycji"
    halt.add_argument("--level", choices=sorted(LEVELS), required=True, help=levels)
    halt.add_argument("--reason", required=True)
    halt.set_defaults(func=cmd_halt)
    backup = paper_commands.add_parser("backup", help="kopia plików bota, także gdy działa")
    backup.add_argument("--out", type=Path, required=True, help="katalog na kopie")
    backup.set_defaults(func=cmd_backup)

    watchdog = groups.add_parser("watchdog", help="niezależny strażnik bota")
    watchdog_commands = watchdog.add_subparsers(dest="command", required=True)
    guard = watchdog_commands.add_parser("run", help="uruchom strażnika w osobnym procesie")
    guard.add_argument("--limits", type=Path, default=Path("config/watchdog.yaml"))
    guard.set_defaults(func=cmd_watchdog_run)

    for command in (run, halt, backup, guard):
        command.add_argument("--bot", type=Path, required=True, help="konfiguracja, etap paper")
        command.add_argument("--dir", type=Path, default=Path("data/paper"))
    for command in (run, guard):
        command.add_argument("--policy", type=Path, default=Path("config/risk-policy.yaml"))
        command.add_argument("--assumptions", type=Path, default=DEFAULT_ASSUMPTIONS)
        command.add_argument("--fees", type=Path, default=DEFAULT_FEES)
        command.add_argument("--pairs", type=Path, default=DEFAULT_PAIRS)
        command.add_argument("--cash", type=Decimal, default=Decimal(10_000), help="na start")
        command.add_argument("--seconds", type=float, help="domyślnie bez końca")
        command.add_argument("--secrets", type=Path, help="katalog z sekretami kanałów alertów")
        command.add_argument("--metrics", type=metrics_address, help="HOST:PORT dla Prometheusa")


def _cmd_stocks_history(args: argparse.Namespace, ctx: Context) -> int:
    from aurex_bots.cli.stock_history import cmd_stocks_history  # noqa: PLC0415 - ładuje się długo

    return cmd_stocks_history(args, ctx)


def _cmd_stocks_candidates(args: argparse.Namespace, ctx: Context) -> int:
    from aurex_bots.cli.stock_history import (  # noqa: PLC0415 - ładuje się długo
        cmd_stocks_candidates,
    )

    return cmd_stocks_candidates(args, ctx)


def _cmd_stocks_backtest(args: argparse.Namespace, ctx: Context) -> int:
    from aurex_bots.cli.stock_study import cmd_stocks_backtest  # noqa: PLC0415 - ładuje się długo

    return cmd_stocks_backtest(args, ctx)


def _cmd_industries(args: argparse.Namespace, ctx: Context) -> int:
    from aurex_bots.cli.etf_study import cmd_industries  # noqa: PLC0415 - ładuje się długo

    return cmd_industries(args, ctx)


def _cmd_industries_backtest(args: argparse.Namespace, ctx: Context) -> int:
    from aurex_bots.cli.etf_study import cmd_industries_backtest  # noqa: PLC0415 - jak wyżej

    return cmd_industries_backtest(args, ctx)


def _cmd_stocks_lab(args: argparse.Namespace, ctx: Context) -> int:
    from aurex_bots.cli.stock_lab import cmd_stocks_lab  # noqa: PLC0415 - ładuje się długo

    return cmd_stocks_lab(args, ctx)


def _cmd_stocks_run(args: argparse.Namespace, ctx: Context) -> int:
    from aurex_bots.cli.stock_bot import cmd_stocks_run  # noqa: PLC0415 - ładuje się długo

    return cmd_stocks_run(args, ctx)


def _cmd_stocks_service(args: argparse.Namespace, ctx: Context) -> int:
    from aurex_bots.cli.stock_service import cmd_stocks_service  # noqa: PLC0415 - jak wyżej

    return cmd_stocks_service(args, ctx)


def _cmd_stocks_watchdog(args: argparse.Namespace, ctx: Context) -> int:
    from aurex_bots.cli.stock_watch import cmd_stocks_watchdog  # noqa: PLC0415 - jak wyżej

    return cmd_stocks_watchdog(args, ctx)


def _add_stocks(groups: Any) -> None:
    stocks = groups.add_parser("stocks", help="bot na akcje na koncie paper w Alpace")
    commands = stocks.add_subparsers(dest="command", required=True)
    keys = commands.add_parser("keys", help="zapisz klucze konta paper na tym komputerze")
    keys.set_defaults(func=cmd_stocks_keys)
    status = commands.add_parser("status", help="stan konta, pozycje i zlecenia")
    status.set_defaults(func=cmd_stocks_status)
    kill = commands.add_parser("kill", help="wyłącznik: zamyka wszystkie pozycje i blokuje handel")
    kill.add_argument("--reason", default="decyzja właściciela")
    kill.add_argument("--bot", type=Path, default=DEFAULT_STOCKS_BOT)
    kill.add_argument("--dir", type=Path, default=Path("data/stocks"), help="katalog bota")
    kill.add_argument(
        "--unlock",
        default="aurex-bots stocks unlock",
        help="podpowiedź, gdzie zdejmuje się blokadę",
    )
    kill.set_defaults(func=cmd_stocks_kill)
    bot = commands.add_parser("run", help="uruchom bota na koncie paper, aż go zatrzymasz")
    bot.set_defaults(func=_cmd_stocks_run)
    service = commands.add_parser("service", help="bot, którego włącza i wyłącza konsola")
    service.set_defaults(func=_cmd_stocks_service)
    for command in (bot, service):
        command.add_argument("--bot", type=Path, default=DEFAULT_STOCKS_BOT)
        command.add_argument("--dir", type=Path, default=Path("data/stocks"), help="katalog bota")
        command.add_argument("--study", type=Path, default=DEFAULT_STOCKS_STUDY, help="reguły")
        command.add_argument("--catalog", type=Path, default=Path("config/console/strategies.yaml"))
        command.add_argument("--policy", type=Path, default=Path("config/risk-policy-stocks.yaml"))
        command.add_argument("--fees", type=Path, default=Path("config/fees/alpaca-stocks.yaml"))
        command.add_argument("--seconds", type=float, help="domyślnie bez końca")
    guard = commands.add_parser("watchdog", help="niezależny strażnik bota, w osobnym procesie")
    guard.add_argument("--bot", type=Path, default=DEFAULT_STOCKS_BOT)
    guard.add_argument("--dir", type=Path, default=Path("data/stocks"), help="katalog bota")
    guard.add_argument("--limits", type=Path, default=Path("config/watchdog-stocks.yaml"))
    guard.add_argument("--seconds", type=float, help="domyślnie bez końca")
    guard.set_defaults(func=_cmd_stocks_watchdog)
    for command in (service, guard):
        needed = command is service
        command.add_argument("--requests", type=Path, required=needed, help="prośby z konsoli")
        command.add_argument("--view", type=Path, default=Path("data/view"), help="stan dla panelu")
        command.add_argument("--control-key", type=Path, default=Path("data/control"))
    for command in (bot, service, guard):
        command.add_argument("--alerts", type=Path, help="katalog z sekretami kanałów alertów")
        command.add_argument(
            "--alerts-optional",
            action="store_true",
            help="działaj też bez alertów, gdy w katalogu brakuje sekretów albo są niepełne",
        )
        command.add_argument("--metrics", type=metrics_address, help="HOST:PORT dla Prometheusa")
    unlock = commands.add_parser("unlock", help="zdejmij blokadę handlu po wyłączniku")
    unlock.set_defaults(func=cmd_stocks_unlock)
    resume = commands.add_parser("resume", help="zdejmij blokadę bota, gdy bot jest zatrzymany")
    resume.add_argument("--reason", default="decyzja właściciela")
    resume.add_argument("--bot", type=Path, default=DEFAULT_STOCKS_BOT)
    resume.add_argument("--dir", type=Path, default=Path("data/stocks"), help="katalog bota")
    resume.add_argument("--policy", type=Path, default=Path("config/risk-policy-stocks.yaml"))
    resume.set_defaults(func=cmd_stocks_resume)
    history = _add_stock_study(commands)
    for command in (keys, status, kill, bot, service, guard, unlock, resume, history):
        command.add_argument(
            "--secrets", type=Path, default=DEFAULT_KEYS, help="katalog z kluczami konta paper"
        )


def _add_stock_study(commands: Any) -> argparse.ArgumentParser:
    """Badanie na historii. Klucze Alpaki są potrzebne tylko do jej pobrania."""
    history: argparse.ArgumentParser = commands.add_parser(
        "history", help="pobierz historię do badania (wznawialne)"
    )
    history.set_defaults(func=_cmd_stocks_history)
    candidates = commands.add_parser("candidates", help="nazwy spółek z badania, bez cen")
    candidates.set_defaults(func=_cmd_stocks_candidates)
    run = commands.add_parser("backtest", help="badanie wszystkich strategii i wariantów z karty")
    run.add_argument("--fees", type=Path, default=Path("config/fees/alpaca-stocks.yaml"))
    run.add_argument("--out", type=Path, default=Path("reports/stocks.md"))
    _add_study_run(run)
    run.add_argument("--earlier-trials", type=int, default=0, help="próby spoza tego badania")
    run.set_defaults(func=_cmd_stocks_backtest, policy=Path("config/risk-policy-stocks.yaml"))
    _add_industries(commands)
    lab = commands.add_parser("lab", help="badania na prośbę z konsoli, jedno naraz")
    lab.set_defaults(func=_cmd_stocks_lab)
    lab.add_argument("--requests", type=Path, required=True, help="prośby z konsoli")
    lab.add_argument("--lab", type=Path, default=Path("data/lab"), help="raporty i rejestr prób")
    lab.add_argument("--history", type=Path, default=Path("data/stocks/history.duckdb"))
    lab.add_argument("--catalog", type=Path, default=Path("config/console/studies.yaml"))
    lab.add_argument("--research", type=Path, default=Path("config/research"))
    lab.add_argument("--published", type=Path, default=Path("docs/strategies/results"))
    lab.add_argument("--policy", type=Path, default=Path("config/risk-policy-stocks.yaml"))
    lab.add_argument("--fees", type=Path, default=Path("config/fees/alpaca-stocks.yaml"))
    lab.add_argument("--memory-mb", type=int, default=0, help="limit pamięci tego kontenera")
    lab.add_argument("--seconds", type=float, help="domyślnie bez końca")
    for command in (history, candidates, run):
        command.add_argument("--study", type=Path, default=DEFAULT_STOCKS_STUDY)
        command.add_argument("--history", type=Path, default=Path("data/stocks/history.duckdb"))
    return history


def _add_industries(commands: Any) -> None:
    """Etap 1 badania na funduszach ETF: długa historia branż z pobranych ręcznie plików."""
    check = commands.add_parser("industries", help="kontrola danych o branżach, bez zwrotów")
    check.set_defaults(func=_cmd_industries)
    run = commands.add_parser("industries-backtest", help="trend na branżach od 1963 r.")
    run.add_argument("--policy", type=Path, default=Path("config/risk-policy-stocks.yaml"))
    run.add_argument("--fees", type=Path, default=Path("config/fees/alpaca-stocks.yaml"))
    run.add_argument("--jobs", type=int, default=1, help="ile wariantów liczyć naraz")
    run.add_argument("--out", type=Path, default=Path("reports/etf-stage1.md"))
    run.set_defaults(func=_cmd_industries_backtest)
    for command in (check, run):
        command.add_argument("--study", type=Path, default=Path("config/research/etf-2027-01.yaml"))
        command.add_argument(
            "--data", type=Path, default=Path("data/french"), help="katalog z dwoma plikami zip"
        )


def _cmd_console(name: str) -> Callable[[argparse.Namespace, Context], int]:
    def run(args: argparse.Namespace, ctx: Context) -> int:
        from aurex_bots.cli import console  # noqa: PLC0415 - serwera nie potrzebują inne komendy

        command: Callable[[argparse.Namespace, Context], int] = getattr(console, name)
        return command(args, ctx)

    return run


def _add_console(groups: Any) -> None:
    console = groups.add_parser("console", help="panel i konsola właściciela w przeglądarce")
    commands = console.add_subparsers(dest="command", required=True)
    password = commands.add_parser("password", help="ustaw hasło konsoli")
    password.set_defaults(func=_cmd_console("cmd_console_password"))
    password.add_argument("--control-key", type=Path, default=Path("data/control"))
    run = commands.add_parser("run", help="uruchom konsolę")
    run.set_defaults(func=_cmd_console("cmd_console_run"))
    run.add_argument("--bot", type=Path, default=DEFAULT_STOCKS_BOT)
    run.add_argument("--url", default="http://127.0.0.1:8090", help="adres w przeglądarce")
    run.add_argument("--host", default="127.0.0.1", help="w kontenerze 0.0.0.0")
    run.add_argument("--port", type=int, default=8090)
    run.add_argument("--home", type=Path, default=Path("data/console"), help="audyt konsoli")
    run.add_argument("--requests", type=Path, default=Path("data/inbox"), help="prośby")
    run.add_argument("--view", type=Path, default=Path("data/view"), help="stan bota i strażnika")
    run.add_argument("--lab", type=Path, default=Path("data/lab"), help="stan i raporty badań")
    run.add_argument("--catalog", type=Path, default=Path("config/console/strategies.yaml"))
    run.add_argument("--kill-command", default="uv run aurex-bots stocks kill")
    run.add_argument("--password-command", default="uv run aurex-bots console password")
    run.add_argument("--sample", action="store_true", help="napis, że dane są przykładowe")
    for command in (password, run):
        command.add_argument("--login", type=Path, default=Path("data/login"), help="skrót hasła")


def _add_alerts(groups: Any) -> None:
    alerts = groups.add_parser("alerts", help="alerty na Telegram i telefon")
    commands = alerts.add_subparsers(dest="command", required=True)
    test = commands.add_parser("test", help="wyślij próbny alarm każdym kanałem")
    test.set_defaults(func=cmd_alerts_test)
    chats = commands.add_parser("telegram-chats", help="pokaż numery rozmów z Twoim botem")
    chats.set_defaults(func=cmd_alerts_chats)
    setup = commands.add_parser("setup", help="wpisz dane kanału; program sprawdzi je wysyłką")
    setup.add_argument("--channel", choices=("telegram", "pushover"), default="telegram")
    setup.set_defaults(func=cmd_alerts_setup)
    for command in (test, chats, setup):
        command.add_argument("--secrets", type=Path, required=True)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="aurex-bots", description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_DB, help="plik DuckDB z historią")
    groups = parser.add_subparsers(dest="group", required=True)
    _add_kraken(groups)
    _add_history(groups)
    _add_costs(groups)
    _add_backtest(groups)
    _add_basket(groups)
    _add_carry(groups)
    _add_perps(groups)
    _add_ledger(groups)
    _add_paper(groups)
    _add_stocks(groups)
    _add_console(groups)
    _add_alerts(groups)
    return parser


def main(argv: Sequence[str] | None = None, ctx: Context | None = None) -> int:
    args = build_parser().parse_args(argv)
    handler: Callable[[argparse.Namespace, Context], int] = args.func
    context = ctx or Context()
    try:
        return handler(args, context)
    except AurexBotsError as exc:
        context.echo(f"Błąd: {exc}")
        hint = key_hint(args, exc)
        if hint is not None:
            context.echo(hint)
        return 1
    except (KeyboardInterrupt, EOFError):
        # Ctrl+C albo Ctrl+D przy pytaniu to decyzja właściciela, a nie błąd programu.
        context.echo("\nPrzerwane.")
        return 130


def main_entry() -> None:
    raise SystemExit(main())


__all__ = ["Context", "build_parser", "instrument_arg", "main", "main_entry", "utc_arg"]
