"""Atrapa Alpaki dla próby kontenerów: tysiące zmyślonych spółek, jedno konto, prawdziwy HTTP.

Zegar giełdy jest przesunięty o tyle samo co w programach (``TRIAL_SHIFT``, w sekundach).
Atrapa udaje też Telegram i Pushover: wiadomości do właściciela wypisuje w swoim logu, a to, co on
pisze do bota, przyjmuje pod ``/trial/said``. Odpowiada pod prawdziwymi nazwami, ale tylko w sieci
próby, z własnym certyfikatem.
"""

from __future__ import annotations

import json
import os
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
import numpy as np
import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route
from tests.unit.stocks.fake_alpaca import FakeAlpaca

NEW_YORK = ZoneInfo("America/New_York")
SHIFT = timedelta(seconds=float(os.environ.get("TRIAL_SHIFT", "0")))
PAGE = 10_000
NAMES = ("paper-api.alpaca.markets", "data.alpaca.markets", "api.telegram.org", "api.pushover.net")
TRUST = Path("/trial/trust/cert")
_LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"


def shifted_now() -> datetime:
    return datetime.now(UTC) + SHIFT


def company(index: int) -> str:
    letters = ""
    for _ in range(4):
        index, rest = divmod(index, len(_LETTERS))
        letters = _LETTERS[rest] + letters
    return letters


class Exchange(FakeAlpaca):
    """Tyle spółek i świec, ile oddaje prawdziwa Alpaca; ceny są losowe, ale powtarzalne."""

    def __init__(self, companies: int, today: date) -> None:
        super().__init__()
        self.symbols = ["SPY", *(company(i) for i in range(companies))]
        self.column = {s: i for i, s in enumerate(self.symbols)}
        days = (today - timedelta(days=700) + timedelta(days=i) for i in range(700))
        self.days = [d for d in days if d.weekday() < 5]
        self.random = np.random.default_rng(7)
        moves = self.random.normal(0.0004, 0.02, (len(self.days), len(self.symbols)))
        moves[:, 0] = 0.001
        self.close = np.round(50 * np.exp(np.cumsum(moves, axis=0)), 2).clip(1)
        self.volume = self.random.lognormal(13, 1.5, self.close.shape).round()
        for i, symbol in enumerate(self.symbols):
            price = Decimal(f"{self.close[-1, i]:.2f}")
            self.quotes[symbol] = (price - Decimal("0.01"), price + Decimal("0.01"))
        self.moved_at = shifted_now()
        self.said: list[str] = []

    def add_order(self, symbol: str, side: str, quantity: str, **extra: Any) -> dict[str, Any]:
        """Alpaca nigdy nie powtarza numerów, więc atrapa też nie, nawet po restarcie."""
        return super().add_order(symbol, side, quantity, **{"id": f"order-{uuid4()}", **extra})

    def follow(self) -> None:
        self.now = shifted_now()
        local = self.now.astimezone(NEW_YORK)
        self.is_open = local.weekday() < 5 and "09:30" <= f"{local:%H:%M}" < "16:00"
        if self.is_open and self.now - self.moved_at > timedelta(seconds=20):
            self.moved_at = self.now
            for symbol in self.positions:
                move = Decimal(f"{1 + self.random.normal(0.0003, 0.002):.5f}")
                self.quote(symbol, f"{self.quotes[symbol][0] * move:.2f}")
        self.match()

    def _clock(self) -> dict[str, Any]:
        local = self.now.astimezone(NEW_YORK)
        opens = local.replace(hour=9, minute=30, second=0, microsecond=0)
        while opens <= local or opens.weekday() >= 5:
            opens += timedelta(days=1)
        closes = local.replace(hour=16, minute=0, second=0, microsecond=0)
        if not self.is_open:
            closes = opens.replace(hour=16, minute=0)
        times = {"next_open": opens.isoformat(), "next_close": closes.isoformat()}
        return super()._clock() | times

    def _message(self, request: httpx.Request) -> httpx.Response | None:
        """Telegram i Pushover; ``None``, gdy to zapytanie do Alpaki."""
        path = request.url.path
        if path == "/trial/said":
            self.said.append(request.content.decode())
        elif path.endswith("/getUpdates"):
            chat = {"id": 1, "first_name": "Właściciel"}
            updates = [{"message": {"chat": chat, "text": text}} for text in self.said]
            return httpx.Response(200, json={"ok": True, "result": updates})
        elif path.endswith("/sendMessage"):
            print(
                f"Telegram {path.split(':')[0]}: {json.loads(request.content)['text']}", flush=True
            )
        elif path == "/1/messages.json":
            print(f"Pushover: {parse_qs(request.content.decode())['message'][0]}", flush=True)
        else:
            return None
        return httpx.Response(200, json={"ok": True, "status": 1, "result": {}})

    def handle(self, request: httpx.Request) -> httpx.Response:
        if (answer := self._message(request)) is not None:
            return answer
        self.follow()
        if request.url.path == "/v2/assets":
            flags = {"tradable": True, "fractionable": True, "shortable": True}
            return httpx.Response(
                200,
                json=[
                    {"symbol": s, "name": f"Przykład {s} Inc. Common Stock", "exchange": "NASDAQ"}
                    | {"status": "active", **flags}
                    for s in self.symbols
                ],
            )
        if request.url.path == "/v2/stocks/bars":
            return self._bars(request.url.params)
        return super().handle(request)

    def _bars(self, params: httpx.QueryParams) -> httpx.Response:
        rows = [i for i, d in enumerate(self.days) if params["start"] <= f"{d}" <= params["end"]]
        wanted = [(s, r) for s in params["symbols"].split(",") for r in rows]
        start = int(params.get("page_token", "0"))
        found: dict[str, list[dict[str, Any]]] = {}
        for symbol, row in wanted[start : start + PAGE]:
            price = float(self.close[row, self.column[symbol]])
            volume = float(self.volume[row, self.column[symbol]])
            bar = {"t": f"{self.days[row]}T05:00:00Z", "o": price, "h": price, "l": price}
            found.setdefault(symbol, []).append({**bar, "c": price, "v": volume, "n": 1, "vw": 1})
        more = start + PAGE < len(wanted)
        token = str(start + PAGE) if more else None
        return httpx.Response(200, json={"bars": found, "next_page_token": token})


