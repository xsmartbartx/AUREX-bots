"""Konto paper w Alpace: podgląd, wyłącznik i zdjęcie blokady."""

from __future__ import annotations

import argparse
import sqlite3
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from pydantic import SecretStr

from aurex_bots.cli.context import Context
from aurex_bots.control import ControlRequest
from aurex_bots.core import AurexBotsError, Initiator, KillSwitchLevel
from aurex_bots.core.types import new_id
from aurex_bots.integration.alpaca import (
    NEW_YORK,
    AlpacaApiError,
    AlpacaError,
    AlpacaKeys,
    AlpacaTradingClient,
    is_paper_key,
    read_keys,
    save_keys,
)
from aurex_bots.risk import effective_limits, load_bot_config, load_policy
from aurex_bots.stocks import (
    CHANNEL_FILE,
    Blockade,
    BotRelease,
    Liquidation,
    LiquidationStatus,
    liquidate,
)
from aurex_bots.watchdog import Command, SqliteChannel

_DASHBOARD = "https://app.alpaca.markets/paper/dashboard/overview"
_CONFIRMATION = "ODBLOKUJ"
_RESUME = "URUCHOM"
_LEVEL = {
    KillSwitchLevel.PAUSE_BOT: "bot nie kupuje",
    KillSwitchLevel.PAUSE_ACCOUNT: "konto wstrzymane",
    KillSwitchLevel.FLATTEN: "pozycje zamknięte, konto wstrzymane",
}
#: Klucze konta na prawdziwe pieniądze zaczynają się inaczej.
_UNAUTHORIZED = 401
#: Wyłącznik nie czeka na zajęty plik bota dłużej niż tyle.
_TELL_BOT_S = 1.0
_REFUSED = frozenset({_UNAUTHORIZED, 403})
_EXIT = {
    LiquidationStatus.FLAT: 0,
    LiquidationStatus.QUEUED: 3,
    LiquidationStatus.INCOMPLETE: 1,
}


def open_trading(args: argparse.Namespace, ctx: Context) -> AlpacaTradingClient:
    """Klucze z ``--secrets``; bez nich nagłówki może dodawać serwer pośredniczący."""
    return ctx.trading_factory(read_keys(args.secrets)).hurry()


def key_hint(args: argparse.Namespace, error: Exception) -> str | None:
    """Co zrobić, gdy Alpaca odmówiła dostępu. ``None``, gdy błąd nie dotyczy kluczy."""
    if not isinstance(error, AlpacaApiError) or error.status != _UNAUTHORIZED:
        return None
    saved = read_keys(args.secrets) is not None
    problem = (
        "Alpaca nie przyjmuje zapisanych kluczy, np. po wygenerowaniu nowych na jej stronie."
        if saved
        else "Klucze konta paper nie są zapisane na tym komputerze."
    )
    return f"{problem} Wpisz je w swoim terminalu: aurex-bots stocks keys"


def cmd_stocks_keys(args: argparse.Namespace, ctx: Context) -> int:
    """Pyta o klucze konta paper, sprawdza je i dopiero wtedy zapisuje na dysku."""
    ctx.echo("Wklej klucze z ramki API Keys na koncie Paper. Na ekranie nic się nie pokaże.")
    key_id = SecretStr(ctx.ask_secret("Key ID, zaczyna się od PK: ").strip())
    if not is_paper_key(key_id):
        ctx.echo("To nie jest Key ID konta paper, bo nie zaczyna się od PK. Nic nie zapisano.")
        return 1
    secret_key = ctx.ask_secret("Secret: ").strip()
    if not secret_key:
        ctx.echo("Secret jest pusty. Nic nie zapisano.")
        return 1
    keys = AlpacaKeys(key_id, SecretStr(secret_key))
    try:
        account = ctx.trading_factory(keys).account()
    except AlpacaApiError as exc:
        if exc.status not in _REFUSED:
            raise
        ctx.echo("Alpaca nie przyjęła tych kluczy. Nic nie zapisano.")
        ctx.echo("Kliknij Regenerate w ramce API Keys i wklej nową parę.")
        return 1
    save_keys(args.secrets, keys)
    ctx.echo(f"Połączono z kontem paper: {account.equity:.2f} {account.currency}")
    ctx.echo(
        f"Klucze zapisane w {args.secrets}, czytać je może tylko Twoje konto na tym komputerze."
    )
    return 0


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
    for line in liquidation_text(result):
        ctx.echo(line)
    if result.status is LiquidationStatus.QUEUED:
        ctx.echo("Po otwarciu uruchom wyłącznik jeszcze raz, żeby to potwierdzić.")
    if result.status is LiquidationStatus.FLAT:
        try:
            client.suspend_trading(suspended=True)
        except AlpacaError as exc:
            ctx.echo(f"Pozycje są zamknięte, ale Alpaca nie przyjęła blokady nowych zleceń: {exc}")
            return 1
        ctx.echo(f"Nowe zlecenia są zablokowane. Zdjęcie blokady: {args.unlock}")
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
    ctx.echo("Blokada konta zdjęta. Bot ma jeszcze własną: aurex-bots stocks resume")
    return 0


