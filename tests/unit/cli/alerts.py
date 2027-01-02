"""Podstawione serwery alertów i sekrety do nich."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import httpx


class AlertServer:
    """Telegram i Pushover w jednym: zapamiętuje treść, odpowiada, że wszystko w porządku."""

    def __init__(self) -> None:
        self.telegram: list[str] = []
        self.phone: list[str] = []
        self.updates: list[dict[str, Any]] = []
        self.status = 200

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("getUpdates"):
            return httpx.Response(200, json={"ok": True, "result": self.updates})
        if request.url.host == "api.telegram.org":
            self.telegram.append(json.loads(request.content)["text"])
            return httpx.Response(self.status, json={"ok": self.status == 200, "result": {}})
        self.phone.append(parse_qs(request.content.decode())["message"][0])
        return httpx.Response(200, json={"status": 1})


def write_alert_secrets(directory: Path) -> Path:
    directory.mkdir()
    for name in ("telegram-token", "telegram-chat-id", "pushover-token", "pushover-user"):
        (directory / name).write_text("x1", encoding="utf-8")
        (directory / name).chmod(0o600)
    return directory