def app(exchange: Exchange) -> Starlette:
    async def forward(request: Request) -> Response:
        inner = httpx.Request(request.method, str(request.url), content=await request.body())
        answer = exchange.handle(inner)
        return Response(answer.content, answer.status_code, media_type="application/json")

    methods = ["GET", "POST", "PATCH", "DELETE"]
    return Starlette(routes=[Route("/{path:path}", forward, methods=methods)])


def certificate() -> tuple[str, str]:
    """Certyfikat dla programów z próby i klucz do niego; zwraca ścieżki obu plików.

    Klucz jest stały i jawny, żeby certyfikat przetrwał restart atrapy. Ufają mu tylko kontenery
    próby.
    """
    key = ec.derive_private_key(20261224, ec.SECP256R1())
    if not TRUST.exists():
        name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "atrapa")])
        now = datetime.now(UTC)
        made = (
            x509.CertificateBuilder(name, name, key.public_key(), x509.random_serial_number())
            .not_valid_before(now - timedelta(days=1))
            .not_valid_after(now + timedelta(days=30))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(n) for n in NAMES]), False)
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), True)
            .sign(key, hashes.SHA256())
        )
        draft = TRUST.with_suffix(".new")
        draft.write_bytes(made.public_bytes(serialization.Encoding.PEM))
        draft.rename(TRUST)
    private = Path("/tmp/key")  # noqa: S108 - osobny kontener
    private.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return str(TRUST), str(private)


if __name__ == "__main__":
    today = shifted_now().astimezone(NEW_YORK).date()
    size = int(os.environ.get("TRIAL_COMPANIES", "8000"))
    exchange = Exchange(size, today)
    cert, key = certificate()
    uvicorn.run(
        app(exchange),
        host="0.0.0.0",  # noqa: S104
        port=443,
        log_level="warning",
        ssl_certfile=cert,
        ssl_keyfile=key,
    )
