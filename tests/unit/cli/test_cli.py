from __future__ import annotations

import io
import json
import sqlite3
from collections.abc import AsyncGenerator, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest

from aurex_bots.cli.main import Context, instrument_arg, main, utc_arg
from aurex_bots.core import Candle, FixedClock
from aurex_bots.integration.kraken import Connected, Disconnected, KrakenRestClient, Subscription
from aurex_bots.integration.kraken.ws_messages import (
    Heartbeat,
    SubscriptionResult,
    parse_ws_message,
)
from aurex_bots.market_data import MarketStore
from aurex_bots.market_data.candles import resample
from tests.unit.ledger.helpers import write_two_days

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "kraken"
ROOT = Path(__file__).resolve().parents[3]
NOW = datetime(2026, 12, 21, 13, 0, tzinfo=UTC)
TICKER = (FIXTURES / "ws_v2_messages.jsonl").read_text(encoding="utf-8").splitlines()[4]


def handler(request: httpx.Request) -> httpx.Response:
    endpoint = request.url.path.rsplit("/", 1)[-1]
    if endpoint == "Trades" and request.url.params.get("since") != "1797843600000000000":
        last = request.url.params.get("since")
        return httpx.Response(200, json={"error": [], "result": {"XXBTZUSD": [], "last": last}})
    files = {
        "AssetPairs": "asset_pairs.json",
        "OHLC": "ohlc_60.json",
        "Trades": "trades.json",
        "Ticker": "ticker.json",
    }
    return httpx.Response(200, content=(FIXTURES / files[endpoint]).read_bytes())


class FakeWs:
    def __init__(self, subscriptions: Sequence[Subscription]) -> None:
        self.subscriptions = subscriptions

    async def events(self) -> AsyncGenerator[Any]:
        yield Connected(url="ws://test", at=NOW)
        yield Heartbeat(received_at=NOW)
        yield parse_ws_message(TICKER, received_at=NOW)
        yield parse_ws_message(TICKER, received_at=NOW)
        yield Disconnected(reason="test", at=NOW, attempt=1)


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


def test_args() -> None:
    assert instrument_arg("btc/usd") == "BTC/USD.KRAKEN"
    assert instrument_arg("ETH/USD.KRAKEN") == "ETH/USD.KRAKEN"
    assert utc_arg("2026-10-01") == datetime(2026, 10, 1, tzinfo=UTC)
    assert utc_arg("2026-10-01T02:00:00+02:00") == datetime(2026, 10, 1, tzinfo=UTC)


def test_instruments_and_costs(ctx: Context, tmp_path: Path) -> None:
    pairs = tmp_path / "pairs.json"
    fees = ["--fees", str(ROOT / "config/fees/kraken-spot.yaml")]
    assert main(["kraken", "instruments", "--out", str(pairs), *fees], ctx) == 0
    assert "BTC/USD.KRAKEN" in output(ctx)
    assert "Zapisano 3 par" in output(ctx)
    assert pairs.exists()
    tail = ["--notional", "1000", "--adv", "100000000", *fees]
    tail += ["--assumptions", str(ROOT / "config/costs/kraken-spot.example.yaml")]
    assert main(["costs", "--instrument", "BTC/USD", *tail], ctx) == 0
    assert "w obie strony" in output(ctx)
    assert "sprawdzony 2026-12-21" in output(ctx)
    assert main(["costs", "--instrument", "SOL/USD", *tail], ctx) == 1


