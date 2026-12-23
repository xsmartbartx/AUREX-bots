"""Komenda ``stocks watchdog``: niezależny strażnik bota na akcje, w osobnym procesie."""

from __future__ import annotations

import argparse
from pathlib import Path

from aurex_bots.cli.context import Context
from aurex_bots.cli.loop import run_loop
from aurex_bots.cli.observe import Observer
from aurex_bots.cli.stocks import open_trading
from aurex_bots.core import KillSwitchLevel, Severity
from aurex_bots.monitoring import Reading
from aurex_bots.monitoring.messages import watchdog_messages
from aurex_bots.risk import load_bot_config
from aurex_bots.stocks import StockWatchdog, load_stock_watchdog
from aurex_bots.watchdog import Alert

_STEP_S = 30.0


def cmd_stocks_watchdog(args: argparse.Namespace, ctx: Context) -> int:
    bot_id, limits = load_bot_config(args.bot).bot_id, load_stock_watchdog(args.limits)
    started = ctx.clock.now()

    def alert(item: Alert) -> None:
        mark = "ALARM" if item.severity is Severity.ERROR else item.severity.value
        ctx.echo(f"{ctx.clock.now():%d.%m %H:%M:%S} UTC {mark} {item.message}")

    with (
        StockWatchdog(
            bot_id=bot_id,
            limits=limits,
            client=open_trading(args, ctx),
            clock=ctx.clock,
            directory=Path(args.dir) / bot_id,
            alert=alert,
        ) as dog,
        Observer(
            ctx,
            secrets=args.alerts,
            metrics=args.metrics,
            role="watchdog",
            bot_id=bot_id,
            title=f"Strażnik bota {bot_id} (konto paper)",
            ledger=dog.ledger,
            describe=watchdog_messages("USD"),
            readings=lambda: _readings(dog),
            since=started,
        ) as observer,
    ):
        dog.record(Severity.INFO, "strażnik uruchomiony")
        ctx.echo(f"Strażnik bota {bot_id} pilnuje konta paper. Zatrzymanie: Ctrl+C")

        def step() -> str:
            dog.step()
            return _status(dog)

        reason = run_loop(ctx, step, every_s=_STEP_S, seconds=args.seconds, between=observer.tick)
        dog.record(Severity.WARN, f"strażnik zatrzymany: {reason}")
        observer.tick()
    ctx.echo(f"Strażnik zatrzymany: {reason}")
    return 0


def _status(dog: StockWatchdog) -> str:
    text = "bot działa" if dog.bot_works() else "bot milczy albo jest zatrzymany"
    level = dog.kill_switch.account_level
    return text if level is KillSwitchLevel.NONE else f"{text}, blokada konta {level.name}"


def _readings(dog: StockWatchdog) -> list[Reading]:
    readings = [
        Reading("aurex_bot_silence_seconds", dog.silence().total_seconds()),
        Reading("aurex_kill_switch_level", dog.kill_switch.account_level),
    ]
    if dog.last is not None:
        readings += [
            Reading("aurex_equity", dog.last.equity or 0),
            Reading("aurex_exposure", dog.last.exposure or 0),
            Reading("aurex_unprotected_positions", len(dog.last.unprotected)),
        ]
    return readings


__all__ = ["cmd_stocks_watchdog"]
