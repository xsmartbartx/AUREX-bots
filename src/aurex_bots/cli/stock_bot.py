"""Komenda ``stocks run``: bot na akcje na koncie paper, z codziennymi danymi.

Do decyzji potrzeba cen z ostatniego roku, a ten zachodzi na okres zamrożony badania. Dlatego bot
pobiera je sam, trzyma tylko w pamięci i nie wypisuje: plik z historią do badania ich nie widzi.
"""

from __future__ import annotations

import argparse
import math
from collections.abc import Callable, Collection
from datetime import date, datetime, timedelta
from pathlib import Path

from aurex_bots.cli.context import Context
from aurex_bots.cli.loop import run_loop
from aurex_bots.cli.observe import Observer, loss_pct
from aurex_bots.cli.stock_history import StockDownload, assemble, candidates, companies
from aurex_bots.console.catalog import Catalog, load_catalog
from aurex_bots.core import (
    BotConfig,
    ConfigurationError,
    FeeSchedule,
    KillSwitchLevel,
    Liquidity,
    load_fee_schedule,
)
from aurex_bots.integration.alpaca import (
    AlpacaDataClient,
    AlpacaTradingClient,
    read_keys,
)
from aurex_bots.market_data.stock_store import StockAsset, StockStore
from aurex_bots.monitoring import LedgerTotals, Reading
from aurex_bots.monitoring.messages import bot_messages
from aurex_bots.processing.stock_instrument import VENUE
from aurex_bots.quant_lab.stock_study import StockStudyConfig, load_stock_study
from aurex_bots.risk import RiskPolicy, effective_limits, load_bot_config, load_policy
from aurex_bots.stocks import StockBot, StockBotPlan, StockData
from aurex_bots.strategies.stocks import StockStrategy, liquid_universe

TICK_S = 30.0
#: Dni kalendarzowych na jedną sesję, z zapasem na święta.
_DAYS_PER_SESSION = 1.5
_SPARE_DAYS = 10


class DailyStocks:
    """Dane do decyzji na jeden dzień, za każdym razem pobierane od nowa.

    Splity i dywidendy zmieniają ceny skorygowane wstecz, więc dopisywanie samej wczorajszej
    sesji do starych danych dałoby błędne sygnały.
    """

    def __init__(
        self,
        config: StockStudyConfig,
        strategy: StockStrategy,
        *,
        trading: AlpacaTradingClient,
        data: AlpacaDataClient,
        ctx: Context,
        between: Callable[[], None] = lambda: None,
    ) -> None:
        """``between`` działa po każdej partii: pobieranie trwa minuty, a wyłącznik nie czeka."""
        self._config = config
        self._between = between
        self._trading = trading
        self._data = data
        self._ctx = ctx
        rules = config.universe
        sessions = max(strategy.warmup, rules.min_history_days, rules.turnover_days)
        self._span = timedelta(days=math.ceil(sessions * _DAYS_PER_SESSION) + _SPARE_DAYS)

    def __call__(self, day: date, held: Collection[str]) -> StockData:
        config, index = self._config, [self._config.market_symbol]
        self._ctx.echo(f"Pobieram dane do decyzji na {day}")
        with StockStore() as store:
            store.replace_assets(
                StockAsset(a.symbol, a.name, a.exchange, active=True)
                for a in self._trading.assets("active")
                if a.tradable
            )
            last = day - timedelta(days=1)
            download = StockDownload(
                lambda _text: self._between(), self._data, store, day - self._span, last
            )
            download.fetch(index, "raw")
            download.fetch(index, "all")
            # Pozycja zostaje w danych, także gdy spółka wypadła z koszyka: trzeba ją sprzedać.
            download.fetch(sorted({*companies(config, store.assets()), *held}), "raw")
            chosen, _ = candidates(config, store)
            symbols = sorted({*chosen, *held})
            download.fetch(symbols, "split")
            download.fetch(symbols, "all")
            skipped = [s for s in store.unadjusted(symbols) if s not in held]
            symbols = [s for s in symbols if s not in skipped]
            days = store.sessions(config.market_symbol)
            if not days or not symbols:
                msg = "Alpaca nie zwróciła cen"
                raise ConfigurationError(msg)
            panel, _ = assemble(config, store, days, symbols)
        self._ctx.echo(f"Dane do {days[-1]}: sesji {len(days)}, spółek {len(symbols)}")
        return StockData(panel, liquid_universe(panel, config.universe), tuple(skipped))


def bot_plan(
    bot: BotConfig, config: StockStudyConfig, policy: RiskPolicy, fees: FeeSchedule
) -> StockBotPlan:
    """Bot z wariantem bazowym z karty badania; innych parametrów komenda nie przyjmuje."""
    plan = next((p for p in config.strategies if p.name == bot.strategy), None)
    if plan is None:
        msg = f"Strategii {bot.strategy} nie ma w karcie badania"
        raise ConfigurationError(msg)
    strategy: StockStrategy = plan.registry[plan.name].make(plan.base_params())
    return StockBotPlan(
        bot=bot,
        policy=policy,
        strategy=strategy,
        entry_limit_pct=config.execution.entry_limit_pct,
        fee_rate=config.costs.model(f"ANY.{VENUE}", fees).fee_rate(Liquidity.TAKER),
    )


