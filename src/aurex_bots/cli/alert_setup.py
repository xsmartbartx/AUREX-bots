"""Komenda ``alerts setup``: właściciel wpisuje dane kanału, a program sprawdza je wysyłką.

Wpisywanych wartości nie widać na ekranie. Trafiają do plików dopiero wtedy, gdy wiadomość próbna
wyszła, więc nieudana próba nie psuje kanału, który już działa.
"""

from __future__ import annotations

import argparse
import re
import secrets
from collections.abc import Mapping

from pydantic import SecretStr

from aurex_bots.cli.context import Context
from aurex_bots.core import ConfigurationError
from aurex_bots.monitoring import (
    TEST_MESSAGE,
    Channel,
    Chat,
    DeliveryError,
    PushoverChannel,
    TelegramChannel,
    Urgency,
)
from aurex_bots.platform.secrets import write_secret

_TELEGRAM_TOKEN = re.compile(r"[0-9]{5,}:[A-Za-z0-9_-]{30,}")
_PUSHOVER_KEY = re.compile(r"[A-Za-z0-9]{30}")
_POLL_S = 2.0
#: Tyle właściciel ma na przepisanie kodu w Telegramie.
_CODE_S = 300.0

type _Entered = tuple[Channel, Mapping[str, SecretStr]]


def cmd_alerts_setup(args: argparse.Namespace, ctx: Context) -> int:
    if not ctx.interactive():
        msg = "Dane kanału może wpisać tylko człowiek przy klawiaturze"
        raise ConfigurationError(msg)
    try:
        channel, values = _pushover(ctx) if args.channel == "pushover" else _telegram(ctx)
        channel.send(TEST_MESSAGE, Urgency.CRITICAL)
    except (ConfigurationError, DeliveryError) as exc:
        ctx.echo(f"{exc}. Niczego nie zapisałem.")
        return 1
    for name, value in values.items():
        write_secret(args.secrets, name, value)
    ctx.echo("Wysłałem wiadomość próbną i zapisałem dane kanału. Sprawdź, czy doszła.")
    if args.channel == "pushover":
        ctx.echo("Alarm powtarza się co minutę, aż go potwierdzisz w aplikacji.")
    return 0


def _ask(ctx: Context, question: str, pattern: re.Pattern[str], expected: str) -> SecretStr:
    value = ctx.ask_secret(question).strip()
    if not pattern.fullmatch(value):
        msg = f"To nie wygląda jak {expected}"
        raise ConfigurationError(msg)
    return SecretStr(value)


def _telegram(ctx: Context) -> _Entered:
    ctx.echo("W Telegramie napisz do @BotFather: /newbot. Na końcu dostaniesz token.")
    ctx.echo("Wklej go tutaj. Na ekranie nic się nie pokaże.")
    token = _ask(ctx, "Token: ", _TELEGRAM_TOKEN, "token od @BotFather")
    telegram = TelegramChannel(token, None, transport=ctx.alert_transport)
    telegram.chats()  # zły token ma wyjść od razu, a nie po pięciu minutach czekania
    code = f"{secrets.randbelow(10**6):06d}"
    ctx.echo(f"Teraz otwórz w Telegramie rozmowę ze swoim nowym botem i wyślij mu kod: {code}")
    chat = _wait_for(telegram, code, ctx)
    ctx.echo(f"Kod przyszedł z rozmowy: {chat.name}")
    chat_id = SecretStr(chat.chat_id)
    channel = TelegramChannel(token, chat_id, transport=ctx.alert_transport)
    return channel, {"telegram-token": token, "telegram-chat-id": chat_id}


def _wait_for(telegram: TelegramChannel, code: str, ctx: Context) -> Chat:
    """Kod zna tylko właściciel, więc obca osoba, która znajdzie bota, nie dostanie wiadomości."""
    deadline = ctx.monotonic() + _CODE_S
    while ctx.monotonic() < deadline:
        try:
            if (chat := telegram.chat_with(code)) is not None:
                return chat
        except DeliveryError as exc:
            if exc.permanent:
                raise
        ctx.sleep(_POLL_S)
    msg = "Kod nie przyszedł w ciągu pięciu minut"
    raise ConfigurationError(msg)


def _pushover(ctx: Context) -> _Entered:
    ctx.echo("Na pushover.net skopiuj User Key, a potem utwórz aplikację i skopiuj jej API Token.")
    ctx.echo("Wklej je tutaj. Na ekranie nic się nie pokaże.")
    user = _ask(ctx, "User Key: ", _PUSHOVER_KEY, "klucz Pushovera: 30 liter i cyfr")
    token = _ask(ctx, "API Token: ", _PUSHOVER_KEY, "token Pushovera: 30 liter i cyfr")
    channel = PushoverChannel(token, user, transport=ctx.alert_transport)
    return channel, {"pushover-token": token, "pushover-user": user}


__all__ = ["cmd_alerts_setup"]
