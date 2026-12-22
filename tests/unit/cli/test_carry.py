"""Od pobrania stawek i cen do raportu, na udawanej giełdzie."""

from __future__ import annotations

import io
import zipfile
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from aurex_bots.cli.main import Context, main
from aurex_bots.core import Candle, FixedClock
from aurex_bots.integration.kraken import KrakenFuturesClient
from aurex_bots.market_data import MarketStore

ROOT = Path(__file__).resolve().parents[3]
START = datetime(2024, 1, 10, tzinfo=UTC)
END = datetime(2024, 4, 9, tzinfo=UTC)
HOUR = timedelta(hours=1)
LISTED = START - timedelta(days=20)
PERP = "BTC/USD-PERP.KRAKEN"

STUDY = """
strategy: funding_carry
strategy_version: "0.1.0"
card: docs/strategies/funding-carry.md
capital: 10000
legs:
  - { spot: BTC/USD.KRAKEN, perpetual: BTC/USD-PERP.KRAKEN, venue_symbol: PF_XBTUSD, lot: 0.0001 }
research: { start: 2024-01-10, end: 2024-04-09 }
frozen: { start: 2024-04-09, end: 2024-05-09 }
second_half_from: 2024-02-20
last_year_from: 2024-03-10
base: { window_days: 7, enter_annual_pct: 10, exit_annual_pct: 0 }
grid: { window_days: [7, 14], enter_annual_pct: [10] }
min_funding_coverage_pct: 95
margin: { spot_share_pct: 60, rebalance_below_pct: 30, maintenance_pct: 5 }
max_drawdown_pct: 10
perpetual_costs:
  half_spread_bps: 2
  slippage: { base_bps: 3, impact_bps: 0 }
  latency_ms: 500
  source: test
cash_rate_pct: { 2024: 5 }
earlier_trials: 36
block_days: 7
cscv_blocks: 4
bootstrap_samples: 1000
bootstrap_seed: 1
criteria: { min_dsr: 0.95, max_pbo: 0.25, min_days_in_position: 60 }
"""


def exchange(request: httpx.Request) -> httpx.Response:
    """Dane sięgają miesiąca zamrożonego, jak na prawdziwej giełdzie."""
    if "funding" in request.url.path:
        hours = int((END + timedelta(days=30) - LISTED) / HOUR)
        rows = [
            {
                "timestamp": (LISTED + n * HOUR).isoformat(),
                "fundingRate": 1.0 if n % 2 else 0.5,
                "relativeFundingRate": 0.00002 if n % 2 else 0.00001,
            }
            for n in range(hours)
        ]
        return httpx.Response(200, json={"result": "success", "rates": rows})
    first, last = (int(request.url.params[k]) for k in ("from", "to"))
    candles = [
        {"time": ts * 1000, "open": "50000", "high": "50010", "low": "49990", "close": "50000"}
        for ts in range(first, last + 1, 3600)
    ]
    return httpx.Response(200, json={"candles": candles, "more_candles": False})


@pytest.fixture
def ctx() -> Context:
    return Context(
        clock=FixedClock(datetime(2026, 12, 22, tzinfo=UTC)),
        futures_factory=lambda: KrakenFuturesClient(
            transport=httpx.MockTransport(exchange), sleep=lambda _: None
        ),
        out=io.StringIO(),
    )


def spot(interval: int, start: datetime) -> list[Candle]:
    count = int((END - start) / timedelta(seconds=interval))
    return [
        Candle(
            instrument_id="BTC/USD.KRAKEN",
            interval=interval,
            start=start + n * timedelta(seconds=interval),
            open=Decimal(50_000),
            high=Decimal(50_000),
            low=Decimal(50_000),
            close=Decimal(50_000),
            volume=Decimal(1_000),
        )
        for n in range(count)
    ]


def test_carry_pipeline_from_exchange_to_report(ctx: Context, tmp_path: Path) -> None:
    study, db = tmp_path / "study.yaml", tmp_path / "carry.duckdb"
    study.write_text(STUDY, encoding="utf-8")
    out, fills = tmp_path / "carry.md", tmp_path / "fills.csv"
    base = ["--db", str(db), "carry"]
    run = [
        *(*base, "backtest", "--study", str(study), "--out", str(out), "--fills", str(fills)),
        *("--policy", str(ROOT / "config/risk-policy.yaml")),
        *("--assumptions", str(ROOT / "config/costs/kraken-spot.example.yaml")),
        *("--fees", str(ROOT / "config/fees/kraken-spot.yaml")),
        *("--futures-fees", str(ROOT / "config/fees/kraken-futures.yaml")),
    ]
    with MarketStore(db) as store:
        store.upsert_candles(spot(86_400, START - timedelta(days=40)), source="kraken_ohlcvt")
        store.upsert_candles(spot(3_600, START - timedelta(days=20)), source="kraken_ohlcvt")
    assert main(run, ctx) == 1
    assert "uruchom najpierw `carry fetch`" in ctx.out.getvalue()  # type: ignore[attr-defined]

    assert main([*base, "fetch", "--study", str(study)], ctx) == 0
    far = END + timedelta(days=365)
    with MarketStore(db) as store:
        rates = store.funding_rates(PERP, end=far)
        candles = store.candles(PERP, 3_600, end=far)
    # Giełda oddała też okres zamrożony, ale do bazy trafia tylko badawczy.
    assert (rates[0].start, rates[-1].start) == (LISTED, END - HOUR)
    assert (candles[0].start, candles[-1].start) == (START - timedelta(days=14), END - HOUR)
    assert rates[1].rate == Decimal(1)
    assert rates[1].relative_rate == Decimal("0.00002")

    # Te same stawki z archiwum niczego nie zmieniają.
    archive = tmp_path / "funding.zip"
    lines = [f"{r.start:%Y-%m-%d %H:%M:%S},PF_XBTUSD,{r.rate},{r.relative_rate}" for r in rates]
    late = f"{END:%Y-%m-%d %H:%M:%S},PF_XBTUSD,9,9"
    with zipfile.ZipFile(archive, "w") as file:
        header = "timestamp,tradeable,absolute_rate,relative_rate"
        file.writestr("exports/PF_XBTUSD.csv", "\n".join([header, *lines, late]))
    load = [*base, "fetch", "--study", str(study), "--funding-archive", str(archive)]
    assert main(load, ctx) == 0
    with MarketStore(db) as store:
        assert store.funding_rates(PERP, end=far) == rates

    assert main(run, ctx) == 0
    report = out.read_text(encoding="utf-8")
    assert "okno 14 dni, wejście od 10%" in report
    assert "godzin bez stawki finansowania: 0" in report
    orders = fills.read_text(encoding="utf-8").splitlines()
    assert len(orders) == 5  # nagłówek i cztery zlecenia jednej pozycji
    assert orders[1].startswith("2024-01-10T01:00:00+00:00,BTC/USD.KRAKEN,buy,")


def test_study_must_use_the_drawdown_limit_from_policy(ctx: Context, tmp_path: Path) -> None:
    study = tmp_path / "study.yaml"
    study.write_text(STUDY.replace("max_drawdown_pct: 10", "max_drawdown_pct: 50"), "utf-8")
    run = ["--db", str(tmp_path / "x.duckdb"), "carry", "backtest", "--study", str(study)]
    assert main([*run, "--policy", str(ROOT / "config/risk-policy.yaml")], ctx) == 1
    assert "polityki ryzyka" in ctx.out.getvalue()  # type: ignore[attr-defined]
