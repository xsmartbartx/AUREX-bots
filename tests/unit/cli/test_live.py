"""Programy bota i strażnika na sztucznym strumieniu cen i nagranych odpowiedziach REST."""

from __future__ import annotations

import asyncio
import io
import json
from collections.abc import AsyncGenerator, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest

from aurex_bots.cli.context import Context
from aurex_bots.cli.live import CandleFeed, daily_turnover, run_feed
from aurex_bots.cli.main import main
from aurex_bots.core import Candle, ConfigurationError, FixedClock, Quote
from aurex_bots.integration.kraken import (
    Connected,
    Disconnected,
    KrakenApiError,
    KrakenRestClient,
    Subscription,
)
from aurex_bots.integration.kraken.ws_messages import SubscriptionResult, parse_ws_message
from aurex_bots.ledger import Ledger
from tests import factories as f

ROOT = Path(__file__).resolve().parents[3]
FIXTURES = ROOT / "tests" / "fixtures" / "kraken"
NOW = datetime(2026, 12, 21, 13, 0, tzinfo=UTC)
TICKER = (FIXTURES / "ws_v2_messages.jsonl").read_text(encoding="utf-8").splitlines()[4]


def handler(request: httpx.Request) -> httpx.Response:
    if request.url.path.endswith("AssetPairs"):
        return httpx.Response(200, content=(FIXTURES / "asset_pairs.json").read_bytes())
    today = datetime(2026, 12, 21, tzinfo=UTC)
    days = [today - timedelta(days=d) for d in range(200, -1, -1)]
    rows = [[int(day.timestamp()), *["50000"] * 5, "100", 10] for day in days]
    return httpx.Response(200, json={"error": [], "result": {"XXBTZUSD": rows, "last": 0}})


class FakeWs:
    events_to_send: Sequence[Any] = (
        Connected(url="ws://test", at=NOW),
        parse_ws_message(TICKER, received_at=NOW),
        Disconnected(reason="test", at=NOW, attempt=1),
    )

    def __init__(self, subscriptions: Sequence[Subscription]) -> None:
        self.subscriptions = subscriptions

    async def events(self) -> AsyncGenerator[Any]:
        for event in self.events_to_send:
            yield event


@pytest.fixture
def ctx() -> Context:
    return Context(
        clock=FixedClock(NOW),
        rest_factory=lambda: KrakenRestClient(
            transport=httpx.MockTransport(handler), min_interval_s=0
        ),
        ws_factory=FakeWs,  # type: ignore[arg-type]
        out=io.StringIO(),
    )


def output(ctx: Context) -> str:
    return ctx.out.getvalue()  # type: ignore[attr-defined,no-any-return]


@pytest.fixture
def bot_args(tmp_path: Path) -> list[str]:
    example = (ROOT / "config/bots/trend-btc-01.example.yaml").read_text(encoding="utf-8")
    bot = tmp_path / "bot.yaml"
    bot.write_text(example.replace("lifecycle: draft", "lifecycle: paper"), encoding="utf-8")
    return ["--bot", str(bot), "--dir", str(tmp_path / "paper")]