def test_history_pipeline(ctx: Context, tmp_path: Path) -> None:
    db = tmp_path / "market.duckdb"
    base = ["--db", str(db), "history"]
    assert main([*base, "fetch-ohlc", "--instrument", "BTC/USD", "--interval", "60"], ctx) == 0
    assert "zapisano 4" in output(ctx)

    csv_dir = tmp_path / "ohlcvt"
    csv_dir.mkdir()
    start = int((NOW - timedelta(days=3)).timestamp())
    rows = [f"{start + h * 3600},100,101,99,100.5,1,3" for h in range(60)]
    (csv_dir / "XBTUSD_60.csv").write_text("\n".join(rows) + "\n", encoding="utf-8")
    assert main([*base, "import-ohlcvt", str(csv_dir), "--interval", "60"], ctx) == 0
    assert "zapisano 60" in output(ctx)
    assert main([*base, "import-ohlcvt", str(csv_dir), "--interval", "5"], ctx) == 1

    backfill = [*base, "backfill-trades", "--instrument", "BTC/USD", "--since",
                "2026-12-21T09:00:00", "--build", "60", "--restart"]  # fmt: skip
    assert main(backfill, ctx) == 0
    assert "3 nowych transakcji" in output(ctx)
    assert "zakończone" in output(ctx)

    report_dir = tmp_path / "reports"
    report = [*base, "report", "--instrument", "BTC/USD", "--days", "2", "--out", str(report_dir)]
    assert main(report, ctx) in {0, 2}
    data = json.loads((report_dir / "quality_BTC-USD_KRAKEN_60m.json").read_text("utf-8"))
    assert data["instrument_id"] == "BTC/USD.KRAKEN"
    assert main([*report[:-2], "--days", "30"], ctx) == 2

    parquet = tmp_path / "btc.parquet"
    assert (
        main([*base, "export-parquet", "--instrument", "BTC/USD", "--out", str(parquet)], ctx) == 0
    )
    with MarketStore(db) as store:
        assert store.count_candles("BTC/USD.KRAKEN", 3600) > 60
    assert parquet.exists()


def test_stream_and_calibration(ctx: Context) -> None:
    assert main(["kraken", "stream", "--instrument", "BTC/USD", "--seconds", "1"], ctx) == 0
    text = output(ctx)
    assert "połączono" in text
    assert "bid 100510.0" in text
    assert "rozłączono" in text
    assert (
        main(["kraken", "calibrate-spread", "--instrument", "BTC/USD", "--seconds", "1"], ctx) == 0
    )
    assert "mediana połowy spreadu" in output(ctx)


@pytest.mark.parametrize("command", ["stream", "calibrate-spread"])
def test_rejected_subscription_is_an_error(ctx: Context, command: str) -> None:
    class Rejecting(FakeWs):
        async def events(self) -> AsyncGenerator[Any]:
            yield Connected(url="ws://test", at=NOW)
            yield SubscriptionResult(
                channel="", symbol="FOO/BAR", success=False,
                error="Currency pair not supported FOO/BAR", received_at=NOW,
            )  # fmt: skip

    ctx.ws_factory = Rejecting  # type: ignore[assignment]
    assert main(["kraken", command, "--instrument", "FOO/BAR", "--seconds", "1"], ctx) == 1
    assert "Błąd: Currency pair not supported FOO/BAR" in output(ctx)


def test_calibration_without_quotes(ctx: Context) -> None:
    class Silent(FakeWs):
        async def events(self) -> AsyncGenerator[Any]:
            yield Heartbeat(received_at=NOW)

    ctx.ws_factory = Silent  # type: ignore[assignment]
    assert (
        main(["kraken", "calibrate-spread", "--instrument", "BTC/USD", "--seconds", "0.2"], ctx)
        == 1
    )


def test_record_fixtures(ctx: Context, tmp_path: Path) -> None:
    assert main(["kraken", "record-fixtures", "--out", str(tmp_path)], ctx) == 0
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "asset_pairs.json",
        "ohlc_60.json",
        "ticker.json",
        "trades.json",
    ]


