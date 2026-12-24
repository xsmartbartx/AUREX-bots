"""Komendy ``console``: hasło właściciela i serwer panelu (ADR-B13)."""

from __future__ import annotations

import argparse

import uvicorn

from aurex_bots.cli.context import Context
from aurex_bots.console.app import Console, ConsoleSettings
from aurex_bots.control import set_password
from aurex_bots.core import ConfigurationError
from aurex_bots.risk import load_bot_config

#: Jedna osoba z kilkoma kartami; więcej połączeń naraz to już nie właściciel.
_MAX_CONNECTIONS = 64


def cmd_console_password(args: argparse.Namespace, ctx: Context) -> int:
    """Hasło wpisuje się bez pokazywania na ekranie, a w plikach zostaje tylko jego skrót."""
    if not ctx.interactive():
        msg = "Hasło może ustawić tylko człowiek przy klawiaturze"
        raise ConfigurationError(msg)
    ctx.echo("Nowe hasło konsoli, od 14 do 256 znaków. Wpisywanego hasła nie widać na ekranie.")
    password = ctx.ask_secret("Hasło: ")
    if ctx.ask_secret("Jeszcze raz: ") != password:
        msg = "Hasła się różnią, niczego nie zmieniłem"
        raise ConfigurationError(msg)
    set_password(args.login, args.control_key, password, actor="właściciel")
    ctx.echo("Hasło ustawione. Stare sesje i stare podpisy przestały działać.")
    ctx.echo("Zapomnianego hasła nie da się odczytać: wtedy ustaw nowe tą samą komendą.")
    return 0


def cmd_console_run(args: argparse.Namespace, ctx: Context) -> int:
    settings = ConsoleSettings(
        bot_id=load_bot_config(args.bot).bot_id,
        public_url=args.url,
        login=args.login,
        home=args.home,
        requests=args.requests,
        view=args.view,
        lab=args.lab,
        catalog=args.catalog,
        kill_command=args.kill_command,
        password_command=args.password_command,
        sample=args.sample,
    )
    app = Console(settings, ctx.clock).app()
    ctx.echo(f"Konsola: {args.url}. Zatrzymanie: Ctrl+C")
    uvicorn.run(
        app,
        host=args.host,
        port=args.port,
        # Adres pochodzi z konfiguracji, więc nagłówków pośrednika nie ma po co czytać.
        proxy_headers=False,
        server_header=False,
        access_log=False,
        log_level="warning",
        lifespan="off",
        ws="none",
        limit_concurrency=_MAX_CONNECTIONS,
        timeout_keep_alive=5,
        timeout_graceful_shutdown=5,
    )
    return 0


__all__ = ["cmd_console_password", "cmd_console_run"]