@pytest.fixture
def market_args(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[str]:
    monkeypatch.chdir(ROOT)
    pairs = tmp_path / "pairs.json"
    answer = json.loads((FIXTURES / "asset_pairs.json").read_text(encoding="utf-8"))
    pairs.write_text(json.dumps(answer["result"]), encoding="utf-8")
    return ["--pairs", str(pairs)]


def test_bot_and_watchdog_programs(
    ctx: Context, bot_args: list[str], market_args: list[str], tmp_path: Path
) -> None:
    assert main(["paper", "run", *bot_args, *market_args], ctx) == 0
    assert "Bot zatrzymany: koniec strumienia cen" in output(ctx)
    directory = tmp_path / "paper" / "trend-btc-01"
    with Ledger(directory / "ledger.sqlite", ctx.clock) as ledger:
        kinds = [e.kind.value for e in ledger.events()]
    assert (kinds[0], kinds[-1]) == ("bot_started", "bot_stopped")

    halt = ["paper", "halt", *bot_args, "--level", "3", "--reason", "ćwiczenie"]
    assert main(halt, ctx) == 0
    assert main(["watchdog", "run", *bot_args, *market_args], ctx) == 0
    assert "Strażnik zatrzymany: koniec strumienia cen" in output(ctx)
    assert main(["paper", "run", *bot_args, *market_args], ctx) == 0
    assert "blokada konta FLATTEN" in output(ctx)


def test_halt_needs_an_existing_bot(ctx: Context, bot_args: list[str]) -> None:
    assert main(["paper", "halt", *bot_args, "--level", "2", "--reason", "x"], ctx) == 1
    assert "Bot nie był jeszcze uruchamiany" in output(ctx)


def test_bot_outside_the_paper_stage_does_not_start(
    ctx: Context, market_args: list[str], tmp_path: Path
) -> None:
    example = str(ROOT / "config/bots/trend-btc-01.example.yaml")
    run = ["paper", "run", "--bot", example, "--dir", str(tmp_path), *market_args]
    assert main(run, ctx) == 1
    assert "etapie draft, a nie paper" in output(ctx)


def feed(ctx: Context, seconds: float | None) -> tuple[str, list[Quote], int]:
    quotes: list[Quote] = []
    ticks = 0

    async def tick() -> None:
        nonlocal ticks
        ticks += 1

    reason = asyncio.run(
        run_feed(ctx, "BTC/USD.KRAKEN", on_quote=quotes.append, on_tick=tick, seconds=seconds)
    )
    return reason, quotes, ticks


def test_ticks_continue_without_prices(ctx: Context) -> None:
    class Silent(FakeWs):
        async def events(self) -> AsyncGenerator[Any]:
            await asyncio.sleep(60)
            yield None

    ctx.ws_factory = Silent  # type: ignore[assignment]
    reason, quotes, ticks = feed(ctx, 1.2)
    assert (reason, quotes) == ("koniec zaplanowanego czasu", [])
    assert ticks == 2


def test_rejected_subscription_ends_the_program(ctx: Context) -> None:
    class Rejected(FakeWs):
        events_to_send = (
            SubscriptionResult(
                channel="ticker", symbol="BTC/USD", success=False, error="odmowa", received_at=NOW
            ),
        )

    ctx.ws_factory = Rejected  # type: ignore[assignment]
    with pytest.raises(KrakenApiError, match="odmowa"):
        feed(ctx, None)


def candle(day: int, volume: str = "2") -> Candle:
    price = Decimal(100)
    return Candle(
        instrument_id=f.BTC,
        interval=86_400,
        start=datetime(2026, 12, day, tzinfo=UTC),
        open=price,
        high=price,
        low=price,
        close=price,
        volume=Decimal(volume),
    )


def test_candle_feed_asks_after_midnight_and_retries(ctx: Context) -> None:
    clock = FixedClock(datetime(2026, 12, 21, 23, 59, tzinfo=UTC))
    ctx.clock = clock
    answers: list[Any] = [
        KrakenApiError(["EService:Busy"]),
        [candle(20)],
        [candle(20), candle(21)],
    ]
    calls = 0

    def fetch() -> Sequence[Candle]:
        nonlocal calls
        calls += 1
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer  # type: ignore[no-any-return]

    async def scenario() -> list[Candle]:
        source = CandleFeed(ctx, fetch, last=candle(20))
        assert await source.poll() == []
        assert calls == 0  # dzień jeszcze trwa
        clock.advance(timedelta(minutes=1, seconds=5))
        received: list[Candle] = []
        for _ in range(3):
            assert await source.poll() == []
            await asyncio.sleep(0.05)
            received += await source.poll()
            assert await source.poll() == []  # przerwa przed ponowieniem
            clock.advance(timedelta(seconds=15))
        await source.aclose()
        return received

    assert [c.start.day for c in asyncio.run(scenario())] == [21]
    assert calls == 3
    assert "nie udało się pobrać świec" in output(ctx)


def test_turnover_uses_recent_days() -> None:
    candles = [candle(1, "1000"), candle(2, "2"), candle(3, "4")]
    assert daily_turnover(candles, days=2) == 300
    with pytest.raises(ConfigurationError, match="Brak świec"):
        daily_turnover([])
