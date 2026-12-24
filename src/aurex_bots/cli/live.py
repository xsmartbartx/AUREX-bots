"""Bot paper i strażnik jako osobne, stale działające programy.

Ceny pochodzą z publicznego strumienia Krakena, a świece decyzyjne z publicznego REST.
Zlecenia trafiają tylko na giełdę na niby.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import signal
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

from aurex_bots.cli.context import Context, load_market
from aurex_bots.cli.observe import FeedStats, Observer, bot_readings, watchdog_readings
from aurex_bots.core import (
    AurexBotsError,
    BotConfig,
    Candle,
    ConfigurationError,
    Initiator,
    KillSwitchLevel,
    Quote,
    Severity,
)
from aurex_bots.core.money import ZERO
from aurex_bots.core.types import new_id
from aurex_bots.integration.kraken import KrakenApiError, Subscription
from aurex_bots.integration.kraken.ws import Connected, Disconnected, StreamEvent
from aurex_bots.integration.kraken.ws_messages import SubscriptionResult, TickerEvent
from aurex_bots.monitoring import LedgerTotals, bot_messages, watchdog_messages
from aurex_bots.paper import PaperConfig, PaperSession, PaperWatchdog
from aurex_bots.paper.backup import backup_bot
from aurex_bots.paper.session import CHANNEL_FILE
from aurex_bots.risk import load_bot_config, load_policy
from aurex_bots.strategies import Strategy, TimeSeriesMomentum
from aurex_bots.watchdog import Alert, Command, SqliteChannel, load_watchdog_config

_TICK = 1.0
_ADV_DAYS = 30
#: Giełda publikuje zamkniętą świecę chwilę po jej końcu.
_CANDLE_DELAY = timedelta(seconds=5)
_RETRY = timedelta(seconds=15)
LEVELS = {
    "1": KillSwitchLevel.PAUSE_BOT,
    "2": KillSwitchLevel.PAUSE_ACCOUNT,
    "3": KillSwitchLevel.FLATTEN,
}


def _strategy(bot: BotConfig) -> Strategy:
    if bot.strategy != TimeSeriesMomentum.name:
        msg = f"Nieznana strategia {bot.strategy}"
        raise ConfigurationError(msg)
    return TimeSeriesMomentum()


def _paper_config(args: argparse.Namespace, *, adv_notional: Decimal) -> PaperConfig:
    bot = load_bot_config(args.bot)
    instrument, costs = load_market(
        bot.instrument_ids[0], pairs=args.pairs, fees=args.fees, assumptions=args.assumptions
    )
    return PaperConfig(
        bot=bot,
        instrument=instrument,
        policy=load_policy(args.policy),
        costs=costs,
        starting_cash=args.cash,
        adv_notional=adv_notional,
    )


def bot_directory(args: argparse.Namespace) -> Path:
    return Path(args.dir) / load_bot_config(args.bot).bot_id


def daily_turnover(candles: Sequence[Candle], days: int = _ADV_DAYS) -> Decimal:
    """Średni obrót z ostatnich ``days`` pełnych dób, do modelu poślizgu."""
    if not candles:
        msg = "Brak świec dziennych do policzenia obrotu"
        raise ConfigurationError(msg)
    recent = candles[-days:]
    return sum((c.volume * c.close for c in recent), start=ZERO) / len(recent)


class CandleFeed:
    """Dostarcza świece zaraz po zamknięciu. Pyta giełdę w tle, żeby nie wstrzymywać cen."""

    def __init__(
        self,
        ctx: Context,
        fetch: Callable[[], Sequence[Candle]],
        *,
        last: Candle,
        stats: FeedStats | None = None,
    ) -> None:
        self._ctx = ctx
        self._stats = stats or FeedStats()
        self._fetch = fetch
        self._last = last
        self._task: asyncio.Task[Sequence[Candle]] | None = None
        self._next_at = self._due()

    def _due(self) -> datetime:
        return self._last.start + 2 * timedelta(seconds=self._last.interval) + _CANDLE_DELAY

    async def poll(self) -> list[Candle]:
        now = self._ctx.clock.now()
        if self._task is None:
            if now >= self._next_at:
                self._task = asyncio.create_task(asyncio.to_thread(self._fetch))
            return []
        if not self._task.done():
            return []
        task, self._task = self._task, None
        try:
            closed = [c for c in task.result() if c.start > self._last.start]
        except AurexBotsError as exc:
            self._stats.api_errors += 1
            self._ctx.echo(f"{now:%H:%M:%S} nie udało się pobrać świec: {exc}")
            closed = []
        if closed:
            self._last = closed[-1]
        self._next_at = max(self._due(), now + _RETRY)
        return closed

    async def aclose(self) -> None:
        if self._task is not None:
            with contextlib.suppress(Exception):
                await self._task


async def run_feed(
    ctx: Context,
    instrument_id: str,
    *,
    on_quote: Callable[[Quote], None],
    on_tick: Callable[[], Awaitable[None]],
    seconds: float | None,
    stats: FeedStats | None = None,
) -> str:
    """Podaje ceny, a co sekundę woła ``on_tick``. Zwraca powód zakończenia."""
    symbol = instrument_id.removesuffix(".KRAKEN")
    client = ctx.ws_factory([Subscription("ticker", (symbol,), {"event_trigger": "bbo"})])
    queue: asyncio.Queue[StreamEvent] = asyncio.Queue()
    stats = stats or FeedStats()

    async def pump() -> None:
        async for event in client.events():
            queue.put_nowait(event)

    loop = asyncio.get_running_loop()
    stopped = asyncio.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stopped.set)
    pumping = asyncio.create_task(pump())
    deadline = None if seconds is None else loop.time() + seconds
    next_tick = loop.time()
    try:
        while not stopped.is_set():
            if deadline is not None and loop.time() >= deadline:
                return "koniec zaplanowanego czasu"
            if pumping.done() and queue.empty():
                pumping.result()
                return "koniec strumienia cen"
            with contextlib.suppress(TimeoutError):
                until = next_tick if deadline is None else min(next_tick, deadline)
                wait = max(0.0, until - loop.time())
                event = await asyncio.wait_for(queue.get(), timeout=wait)
                _handle(ctx, symbol, event, on_quote)
                stats.disconnects += isinstance(event, Disconnected)
            if loop.time() >= next_tick:
                next_tick = loop.time() + _TICK
                await on_tick()
        return "zatrzymany ręcznie"
    finally:
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.remove_signal_handler(sig)
        pumping.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await pumping


def _handle(
    ctx: Context, symbol: str, event: StreamEvent, on_quote: Callable[[Quote], None]
) -> None:
    if isinstance(event, TickerEvent):
        for update in event.updates:
            on_quote(update.quote)
    elif isinstance(event, SubscriptionResult) and not event.success:
        raise KrakenApiError([event.error or f"odmowa subskrypcji {symbol}"])
    elif isinstance(event, Connected):
        ctx.echo(f"{event.at:%H:%M:%S} połączono ze strumieniem cen")
    elif isinstance(event, Disconnected):
        ctx.echo(f"{event.at:%H:%M:%S} rozłączono ({event.reason}), próba {event.attempt}")


# --- bot ----------------------------------------------------------------------------------


def cmd_paper_run(args: argparse.Namespace, ctx: Context) -> int:
    bot = load_bot_config(args.bot)
    strategy = _strategy(bot)
    started = ctx.clock.now()
    with ctx.rest_factory() as kraken:

        def fetch() -> Sequence[Candle]:
            return kraken.ohlc(bot.instrument_ids[0], strategy.interval // 60).candles

        history = fetch()
        if len(history) < strategy.warmup:
            msg = f"Za krótka historia: {len(history)} świec, potrzeba {strategy.warmup}"
            raise ConfigurationError(msg)
        config = _paper_config(args, adv_notional=daily_turnover(history))
        session = PaperSession(
            config,
            strategy=strategy,
            clock=ctx.clock,
            directory=bot_directory(args),
            history=history,
        )
        stats = FeedStats()
        feed = CandleFeed(ctx, fetch, last=history[-1], stats=stats)
        totals = LedgerTotals(session.ledger, bot.bot_id)
        with (
            session,
            Observer(
                ctx,
                secrets=args.secrets,
                metrics=args.metrics,
                role="bot",
                bot_id=bot.bot_id,
                title=f"Bot {bot.bot_id} (pieniądze na niby)",
                ledger=session.ledger,
                describe=bot_messages(
                    session.ledger,
                    base=config.instrument.base_currency,
                    currency=config.instrument.quote_currency,
                ),
                readings=lambda: [
                    *bot_readings(session, config),
                    *totals.readings(),
                    *stats.readings(),
                ],
                since=started,
            ) as observer,
        ):
            reason = asyncio.run(
                _run_bot(ctx, session, feed, observer, seconds=args.seconds, stats=stats)
            )
            session.stop(reason)
    ctx.echo(f"Bot zatrzymany: {reason}")
    return 0


async def _run_bot(
    ctx: Context,
    session: PaperSession,
    feed: CandleFeed,
    observer: Observer,
    *,
    seconds: float | None,
    stats: FeedStats,
) -> str:
    reported = ""

    async def tick() -> None:
        nonlocal reported
        session.heartbeat()
        for candle in await feed.poll():
            session.on_candle(candle)
        status = _status(session)
        if status != reported:
            reported = status
            ctx.echo(f"{ctx.clock.now():%H:%M:%S} {status}")
        observer.tick()

    try:
        return await run_feed(
            ctx,
            session.instrument_id,
            on_quote=session.on_quote,
            on_tick=tick,
            seconds=seconds,
            stats=stats,
        )
    finally:
        await feed.aclose()


def _status(session: PaperSession) -> str:
    state = session.venue.state()
    kill_switch = session.host.kill_switch
    text = f"pozycja {state.position.normalize():f}, zleceń {len(state.open_orders)}"
    if kill_switch.account_level is not KillSwitchLevel.NONE:
        text += f", blokada konta {kill_switch.account_level.name}"
    if kill_switch.paused_bots:
        text += ", bot wstrzymany"
    if session.executor.mismatches:
        text += f", rozbieżność: {'; '.join(session.executor.mismatches)}"
    return text


# --- strażnik ------------------------------------------------------------------------------


def cmd_watchdog_run(args: argparse.Namespace, ctx: Context) -> int:
    bot = load_bot_config(args.bot)
    started = ctx.clock.now()
    with ctx.rest_factory() as kraken:
        daily = kraken.ohlc(bot.instrument_ids[0], 1440).candles

    def alert(item: Alert) -> None:
        mark = "ALARM" if item.severity is Severity.ERROR else item.severity.value
        ctx.echo(f"{ctx.clock.now():%H:%M:%S} {mark} {item.message}")

    config = _paper_config(args, adv_notional=daily_turnover(daily))
    guard = PaperWatchdog(
        config,
        load_watchdog_config(args.limits),
        clock=ctx.clock,
        directory=bot_directory(args),
        alert=alert,
    )

    stats = FeedStats()
    with (
        guard,
        Observer(
            ctx,
            secrets=args.secrets,
            metrics=args.metrics,
            role="watchdog",
            bot_id=bot.bot_id,
            title=f"Strażnik bota {bot.bot_id} (pieniądze na niby)",
            ledger=guard.ledger,
            describe=watchdog_messages(config.instrument.quote_currency),
            readings=lambda: [*watchdog_readings(guard), *stats.readings()],
            since=started,
        ) as observer,
    ):

        async def tick() -> None:
            guard.tick()
            observer.tick()

        guard.journal.record_alert("watchdog", Severity.INFO, "strażnik uruchomiony")
        reason = asyncio.run(
            run_feed(
                ctx,
                bot.instrument_ids[0],
                on_quote=guard.on_quote,
                on_tick=tick,
                seconds=args.seconds,
                stats=stats,
            )
        )
        guard.journal.record_alert("watchdog", Severity.WARN, f"strażnik zatrzymany: {reason}")
    ctx.echo(f"Strażnik zatrzymany: {reason}")
    return 0


def cmd_halt(args: argparse.Namespace, ctx: Context) -> int:
    path = bot_directory(args) / CHANNEL_FILE
    if not path.is_file():
        msg = f"Bot nie był jeszcze uruchamiany w {path.parent}"
        raise ConfigurationError(msg)
    level = LEVELS[args.level]
    with SqliteChannel(path) as channel:
        channel.send_command(
            Command(
                command_id=new_id("halt"),
                bot_id=load_bot_config(args.bot).bot_id,
                level=level,
                trigger=args.reason,
                initiator=Initiator.USER_CONSOLE,
                issued_at=ctx.clock.now(),
            )
        )
    ctx.echo(f"Wysłano polecenie {level.name}: {args.reason}")
    return 0


def cmd_backup(args: argparse.Namespace, ctx: Context) -> int:
    ctx.echo(f"Zapisano kopię {backup_bot(bot_directory(args), args.out, ctx.clock)}")
    return 0


__all__ = [
    "LEVELS",
    "CandleFeed",
    "bot_directory",
    "cmd_backup",
    "cmd_halt",
    "cmd_paper_run",
    "cmd_watchdog_run",
    "daily_turnover",
    "run_feed",
]
