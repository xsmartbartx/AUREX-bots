"""Programy bota i strażnika na sztucznym strumieniu cen i nagranych odpowiedziach REST."""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import sqlite3
from collections.abc import AsyncGenerator, Iterable, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest
from prometheus_client import generate_latest

from aurex_bots.cli.context import Context
from aurex_bots.cli.live import CandleFeed, daily_turnover, run_feed
from aurex_bots.cli.main import main
from aurex_bots.cli.observe import bot_readings, metrics_address
from aurex_bots.core import Candle, ConfigurationError, FixedClock, Initiator, Quote
from aurex_bots.integration.kraken import (
    Connected,
    Disconnected,
    KrakenApiError,
    KrakenRestClient,
    Subscription,
)
from aurex_bots.integration.kraken.ws_messages import SubscriptionResult, parse_ws_message
from aurex_bots.ledger import Ledger
from aurex_bots.monitoring import MetricsServer, Reading
from tests import factories as f
from tests.unit.paper.helpers import BOT, CONFIG, OPEN, Rig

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


@pytest.fixture
def alerts(ctx: Context) -> AlertServer:
    server = AlertServer()
    ctx.alert_transport = httpx.MockTransport(server)
    return server


@pytest.fixture
def secrets(tmp_path: Path) -> Path:
    directory = tmp_path / "secrets"
    directory.mkdir()
    for name in ("telegram-token", "telegram-chat-id", "pushover-token", "pushover-user"):
        (directory / name).write_text("x1", encoding="utf-8")
        (directory / name).chmod(0o600)
    return directory


@pytest.fixture
def program_args(bot_args: list[str], market_args: list[str]) -> list[str]:
    return [*bot_args, *market_args]