def require_gate(bot: BotConfig, catalog: Catalog) -> None:
    """Bramka B2 przed kontem paper. Jedyny wyjątek to próba techniczna zapisana w pliku bota."""
    studied = catalog.find(bot.strategy)
    if (studied is not None and studied.passed) or bot.technical_trial is not None:
        return
    msg = (
        f"Strategia {bot.strategy} nie przeszła bramki B2, więc bot {bot.bot_id} nie ruszy na "
        "koncie paper. Wyjątek to `technical_trial` z datą i powodem w pliku bota"
    )
    raise ConfigurationError(msg)


def open_bot(
    args: argparse.Namespace,
    ctx: Context,
    *,
    study: StockStudyConfig,
    between: Callable[[], None] = lambda: None,
) -> StockBot:
    """Bot z plików konfiguracji, gotowy do pracy."""
    config = load_bot_config(args.bot)
    plan = bot_plan(config, study, load_policy(args.policy), load_fee_schedule(args.fees))
    require_gate(config, load_catalog(args.catalog))
    keys = read_keys(args.secrets)
    trading, data = ctx.trading_factory(keys).hurry(), ctx.data_factory(keys)
    source = DailyStocks(study, plan.strategy, trading=trading, data=data, ctx=ctx, between=between)
    return StockBot(
        plan,
        trading=trading,
        data=data,
        load=source,
        clock=ctx.clock,
        directory=Path(args.dir) / plan.bot.bot_id,
        sleep=ctx.sleep,
    )


def bot_observer(
    args: argparse.Namespace, ctx: Context, bot: StockBot, *, since: datetime
) -> Observer:
    plan = bot.plan
    totals = LedgerTotals(bot.ledger, plan.bot.bot_id)
    return Observer(
        ctx,
        secrets=args.alerts,
        optional=args.alerts_optional,
        metrics=args.metrics,
        role="bot",
        bot_id=plan.bot.bot_id,
        title=f"Bot {plan.bot.bot_id} (konto paper)",
        ledger=bot.ledger,
        describe=bot_messages(bot.ledger, base=None, currency="USD"),
        readings=lambda: [*_readings(bot, plan), *totals.readings()],
        since=since,
    )


def cmd_stocks_run(args: argparse.Namespace, ctx: Context) -> int:
    started = ctx.clock.now()
    with (
        open_bot(args, ctx, study=load_stock_study(args.study)) as bot,
        bot_observer(args, ctx, bot, since=started) as observer,
    ):
        ctx.echo(f"Bot {bot.plan.bot.bot_id} działa na koncie paper. Zatrzymanie: Ctrl+C")

        def step() -> str:
            bot.tick()
            return bot_status(bot)

        reason = run_loop(ctx, step, every_s=TICK_S, seconds=args.seconds, between=observer.tick)
        bot.stop(reason)
        observer.tick()
    ctx.echo(f"Bot zatrzymany: {reason}. Stop-lossy zostają w Alpace.")
    return 0


def bot_status(bot: StockBot) -> str:
    held = sorted(bot.account.symbols)
    positions = ", ".join(f"{s} {bot.account.held(s).normalize():f}" for s in held)
    text = f"pozycje: {positions or 'brak'}, czekających zleceń: {len(bot.account.working())}"
    kill_switch = bot.host.kill_switch
    if kill_switch.account_level is not KillSwitchLevel.NONE:
        text += f", blokada konta {kill_switch.account_level.name}"
    if kill_switch.paused_bots:
        text += ", bot wstrzymany"
    if bot.account.mismatches:
        text += f", rozbieżność: {'; '.join(bot.account.mismatches)}"
    return text


def _readings(bot: StockBot, plan: StockBotPlan) -> list[Reading]:
    kill_switch, equity = bot.host.kill_switch, bot.account.equity()
    level = kill_switch.account_level
    if level is KillSwitchLevel.NONE and kill_switch.is_bot_paused(plan.bot.bot_id):
        level = KillSwitchLevel.PAUSE_BOT
    readings = [
        Reading("aurex_equity", equity),
        Reading("aurex_open_positions", len(bot.account.symbols)),
        Reading("aurex_open_orders", len(bot.account.working())),
        Reading("aurex_kill_switch_level", level),
        Reading("aurex_mismatch", int(bool(bot.account.mismatches))),
        Reading("aurex_order_rejections_in_row", bot.book.rejections_in_row()),
    ]
    baseline = bot.journal.baseline()
    if baseline is None:
        return readings
    limits = effective_limits(plan.bot.risk, plan.policy.limits)
    used = {
        "dzienna strata": loss_pct(baseline.day_start_equity, equity) / limits.bot_daily_loss_pct,
        "obsunięcie": loss_pct(baseline.peak, equity) / limits.bot_max_drawdown_pct,
    }
    readings.append(Reading("aurex_day_start_equity", baseline.day_start_equity))
    return readings + [Reading("aurex_limit_used_ratio", v, {"limit": k}) for k, v in used.items()]


__all__ = [
    "TICK_S",
    "DailyStocks",
    "bot_observer",
    "bot_plan",
    "bot_status",
    "cmd_stocks_run",
    "open_bot",
]
