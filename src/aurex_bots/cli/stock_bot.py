"""Komenda ``stocks run``: bot na akcje na koncie paper, z codziennymi danymi.

Do decyzji potrzeba cen z ostatniego roku, a ten zachodzi na okres zamrożony badania. Dlatego bot
pobiera je sam, trzyma tylko w pamięci i nie wypisuje: plik z historią do badania ich nie widzi.
"""

from __future__ import annotations

import argparse
import math
import signal
from collections.abc import Collection, Iterator
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path

from aurex_bots.cli.context import Context
from aurex_bots.cli.stock_history import StockDownload, assemble, candidates, companies
from aurex_bots.core import (
    BotConfig,
    ConfigurationError,
    FeeSchedule,
    KillSwitchLevel,
    Liquidity,
    load_fee_schedule,
)
from aurex_bots.integration.alpaca import (
    AlpacaApiError,
    AlpacaDataClient,
    AlpacaError,
    AlpacaTradingClient,
    read_keys,
)
from aurex_bots.market_data.stock_store import StockAsset, StockStore
from aurex_bots.processing.stock_instrument import VENUE
from aurex_bots.quant_lab.stock_study import StockStudyConfig, load_stock_study
from aurex_bots.risk import RiskPolicy, load_bot_config, load_policy
from aurex_bots.stocks import StockBot, StockBotPlan, StockData
from aurex_bots.strategies.stocks import StockStrategy, liquid_universe

_TICK_S = 30.0
_NAP_S = 1.0
_UNAUTHORIZED = 401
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
    ) -> None:
        self._config = config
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
            download = StockDownload(_silent, self._data, store, day - self._span, last)
            download.fetch(index, "raw")
            download.fetch(index, "all")
            # Pozycja zostaje w danych, także gdy spółka wypadła z koszyka: trzeba ją sprzedać.
            download.fetch(sorted({*companies(config, store.assets()), *held}), "raw")
            chosen, _ = candidates(config, store)
            symbols = sorted({*chosen, *held})
            download.fetch(symbols, "split")
            download.fetch(symbols, "all")
            days = store.sessions(config.market_symbol)
            if not days or not symbols:
                msg = "Alpaca nie zwróciła cen"
                raise ConfigurationError(msg)
            panel, _ = assemble(config, store, days, symbols)
        self._ctx.echo(f"Dane do {days[-1]}: sesji {len(days)}, spółek {len(symbols)}")
        return StockData(panel, liquid_universe(panel, config.universe))


def _silent(_text: str) -> None:
    """Postęp partii jest ciekawy przy pobieraniu lat historii, a nie w dzienniku bota."""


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


def cmd_stocks_run(args: argparse.Namespace, ctx: Context) -> int:
    config = load_stock_study(args.study)
    plan = bot_plan(
        load_bot_config(args.bot), config, load_policy(args.policy), load_fee_schedule(args.fees)
    )
    keys = read_keys(args.secrets)
    trading, data = ctx.trading_factory(keys), ctx.data_factory(keys)
    with StockBot(
        plan,
        trading=trading,
        data=data,
        load=DailyStocks(config, plan.strategy, trading=trading, data=data, ctx=ctx),
        clock=ctx.clock,
        directory=Path(args.dir) / plan.bot.bot_id,
        sleep=ctx.sleep,
    ) as bot:
        ctx.echo(f"Bot {plan.bot.bot_id} działa na koncie paper. Zatrzymanie: Ctrl+C")
        reason = _run(bot, ctx, seconds=args.seconds)
        bot.stop(reason)
    ctx.echo(f"Bot zatrzymany: {reason}. Stop-lossy zostają w Alpace.")
    return 0


def _run(bot: StockBot, ctx: Context, *, seconds: float | None) -> str:
    """Woła :meth:`StockBot.tick`. Zatrzymanie czeka na koniec kroku, żeby nie urwać zlecenia."""
    deadline = None if seconds is None else ctx.monotonic() + seconds
    reported = ""
    with _stop_signals() as stopped:
        while not stopped:
            try:
                bot.tick()
                status = _status(bot)
            except AlpacaApiError as exc:
                if exc.status == _UNAUTHORIZED:
                    raise  # bez nowych kluczy żadna kolejna próba się nie uda
                status = f"Błąd: {exc}. Próbuję dalej."
            except (AlpacaError, ConfigurationError) as exc:
                status = f"Błąd: {exc}. Próbuję dalej."
            if status != reported:
                reported = status
                ctx.echo(f"{ctx.clock.now():%d.%m %H:%M:%S} UTC {status}")
            following = ctx.monotonic() + _TICK_S
            while not stopped and ctx.monotonic() < following:
                if deadline is not None and ctx.monotonic() >= deadline:
                    return "koniec zaplanowanego czasu"
                ctx.sleep(_NAP_S)
    return "zatrzymany ręcznie"


@contextmanager
def _stop_signals() -> Iterator[list[int]]:
    """Lista niepusta po Ctrl+C albo po poleceniu zatrzymania od systemu."""
    received: list[int] = []
    signals = (signal.SIGINT, signal.SIGTERM)
    before = [signal.signal(s, lambda number, _frame: received.append(number)) for s in signals]
    try:
        yield received
    finally:
        for number, handler in zip(signals, before, strict=True):
            signal.signal(number, handler)


def _status(bot: StockBot) -> str:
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


__all__ = ["DailyStocks", "bot_plan", "cmd_stocks_run"]
