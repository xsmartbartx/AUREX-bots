"""Telegram i Pushover na podstawionych odpowiedziach. Token nie może nigdzie wyciec."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest
from pydantic import SecretStr

from aurex_bots.core import ConfigurationError
from aurex_bots.monitoring import (
    DeliveryError,
    PushoverChannel,
    TelegramChannel,
    Urgency,
    load_channels,
)

TOKEN = "123:sekretny-token"  # noqa: S105 - wartość testowa


class Server:
    def __init__(self, *answers: httpx.Response | Exception) -> None:
        self.answers = list(answers)
        self.requests: list[httpx.Request] = []

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._handle)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def telegram(server: Server) -> TelegramChannel:
    return TelegramChannel(SecretStr(TOKEN), SecretStr("42"), transport=server.transport)


def pushover(server: Server) -> PushoverChannel:
    return PushoverChannel(SecretStr("app"), SecretStr("user"), transport=server.transport)


def test_telegram_message() -> None:
    server = Server(*[httpx.Response(200, json={"ok": True, "result": {}})] * 2)
    channel = telegram(server)
    channel.send("cześć", Urgency.QUIET)
    channel.send("uwaga", Urgency.NORMAL)
    quiet, loud = (json.loads(r.content) for r in server.requests)
    assert str(server.requests[0].url) == f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    assert quiet == {"chat_id": "42", "text": "cześć", "disable_notification": True}
    assert loud["disable_notification"] is False


@pytest.mark.parametrize(
    ("answer", "message", "permanent", "retry_after"),
    [
        (
            httpx.Response(401, json={"ok": False, "description": "Unauthorized"}),
            "Telegram odmówił: 401 Unauthorized",
            True,
            None,
        ),
        (
            httpx.Response(429, json={"ok": False, "parameters": {"retry_after": 30}}),
            "Telegram odmówił: 429",
            False,
            30,
        ),
        (httpx.Response(502, text="<html>"), "Telegram odmówił: 502", False, None),
        (httpx.Response(200, json=["?"]), "Telegram odmówił: 200", False, None),
        (
            httpx.ConnectError(f"https://api.telegram.org/bot{TOKEN}"),
            "brak odpowiedzi (ConnectError)",
            False,
            None,
        ),
    ],
)
def test_telegram_errors(
    answer: httpx.Response | Exception, message: str, permanent: bool, retry_after: int | None
) -> None:
    with pytest.raises(DeliveryError) as caught:
        telegram(Server(answer)).send("x", Urgency.NORMAL)
    assert str(caught.value) == message
    assert (caught.value.permanent, caught.value.retry_after) == (permanent, retry_after)


def test_token_never_reaches_the_logs(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    server = Server(httpx.Response(200, json={"ok": True, "result": {}}))
    telegram(server).send("x", Urgency.NORMAL)
    assert "api.telegram.org" in caplog.text  # httpx zapisał zapytanie
    assert TOKEN not in caplog.text


def test_phone_alarm_repeats_until_confirmed() -> None:
    server = Server(httpx.Response(200, json={"status": 1}))
    pushover(server).send("BLOKADA", Urgency.CRITICAL)
    form = {k: v[0] for k, v in parse_qs(server.requests[0].content.decode()).items()}
    assert form == {
        "token": "app",
        "user": "user",
        "title": "AUREX Bots: alarm",
        "message": "BLOKADA",
        "priority": "2",
        "retry": "60",
        "expire": "3000",
    }


def test_pushover_errors() -> None:
    bad_user = httpx.Response(400, json={"status": 0, "errors": ["user identifier is invalid"]})
    channel = pushover(Server(bad_user, httpx.Response(500)))
    with pytest.raises(DeliveryError, match="400 user identifier is invalid") as caught:
        channel.send("x", Urgency.CRITICAL)
    assert caught.value.permanent
    with pytest.raises(DeliveryError, match="500") as caught:
        channel.send("x", Urgency.CRITICAL)
    assert not caught.value.permanent


def secrets(directory: Path, **files: str) -> Path:
    for name, value in files.items():
        path = directory / name.replace("_", "-")
        path.write_text(value + "\n", encoding="utf-8")
        path.chmod(0o600)
    return directory


def test_channels_follow_the_secrets_that_exist(tmp_path: Path) -> None:
    secrets(tmp_path, telegram_token=TOKEN, telegram_chat_id="42")
    assert [c.name for c in load_channels(tmp_path)] == ["telegram"]
    secrets(tmp_path, pushover_token="a", pushover_user="b")  # noqa: S106 - wartość testowa
    assert [c.name for c in load_channels(tmp_path)] == ["telegram", "telefon"]


@pytest.mark.parametrize(
    ("files", "message"),
    [
        ({}, "nie ma sekretów"),
        ({"telegram_token": TOKEN}, "telegram-chat-id"),
        ({"pushover_user": "b"}, "pushover-token"),
        ({"telegram_token": " ", "telegram_chat_id": "42"}, "jest pusty"),
    ],
)
def test_incomplete_secrets_are_an_error(
    tmp_path: Path, files: dict[str, str], message: str
) -> None:
    with pytest.raises(ConfigurationError, match=message):
        load_channels(secrets(tmp_path, **files))


def test_secret_readable_by_others_is_refused(tmp_path: Path) -> None:
    secrets(tmp_path, telegram_token=TOKEN, telegram_chat_id="42")
    (tmp_path / "telegram-token").chmod(0o644)
    with pytest.raises(ConfigurationError, match="chmod 600") as caught:
        load_channels(tmp_path)
    assert TOKEN not in str(caught.value)
    with pytest.raises(ConfigurationError, match="Brak katalogu"):
        load_channels(tmp_path / "nie-ma")
