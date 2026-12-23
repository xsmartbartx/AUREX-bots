"""Konto paper w Alpace: podgląd, wyłącznik i zdjęcie blokady."""

from __future__ import annotations

import argparse
from datetime import datetime
from pathlib import Path

from aurex_bots.cli.context import Context
from aurex_bots.core import AurexBotsError, Initiator, KillSwitchLevel
from aurex_bots.core.types import new_id
from aurex_bots.integration.alpaca import NEW_YORK, AlpacaError, AlpacaTradingClient, read_keys
from aurex_bots.risk import load_bot_config
from aurex_bots.stocks import CHANNEL_FILE, Liquidation, LiquidationStatus, liquidate
from aurex_bots.watchdog import Command, SqliteChannel

_DASHBOARD = "https://app.alpaca.markets/paper/dashboard/overview"
_CONFIRMATION = "ODBLOKUJ"
_EXIT = {
    LiquidationStatus.FLAT: 0,
    LiquidationStatus.QUEUED: 3,
    LiquidationStatus.INCOMPLETE: 1,
}


def open_trading(args: argparse.Namespace, ctx: Context) -> AlpacaTradingClient:
    """Klucze z ``--secrets``; bez nich nagłówki może dodawać serwer pośredniczący."""
    return ctx.trading_factory(None if args.secrets is None else read_keys(args.secrets))


def cmd_stocks_status(args: argparse.Namespace, ctx: Context) -> int:
    client = open_trading(args, ctx)
    account, clock = client.account(), client.clock()
    positions, orders = client.positions(), client.open_orders()
    ctx.echo(f"Konto paper: {account.equity:.2f} {account.currency}, gotówka {account.cash:.2f}")
    if account.trade_suspended_by_user:
        ctx.echo("Handel zablokowany wyłącznikiem. Zdjęcie blokady: aurex-bots stocks unlock")
    if clock.is_open:
        ctx.echo(f"Giełda otwarta do {_local(clock.next_close)}")
    else:
        ctx.echo(f"Giełda zamknięta, otwarcie {_local(clock.next_open)}")
    ctx.echo(f"Pozycje: {len(positions)}")
    for p in positions:
        ctx.echo(f"  {p.symbol}: {p.qty.normalize():f} szt., wartość {p.market_value or 0:.2f}")
    working = [o for order in orders for o in order.flat() if not o.is_final]
    ctx.echo(f"Zlecenia: {len(working)}")
    for o in working:
        price = o.stop_price or o.limit_price
        at = "" if price is None else f" po {price}"
        ctx.echo(f"  {o.symbol}: {o.side} {o.type} {o.remaining.normalize():f} szt.{at}")
    return 0


def cmd_stocks_kill(args: argparse.Namespace, ctx: Context) -> int:
    """Zamyka wszystko od razu, bez pytania o potwierdzenie."""
    _tell_bot(args, ctx)
    client = open_trading(args, ctx)
    result = liquidate(client, sleep=ctx.sleep, monotonic=ctx.monotonic)
    _report(result, ctx)
    if result.status is LiquidationStatus.FLAT:
        try:
            client.suspend_trading(suspended=True)
        except AlpacaError as exc:
            ctx.echo(f"Pozycje są zamknięte, ale Alpaca nie przyjęła blokady nowych zleceń: {exc}")
            return 1
        ctx.echo("Nowe zlecenia są zablokowane. Zdjęcie blokady: aurex-bots stocks unlock")
    return _EXIT[result.status]


def cmd_stocks_unlock(args: argparse.Namespace, ctx: Context) -> int:
    client = open_trading(args, ctx)
    if not client.account().trade_suspended_by_user:
        ctx.echo("Handel na koncie nie jest zablokowany.")
        return 0
    answer = ctx.ask(f"Bot będzie mógł znowu składać zlecenia. Wpisz {_CONFIRMATION}: ")
    if answer.strip() != _CONFIRMATION:
        ctx.echo("Blokada zostaje.")
        return 1
    client.suspend_trading(suspended=False)
    ctx.echo("Blokada zdjęta.")
    return 0


def _tell_bot(args: argparse.Namespace, ctx: Context) -> None:
    """Zatrzymuje działającego bota. Niepowodzenie nie wstrzymuje zamykania pozycji."""
    try:
        bot_id = load_bot_config(args.bot).bot_id
        directory = Path(args.dir) / bot_id
        if not directory.is_dir():
            return  # bot nie był tu uruchamiany
        with SqliteChannel(directory / CHANNEL_FILE) as channel:
            channel.send_command(
                Command(
                    command_id=new_id("halt"),
                    bot_id=bot_id,
                    level=KillSwitchLevel.FLATTEN,
                    trigger=args.reason,
                    initiator=Initiator.USER_CONSOLE,
                    issued_at=ctx.clock.now(),
                )
            )
    except (AurexBotsError, OSError, ValueError) as exc:
        ctx.echo(f"Nie udało się powiadomić bota ({exc}). Zamykam pozycje mimo to.")


def _report(result: Liquidation, ctx: Context) -> None:
    if result.closed:
        ctx.echo(f"Zamknięte pozycje: {', '.join(result.closed)}")
    match result.status:
        case LiquidationStatus.FLAT:
            ctx.echo("Konto jest puste: brak pozycji i zleceń.")
        case LiquidationStatus.QUEUED:
            when = "" if result.next_open is None else f" ({_local(result.next_open)})"
            symbols = ", ".join(p.symbol for p in result.remaining)
            ctx.echo(f"Giełda jest zamknięta. Pozycje {symbols} zamkną się po otwarciu{when}.")
            ctx.echo("Po otwarciu uruchom wyłącznik jeszcze raz, żeby to potwierdzić.")
        case LiquidationStatus.INCOMPLETE:
            ctx.echo("UWAGA: nie ma pewności, że wszystkie pozycje są zamknięte.")
            for p in result.remaining:
                why = f": {p.reason}" if p.reason else ""
                ctx.echo(f"  {p.symbol}, {p.quantity.normalize():f} szt.{why}")
            if result.error:
                ctx.echo(f"  Ostatni błąd: {result.error}")
            ctx.echo(f"Powtórz komendę albo zamknij pozycje ręcznie: {_DASHBOARD}")


def _local(moment: datetime) -> str:
    return f"{moment.astimezone(NEW_YORK):%d.%m.%Y %H:%M} czasu nowojorskiego"


__all__ = ["cmd_stocks_kill", "cmd_stocks_status", "cmd_stocks_unlock", "open_trading"]
