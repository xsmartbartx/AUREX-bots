"""Kanały alertów: Telegram (wszystko) i Pushover (alarm na telefon, tylko sprawy pilne)."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from pydantic import SecretStr

from aurex_bots.core import ConfigurationError
from aurex_bots.monitoring.messages import Urgency
from aurex_bots.monitoring.outbox import Channel, DeliveryError
from aurex_bots.platform.logging import REDACTED
from aurex_bots.platform.secrets import read_secret

_TIMEOUT = 10.0
_TELEGRAM = "https://api.telegram.org"
_PUSHOVER = "https://api.pushover.net/1/messages.json"
TEST_MESSAGE = "AUREX Bots: próba alarmu. Jeśli to widzisz, ten kanał działa."
#: Alarm powtarza się co minutę, aż właściciel go potwierdzi, najdłużej 50 minut (limit usługi).
_ALARM = {"priority": "2", "retry": "60", "expire": "3000"}


class _HideSecret(logging.Filter):
    """``httpx`` zapisuje adres każdego zapytania, a Telegram wymaga tokenu w adresie."""

    def __init__(self, secret: SecretStr) -> None:
        super().__init__()
        self._secret = secret

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = record.getMessage().replace(self._secret.get_secret_value(), REDACTED)
        record.args = ()
        return True


def _request(client: httpx.Client, method: str, url: str, **kwargs: Any) -> httpx.Response:
    try:
        return client.request(method, url, **kwargs)
    except httpx.HTTPError as exc:
        # Tylko nazwa błędu: jego treść może zawierać adres z tokenem.
        msg = f"brak odpowiedzi ({type(exc).__name__})"
        raise DeliveryError(msg) from None


def _answer(response: httpx.Response) -> Mapping[str, Any]:
    try:
        body = response.json()
    except ValueError:
        body = None
    return body if isinstance(body, Mapping) else {}


@dataclass(frozen=True, slots=True)
class Chat:
    chat_id: str
    name: str


class TelegramChannel:
    name = "telegram"
    max_length = 4096
    minimum = Urgency.QUIET

    def __init__(
        self,
        token: SecretStr,
        chat_id: SecretStr | None,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._token = token
        self._chat_id = chat_id
        self._client = httpx.Client(timeout=_TIMEOUT, transport=transport)
        logging.getLogger("httpx").addFilter(_HideSecret(token))

    def send(self, text: str, urgency: Urgency) -> None:
        if self._chat_id is None:
            msg = "brak pliku telegram-chat-id"
            raise DeliveryError(msg, permanent=True)
        message = {
            "chat_id": self._chat_id.get_secret_value(),
            "text": text,
            "disable_notification": urgency is Urgency.QUIET,
        }
        self._call("sendMessage", message)

    def chats(self) -> list[Chat]:
        """Rozmowy, w których ktoś napisał ostatnio do bota: stąd bierze się ``chat_id``."""
        return list({chat.chat_id: chat for chat, _ in self._messages()}.values())

    def chat_with(self, text: str) -> Chat | None:
        """Rozmowa, w której ktoś wysłał do bota dokładnie ten tekst."""
        return next((chat for chat, said in self._messages() if said.strip() == text), None)

    def _messages(self) -> list[tuple[Chat, str]]:
        # Ujemny numer to ostatnie wiadomości; bez niego Telegram oddaje sto najstarszych.
        body = {"allowed_updates": ["message"], "offset": -100}
        found = []
        for update in self._call("getUpdates", body) or []:
            message = update.get("message") or {}
            chat = message.get("chat") or {}
            if "id" in chat:
                name = chat.get("title") or chat.get("username") or chat.get("first_name") or "?"
                found.append((Chat(str(chat["id"]), str(name)), str(message.get("text") or "")))
        return found

    def _call(self, method: str, body: Mapping[str, Any]) -> Any:
        url = f"{_TELEGRAM}/bot{self._token.get_secret_value()}/{method}"
        response = _request(self._client, "POST", url, json=body)
        answer = _answer(response)
        if response.is_success and answer.get("ok") is True:
            return answer.get("result")
        retry_after = (answer.get("parameters") or {}).get("retry_after")
        msg = f"Telegram odmówił: {response.status_code} {answer.get('description', '')}".strip()
        raise DeliveryError(
            msg,
            permanent=response.is_client_error and response.status_code != 429,
            retry_after=retry_after,
        )


class PushoverChannel:
    name = "telefon"
    max_length = 1024
    minimum = Urgency.CRITICAL

    def __init__(
        self, token: SecretStr, user: SecretStr, *, transport: httpx.BaseTransport | None = None
    ) -> None:
        self._token = token
        self._user = user
        self._client = httpx.Client(timeout=_TIMEOUT, transport=transport)

    def send(self, text: str, urgency: Urgency) -> None:
        form = {
            "token": self._token.get_secret_value(),
            "user": self._user.get_secret_value(),
            "title": "AUREX Bots: alarm",
            "message": text,
            **(_ALARM if urgency is Urgency.CRITICAL else {}),
        }
        response = _request(self._client, "POST", _PUSHOVER, data=form)
        answer = _answer(response)
        if response.is_success and answer.get("status") == 1:
            return
        errors = "; ".join(str(e) for e in answer.get("errors") or [])
        msg = f"Pushover odmówił: {response.status_code} {errors}".strip()
        raise DeliveryError(msg, permanent=response.is_client_error)


class NoChannelsError(ConfigurationError):
    """W katalogu nie ma sekretów żadnego kanału."""


def _pair(directory: Path, service: str, *names: str) -> list[SecretStr]:
    """Oba sekrety kanału albo pusta lista. Połowa pary to błąd, a nie brak kanału."""
    found = [value for name in names if (value := read_secret(directory, name)) is not None]
    if found and len(found) != len(names):
        msg = f"{service} wymaga dwóch plików: {' i '.join(names)}"
        raise ConfigurationError(msg)
    return found


def _telegram(directory: Path, transport: httpx.BaseTransport | None) -> Channel | None:
    pair = _pair(directory, "Telegram", "telegram-token", "telegram-chat-id")
    return TelegramChannel(pair[0], pair[1], transport=transport) if pair else None


def _pushover(directory: Path, transport: httpx.BaseTransport | None) -> Channel | None:
    pair = _pair(directory, "Pushover", "pushover-token", "pushover-user")
    return PushoverChannel(pair[0], pair[1], transport=transport) if pair else None


def load_channels(
    directory: Path,
    *,
    transport: httpx.BaseTransport | None = None,
    skipped: Callable[[str, str], None] | None = None,
) -> tuple[Channel, ...]:
    """Kanały, dla których właściciel wgrał sekrety.

    ``skipped`` dostaje nazwę kanału, którego nie da się wczytać, i powód, a pozostałe działają.
    Bez niego taki kanał jest błędem.
    """
    if not directory.is_dir():
        msg = f"Brak katalogu z sekretami: {directory}"
        raise ConfigurationError(msg)
    channels: list[Channel] = []
    broken = False
    loaders = {TelegramChannel.name: _telegram, PushoverChannel.name: _pushover}
    for name, load in loaders.items():
        try:
            channel = load(directory, transport)
        except ConfigurationError as exc:
            if skipped is None:
                raise
            skipped(name, str(exc))
            broken = True
        else:
            if channel is not None:
                channels.append(channel)
    if not channels and not broken:
        msg = f"W katalogu {directory} nie ma sekretów żadnego kanału"
        raise NoChannelsError(msg)
    return tuple(channels)


__all__ = [
    "TEST_MESSAGE",
    "Chat",
    "NoChannelsError",
    "PushoverChannel",
    "TelegramChannel",
    "load_channels",
]