def cmd_stocks_resume(args: argparse.Namespace, ctx: Context) -> int:
    """Zdejmuje blokadę z dziennika zatrzymanego bota, po słowie wpisanym przez człowieka."""
    if not ctx.interactive():
        ctx.echo("Tę komendę może potwierdzić tylko człowiek w terminalu. Blokada zostaje.")
        return 1
    bot = load_bot_config(args.bot)
    limits = effective_limits(bot.risk, load_policy(args.policy).limits)
    with BotRelease(Path(args.dir) / bot.bot_id, bot.bot_id, ctx.clock) as release:
        client = open_trading(args, ctx)
        account = client.account()
        # Człowiek zgadza się na zdjęcie blokad, które widzi. Nowsza prośba z konsoli zostaje ważna.
        seen_at = ctx.clock.now()
        blockade = release.blockade(account.equity, max_drawdown_pct=limits.bot_max_drawdown_pct)
        if blockade is None:
            ctx.echo("Bot nie ma blokady do zdjęcia. Pauza po dziennej stracie mija sama.")
            return 0
        ctx.echo(f"Blokady bota {bot.bot_id}:")
        for event in blockade.events:
            ctx.echo(
                f"  {event.occurred_at:%d.%m.%Y %H:%M} UTC, {_LEVEL[event.level]}: {event.trigger}"
            )
        if account.trade_suspended_by_user:
            ctx.echo("Konto też jest zablokowane. Najpierw: aurex-bots stocks unlock")
            return 1
        if blockade.flattens and (client.positions() or client.open_orders()):
            ctx.echo("Na koncie zostały pozycje albo zlecenia. Najpierw: aurex-bots stocks kill")
            return 1
        if not _confirmed(blockade, limits.bot_max_drawdown_pct, ctx):
            ctx.echo("Blokada zostaje.")
            return 1
        source = f"potwierdzenie w terminalu, {args.reason}"
        release.release(blockade, reason=release_reason(blockade, source), decided_at=seen_at)
    ctx.echo("Blokada zdjęta. Bot zacznie kupować po uruchomieniu: aurex-bots stocks run")
    return 0


def block_command(request: ControlRequest, level: KillSwitchLevel) -> Command:
    """Ta sama prośba daje zawsze to samo polecenie, więc wysłać je może i bot, i strażnik."""
    return Command(
        command_id=request.request_id,
        bot_id=request.target,
        level=level,
        trigger=f"konsola: {request.actor}",
        initiator=Initiator.USER_CONSOLE,
        issued_at=request.issued_at,
    )


def release_reason(blockade: Blockade, source: str) -> str:
    """Co zostanie w dzienniku po zdjęciu blokady: kto się zgodził i na jaki spadek."""
    reason = source
    if blockade.after_drawdown:
        reason += f", zgoda na spadek {blockade.drawdown_pct:.1f}%"
    if blockade.needs_new_peak:
        reason += f", szczyt {blockade.peak:.2f} zmieniony na {blockade.equity:.2f}"
    return reason


def _confirmed(blockade: Blockade, limit: Decimal, ctx: Context) -> bool:
    if ctx.ask(f"Bot będzie mógł znowu kupować. Wpisz {_RESUME}: ").strip() != _RESUME:
        return False
    if not blockade.after_drawdown:
        return True
    ctx.echo(
        f"UWAGA: kapitał {blockade.equity:.2f} jest o {blockade.drawdown_pct:.1f}% niższy niż "
        f"szczyt {blockade.peak:.2f}, a limit spadku to {limit.normalize():f}%."
    )
    if blockade.needs_new_peak:
        ctx.echo(
            "Zdjęcie blokady ustawi nowy szczyt na obecny kapitał, więc bot będzie mógł stracić "
            f"kolejne {limit.normalize():f}%."
        )
    phrase = f"ZGODA NA SPADEK {blockade.drawdown_pct:.1f}%"
    return ctx.ask(f"Jeśli to rozumiesz i chcesz, wpisz {phrase}: ").strip() == phrase


def _tell_bot(args: argparse.Namespace, ctx: Context) -> None:
    """Zatrzymuje działającego bota. Niepowodzenie nie wstrzymuje zamykania pozycji."""
    try:
        bot_id = load_bot_config(args.bot).bot_id
        directory = Path(args.dir) / bot_id
        if not directory.is_dir():
            return  # bot nie był tu uruchamiany
        with SqliteChannel(directory / CHANNEL_FILE, timeout_s=_TELL_BOT_S) as channel:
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
    except (AurexBotsError, OSError, ValueError, sqlite3.Error) as exc:
        ctx.echo(f"Nie udało się powiadomić bota ({exc}). Zamykam pozycje mimo to.")


def liquidation_text(result: Liquidation) -> list[str]:
    """Wynik wyłącznika słowami, wspólny dla terminala i konsoli."""
    lines = [f"Zamknięte pozycje: {', '.join(result.closed)}."] if result.closed else []
    match result.status:
        case LiquidationStatus.FLAT:
            lines.append("Konto jest puste: brak pozycji i zleceń.")
        case LiquidationStatus.QUEUED:
            when = "" if result.next_open is None else f" ({_local(result.next_open)})"
            symbols = ", ".join(p.symbol for p in result.remaining)
            lines.append(f"Giełda jest zamknięta. Pozycje {symbols} zamkną się po otwarciu{when}.")
        case LiquidationStatus.INCOMPLETE:
            lines.append("UWAGA: nie ma pewności, że wszystkie pozycje są zamknięte.")
            for p in result.remaining:
                why = f": {p.reason}" if p.reason else ""
                lines.append(f"  {p.symbol}, {p.quantity.normalize():f} szt.{why}")
            if result.error:
                lines.append(f"  Ostatni błąd: {result.error}")
            lines.append(f"Powtórz albo zamknij pozycje ręcznie: {_DASHBOARD}")
    return lines


def _local(moment: datetime) -> str:
    return f"{moment.astimezone(NEW_YORK):%d.%m.%Y %H:%M} czasu nowojorskiego"


__all__ = [
    "block_command",
    "cmd_stocks_keys",
    "cmd_stocks_kill",
    "cmd_stocks_resume",
    "cmd_stocks_status",
    "cmd_stocks_unlock",
    "key_hint",
    "liquidation_text",
    "open_trading",
    "release_reason",
]
