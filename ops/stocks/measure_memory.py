"""Pomiar pamięci bota na akcje i strażnika na atrapie Alpaki o wielkości prawdziwego rynku.

Uruchamia prawdziwe komendy ``stocks run`` i ``stocks watchdog``, ale zegar przeskakuje przerwy,
a odpowiedzi Alpaki powstają w tym samym procesie. Z siecią się nie łączy. Uruchomienie w
obrazie, z tymi samymi ograniczeniami co na serwerze, opisuje docs/stocks.md.
"""

from __future__ import annotations

import argparse
import sys
import tempfile
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import numpy as np
import yaml
from tests.unit.stocks.fake_alpaca import FakeAlpaca, FakeTime

from aurex_bots.cli.context import Context
from aurex_bots.cli.main import main

NEW_YORK = ZoneInfo("America/New_York")
MONDAY = date(2024, 1, 15)
PAGE = 10_000
_LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"


class BigAlpaca(FakeAlpaca):
    """Tyle spółek i świec, ile oddaje prawdziwa Alpaca; ceny są losowe, ale powtarzalne."""

    def __init__(self, companies: int) -> None:
        super().__init__()
        self.symbols = ["SPY", *(_name(i) for i in range(companies))]
        self.column = {s: i for i, s in enumerate(self.symbols)}
        days = (MONDAY - timedelta(days=700) + timedelta(days=i) for i in range(720))
        self.days = [d for d in days if d.weekday() < 5]
        random = np.random.default_rng(7)
        moves = random.normal(0.0004, 0.02, (len(self.days), len(self.symbols)))
        moves[:, 0] = 0.001
        self.close = np.round(50 * np.exp(np.cumsum(moves, axis=0)), 2).clip(1)
        self.volume = random.lognormal(13, 1.5, self.close.shape).round()
        for i, symbol in enumerate(self.symbols):
            self.quote(symbol, f"{self.close[-1, i]:.2f}")

    def handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v2/assets":
            flags = {"tradable": True, "fractionable": True, "shortable": True}
            return httpx.Response(
                200,
                json=[
                    {"symbol": s, "name": f"Spółka {s} Inc. Common Stock", "exchange": "NASDAQ"}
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


class Clock:
    """Czas nowojorski od poniedziałku; w nocy i w weekend ``sleep`` przesuwa go tak samo."""

    def __init__(self, alpaca: BigAlpaca, start: str) -> None:
        self.alpaca = alpaca
        self.time = FakeTime(on_sleep=self.follow)
        self.start = datetime.fromisoformat(f"{MONDAY}T{start}").replace(tzinfo=NEW_YORK)
        self.follow()

    def now(self) -> datetime:
        return (self.start + timedelta(seconds=self.time.now - 1000)).astimezone(UTC)

    def follow(self) -> None:
        local = self.now().astimezone(NEW_YORK)
        self.alpaca.now = self.now()
        self.alpaca.is_open = local.weekday() < 5 and "09:30" <= f"{local:%H:%M}" < "16:00"


def _name(index: int) -> str:
    letters = ""
    for _ in range(4):
        index, rest = divmod(index, len(_LETTERS))
        letters = _LETTERS[rest] + letters
    return letters


def _megabytes(field: str) -> int:
    for line in Path("/proc/self/status").read_text(encoding="ascii").splitlines():
        if line.startswith(field):
            return int(line.split()[1]) // 1024
    return 0


def _cgroup(name: str) -> str:
    path = Path("/sys/fs/cgroup") / name
    return path.read_text(encoding="ascii").strip() if path.exists() else "?"


def measure(program: str, companies: int, hours: float) -> int:
    empty = _megabytes("VmRSS")
    alpaca = BigAlpaca(companies)
    fake = _megabytes("VmRSS") - empty
    clock = Clock(alpaca, "08:40")
    with tempfile.TemporaryDirectory(dir="data") as directory:
        config = yaml.safe_load(
            Path("config/bots/stocks-paper-01.example.yaml").read_text(encoding="utf-8")
        )
        bot = Path(directory) / "bot.yaml"
        bot.write_text(yaml.safe_dump(config | {"lifecycle": "paper"}), encoding="utf-8")
        context = Context(
            clock=clock,
            trading_factory=lambda _keys: alpaca.trading(clock.time),
            data_factory=lambda _keys: alpaca.data(clock.time),
            sleep=clock.time.sleep,
            monotonic=clock.time.monotonic,
        )
        argv = ["stocks", program, "--bot", str(bot), "--dir", directory]
        code = main([*argv, "--secrets", "brak", "--seconds", str(hours * 3600)], context)
    print(f"\n{program}: spółek {companies}, godzin {hours:g}, pozycji {len(alpaca.positions)}")
    print(f"program przed startem: {empty} MB, dane atrapy: {fake} MB")
    print(f"proces z atrapą: teraz {_megabytes('VmRSS')} MB, najwięcej {_megabytes('VmHWM')} MB")
    peak = _cgroup("memory.peak")
    print(f"kontener z atrapą: najwięcej {int(peak) // 2**20 if peak.isdigit() else '?'} MB")
    print(f"limit: {_cgroup('memory.max')}, zdarzenia: {_cgroup('memory.events').split()}")
    return code


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("program", choices=["run", "watchdog"])
    parser.add_argument("--companies", type=int, default=8000)
    parser.add_argument("--hours", type=float, default=50)
    chosen = parser.parse_args()
    sys.exit(measure(chosen.program, chosen.companies, chosen.hours))