def test_backtest_reads_only_research_period_and_writes_report(
    ctx: Context, tmp_path: Path
) -> None:
    start = datetime(2024, 1, 1, tzinfo=UTC)
    db = tmp_path / "market.duckdb"
    hourly = [
        Candle(
            instrument_id="BTC/USD.KRAKEN",
            interval=3600,
            start=start + timedelta(hours=hour),
            open=Decimal(1000 + hour),
            high=Decimal(1001 + hour),
            low=Decimal(1000 + hour),
            close=Decimal(1001 + hour),
            volume=Decimal(100),
        )
        for hour in range(60 * 24)
    ]
    with MarketStore(db) as store:
        store.upsert_candles(hourly, source="test")
        store.upsert_candles(resample(hourly, 86_400), source="test")
    study = tmp_path / "study.yaml"
    study.write_text(
        """
strategy: time_series_momentum
strategy_version: "0.1.0"
card: test
capital: 10000
research: { start: 2024-01-15, end: 2024-02-15 }
frozen: { start: 2024-02-15, end: 2024-03-01 }
base: { horizons_days: [1, 2, 3], atr_days: 2, stop_atr: 3 }
horizon_scales: [1]
stop_atr: [2, 3]
cscv_blocks: 2
bootstrap_samples: 1000
bootstrap_seed: 1
criteria: { min_dsr: 0.95, max_pbo: 0.25, min_trades: 200 }
""",
        encoding="utf-8",
    )
    out = tmp_path / "reports" / "backtest.md"
    pairs = tmp_path / "pairs.json"
    fees = str(ROOT / "config/fees/kraken-spot.yaml")
    assert main(["kraken", "instruments", "--out", str(pairs), "--fees", fees], ctx) == 0
    command = [
        *("--db", str(db), "backtest", "--study", str(study), "--out", str(out)),
        *("--bot", str(ROOT / "config/bots/trend-btc-01.example.yaml")),
        *("--policy", str(ROOT / "config/risk-policy.yaml")),
        *("--fees", fees),
        *("--assumptions", str(ROOT / "config/costs/kraken-spot.example.yaml")),
        *("--pairs", str(pairs)),
    ]
    assert main(command, ctx) == 0
    # 45 dni do 15.02, a nie 60: okres zamrożony nie został przeczytany.
    assert "45 świec dziennych, 1080 godzinowych" in output(ctx)
    assert "nie przechodzi bramki B2" in out.read_text(encoding="utf-8")

    assert main([*command, "--diagnostic-risk-pct", "0.05"], ctx) == 0
    diagnostic = out.read_text(encoding="utf-8")
    assert "To diagnostyka, a nie ocena strategii" in diagnostic
    assert "Bot ryzykuje 0,05% kapitału" in diagnostic


def test_ledger_commands(ctx: Context, tmp_path: Path) -> None:
    path = tmp_path / "ledger.sqlite"
    write_two_days(path)
    ledger = ["--ledger", str(path)]
    assert main(["ledger", "verify", *ledger], ctx) == 0
    assert "Dziennik spójny" in output(ctx)
    report = tmp_path / "out" / "raport.md"
    day = ["--day", "2025-12-31", "--out", str(report)]
    assert main(["ledger", "report", *ledger, *day], ctx) == 0
    assert "Wynik dnia: +1 920.00 USD" in report.read_text(encoding="utf-8")
    export = tmp_path / "out" / "transakcje.csv"
    assert main(["ledger", "export", *ledger, "--year", "2026", "--out", str(export)], ctx) == 0
    assert len(export.read_text(encoding="utf-8").splitlines()) == 2


def test_ledger_commands_refuse_missing_or_damaged_files(ctx: Context, tmp_path: Path) -> None:
    missing = tmp_path / "nie-ma.sqlite"
    assert main(["ledger", "verify", "--ledger", str(missing)], ctx) == 1
    assert "Nie ma dziennika" in output(ctx)
    assert not missing.exists()
    broken = tmp_path / "broken.sqlite"
    broken.write_text("to nie jest baza danych" * 100, encoding="utf-8")
    assert main(["ledger", "verify", "--ledger", str(broken)], ctx) == 1
    assert "Nie można otworzyć dziennika" in output(ctx)
    changed = tmp_path / "changed.sqlite"
    write_two_days(changed)
    db = sqlite3.connect(changed)
    db.executescript(
        "DROP TRIGGER events_no_update; UPDATE events SET body = '{}' WHERE kind = 'fill';"
    )
    db.close()
    assert main(["ledger", "export", "--ledger", str(changed), "--out", str(missing)], ctx) == 1
    assert "Dziennik został zmieniony" in output(ctx)
    assert not missing.exists()
