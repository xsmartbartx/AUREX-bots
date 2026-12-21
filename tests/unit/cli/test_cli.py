from __future__ import annotations

import io
import json
from collections.abc import AsyncGenerator, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest

from aurex_bots.cli.main import Context, instrument_arg, main, utc_arg
from aurex_bots.core import FixedClock
from aurex_bots.integration.kraken import Connected, Disconnected, KrakenRestClient, Subscription
from aurex_bots.integration.kraken.ws_messages import Heartbeat, parse_ws_message
from aurex_bots.market_data import MarketStore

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
    assert main(["kraken", "instruments", "--out", str(pairs)], ctx) == 0
    assert "BTC/USD.KRAKEN" in output(ctx)
    assert "Zapisano 3 par" in output(ctx)
    args = ["costs", "--instrument", "BTC/USD", "--notional", "1000", "--adv", "100000000"]
    args += [
        "--pairs",
        str(pairs),
        "--assumptions",
        str(ROOT / "config/costs/kraken-spot.example.yaml"),
    ]
    assert main(args, ctx) == 0
    assert "w obie strony" in output(ctx)
    assert main([*args[:2], "SOL/USD", *args[3:]], ctx) == 1


def test_costs_without_snapshot(ctx: Context, tmp_path: Path) -> None:
    with pytest.raises(SystemExit, match="instruments"):
        main(["costs", "--instrument", "BTC/USD", "--notional", "1", "--adv", "1",
              "--pairs", str(tmp_path / "none.json")], ctx)  # fmt: skip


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