def test_programs_send_alerts_and_expose_metrics(
    ctx: Context,
    alerts: AlertServer,
    secrets: Path,
    program_args: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    published: list[str] = []
    update = MetricsServer.update

    def spy(self: MetricsServer, readings: Iterable[Reading]) -> None:
        update(self, readings)
        published.append(generate_latest(self).decode())

    monkeypatch.setattr(MetricsServer, "update", spy)
    observe = ["--secrets", str(secrets), "--metrics", "127.0.0.1:0"]
    assert main(["paper", "run", *program_args, *observe], ctx) == 0
    assert "Alerty: telegram, telefon" in output(ctx)
    text = "\n".join(alerts.telegram)
    assert text.startswith("Bot trend-btc-01 (pieniądze na niby)\n13:00 UTC  Bot uruchomiony")
    assert "Bot zatrzymany: koniec strumienia cen" in text
    assert alerts.phone == []
    assert 'aurex_open_orders{bot="trend-btc-01",role="bot"} 0.0' in published[-1]
    assert 'aurex_alert_channel_failing{bot="trend-btc-01",channel="telefon"' in published[-1]

    alerts.telegram.clear()
    assert main(["watchdog", "run", *program_args, *observe], ctx) == 0
    assert "Strażnik zatrzymany: koniec strumienia cen" in "\n".join(alerts.telegram)
    assert 'aurex_bot_silence_seconds{bot="trend-btc-01",role="watchdog"} 0.0' in published[-1]


def test_bot_readings_follow_the_account(tmp_path: Path) -> None:
    rig = Rig(tmp_path)

    def read() -> dict[str, Any]:
        readings = bot_readings(rig.session, CONFIG)
        return {" ".join((r.name, *r.labels.values())): r.value for r in readings}

    assert "aurex_equity" not in read()  # nie ma jeszcze ceny
    rig.tick()
    rig.day(OPEN)
    rig.clock.advance(timedelta(seconds=7))
    start = read()
    assert start["aurex_quote_age_seconds"] == 7
    assert start["aurex_position"] == rig.position > 0
    assert start["aurex_open_orders"] == 1  # stop-loss
    assert start["aurex_exposure"] == rig.position * 100_000
    share = start["aurex_exposure"] / start["aurex_equity"] * 100
    assert start["aurex_limit_used_ratio wartość pozycji"] == share / 25

    rig.tick(95_000)
    after = read()
    state = rig.session.venue.state()
    equity = state.cash + state.position * 95_000
    assert after["aurex_equity"] == equity
    # Bot ma limity 2% dziennie i 10% obsunięcia.
    assert rig.session.host.baseline is not None
    day_start, peak = rig.session.host.baseline
    assert after["aurex_limit_used_ratio dzienna strata"] == (1 - equity / day_start) * 100 / 2
    assert after["aurex_limit_used_ratio obsunięcie"] == (1 - equity / peak) * 100 / 10
    assert after["aurex_kill_switch_level"] == 0
    rig.session.host.kill_switch.pause_bot(BOT, trigger="x", initiator=Initiator.USER_CONSOLE)
    assert read()["aurex_kill_switch_level"] == 1
    rig.session.close()


def test_broken_monitoring_does_not_stop_the_bot(
    ctx: Context, bot_args: list[str], market_args: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: object) -> None:
        raise ZeroDivisionError

    monkeypatch.setattr("aurex_bots.cli.live.bot_readings", broken)
    assert main(["paper", "run", *bot_args, *market_args, "--metrics", "127.0.0.1:0"], ctx) == 0
    text = output(ctx)
    assert "Wskaźniki nie działają (ZeroDivisionError), bot pracuje dalej" in text
    assert "Bot zatrzymany: koniec strumienia cen" in text


def test_trial_alarm(ctx: Context, alerts: AlertServer, secrets: Path) -> None:
    assert main(["alerts", "test", "--secrets", str(secrets)], ctx) == 0
    assert len(alerts.telegram) == len(alerts.phone) == 1
    alerts.status = 403
    assert main(["alerts", "test", "--secrets", str(secrets)], ctx) == 1
    assert "telegram: NIE DZIAŁA (Telegram odmówił: 403)" in output(ctx)


def test_finding_the_telegram_chat(ctx: Context, alerts: AlertServer, secrets: Path) -> None:
    command = ["alerts", "telegram-chats", "--secrets", str(secrets)]
    assert main(command, ctx) == 0
    assert "Napisz do swojego bota" in output(ctx)
    alerts.updates = [{"message": {"chat": {"id": 42, "first_name": "Ala"}}}, {"edited": {}}]
    assert main(command, ctx) == 0
    assert "42  Ala" in output(ctx)
    (secrets / "telegram-token").unlink()
    assert main(command, ctx) == 1


def test_metrics_address() -> None:
    assert metrics_address("127.0.0.1:9101") == ("127.0.0.1", 9101)
    with pytest.raises(argparse.ArgumentTypeError):
        metrics_address("9101")


def test_backup_and_detection_of_a_cut_ledger(
    ctx: Context, program_args: list[str], bot_args: list[str], tmp_path: Path
) -> None:
    copies = tmp_path / "kopie"
    command = ["paper", "backup", *bot_args, "--out", str(copies)]
    assert main(command, ctx) == 1
    assert "Brak dziennika bota" in output(ctx)
    assert main(["paper", "run", *program_args], ctx) == 0
    assert main(command, ctx) == 0
    assert main(command, ctx) == 1  # ta sama chwila, kopia już jest
    copy = copies / "20261221T130000Z" / "ledger.sqlite"
    ledger = tmp_path / "paper" / "trend-btc-01" / "ledger.sqlite"
    verify = ["ledger", "verify", "--ledger", str(ledger), "--copy", str(copy)]
    assert main(verify, ctx) == 0
    assert "Zawiera całą kopię" in output(ctx)
    with sqlite3.connect(ledger) as db:
        db.execute("DROP TRIGGER events_no_delete")
        db.execute("DELETE FROM events WHERE seq = (SELECT MAX(seq) FROM events)")
    assert main(verify[:-2], ctx) == 0  # sam łańcuch wygląda na nienaruszony
    assert main(verify, ctx) == 1
    assert "brakuje wpisów z kopii" in output(ctx)
    assert main([*verify[:-1], str(tmp_path / "nie-ma")], ctx) == 1
