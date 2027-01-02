"""Od archiwum stawek i świec giełdy do raportu, na udawanej giełdzie."""

from __future__ import annotations

import io
import json
import zipfile
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from aurex_bots.cli.main import Context, main
from aurex_bots.core import FixedClock
from aurex_bots.integration.kraken import KrakenFuturesClient
from aurex_bots.market_data import MarketStore

ROOT = Path(__file__).resolve().parents[3]
LISTED = datetime(2024, 1, 1, tzinfo=UTC)
END = datetime(2024, 3, 1, tzinfo=UTC)
GONE_AT = datetime(2024, 2, 20, tzinfo=UTC)
HOUR = timedelta(hours=1)
FAR = END + timedelta(days=365)
BTC, GONE, EUR = (f"{base}/USD-PERP.KRAKEN" for base in ("BTC", "GONE", "EUR"))

STUDY = """
card: test
market: perpetual
capital: 10000
risk_per_trade_pct: 0.25
research: { start: 2024-01-15, end: 2024-03-01 }
frozen: { start: 2024-03-01, end: 2024-04-01 }
second_half_from: 2024-02-10
universe:
  max_instruments: 2
  min_daily_turnover: 1000
  lookback_days: 10
  min_active_days: 5
  excluded:
    - [EUR]
execution:
  entry_limit_pct: 0.5
  stop_extra_bps: 50
  delisted_after_days: 3
  delisted_haircut_pct: 10
  trim_above: 1.2
costs:
  half_spread_bps: 10
  slippage: { base_bps: 10, impact_bps: 60 }
  latency_ms: 500
  source: test
strategies:
  - name: donchian_long_short
    version: "0.1.0"
    card: test
    base: { entry_days: 4, atr_days: 2, stop_atr: 2 }
    grid: { stop_atr: [2, 3] }
earlier_trials: 0
cscv_blocks: 2
bootstrap_samples: 1000
bootstrap_seed: 1
criteria: { min_dsr: 0.95, max_pbo: 0.25, min_trades: 200 }
"""


class Exchange:
    """Zygzak: 6 dni w górę, 6 dni w dół. Dane sięgają też okresu zamrożonego."""

    def __init__(self) -> None:
        self.asked: list[tuple[str, int]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/instruments"):
            row = {
                "symbol": "PF_XBTUSD",
                "tickSize": 0.5,
                "contractSize": 1,
                "contractValueTradePrecision": 4,
            }
            other = {"symbol": "PI_XBTUSD", "tickSize": 0.5}
            return httpx.Response(200, json={"result": "success", "instruments": [row, other]})
        *_, kind, symbol, resolution = request.url.path.split("/")
        step = {"1h": 3600, "1d": 86_400}[resolution]
        first, last = (int(request.url.params[k]) for k in ("from", "to"))
        self.asked.append((f"{kind}/{symbol}/{resolution}", last))
        until = GONE_AT if symbol == "PF_GONEUSD" else FAR
        rows = []
        for ts in range(first, last + 1, step):
            start = datetime.fromtimestamp(ts, tz=UTC)
            if not LISTED <= start < until:
                continue
            level = 100 - 3 * abs((start - LISTED).days % 12 - 6)
            quiet = resolution == "1h" and start.hour == 3
            volume = 0 if kind == "mark" or quiet else 500 * step // 3600
            rows.append(
                {
                    "time": ts * 1000,
                    "open": str(level),
                    "high": str(level + 2),
                    "low": str(level - 1),
                    # Transakcje kończą się gdzie indziej niż cena rozliczeniowa.
                    "close": str(level) if kind == "mark" else f"{level}.25",
                    "volume": volume,
                }
            )
        return httpx.Response(200, json={"candles": rows, "more_candles": False})


@pytest.fixture
def exchange() -> Exchange:
    return Exchange()


@pytest.fixture
def ctx(exchange: Exchange) -> Context:
    return Context(
        clock=FixedClock(datetime(2026, 12, 22, tzinfo=UTC)),
        futures_factory=lambda: KrakenFuturesClient(
            transport=httpx.MockTransport(exchange), sleep=lambda _: None
        ),
        out=io.StringIO(),
    )


def write_funding(path: Path) -> None:
    with zipfile.ZipFile(path, "w") as archive:
        for symbol in ("PF_XBTUSD", "PF_GONEUSD", "PF_EURUSD"):
            hours = int((END + timedelta(days=10) - LISTED) / HOUR)
            lines = ["timestamp,tradeable,absolute_rate,relative_rate"]
            lines += [
                f"{LISTED + n * HOUR:%Y-%m-%d %H:%M:%S},{symbol},0.001,0.00001"
                for n in range(hours)
            ]
            archive.writestr(f"exports/{symbol}.csv", "\n".join(lines))
        archive.writestr("exports/PI_XBTUSD.csv", "")


def test_perps_pipeline_from_exchange_to_report(
    ctx: Context, exchange: Exchange, tmp_path: Path
) -> None:
    study, funding, db = tmp_path / "study.yaml", tmp_path / "funding.zip", tmp_path / "p.duckdb"
    study.write_text(STUDY, encoding="utf-8")
    write_funding(funding)
    contracts = tmp_path / "contracts.json"
    assert main(["perps", "instruments", "--out", str(contracts)], ctx) == 0
    assert "perpetuali 1" in ctx.out.getvalue()  # type: ignore[attr-defined]
    assert len(json.loads(contracts.read_text("utf-8"))["instruments"]) == 2

    base = ["--db", str(db), "perps"]
    out, trades = tmp_path / "perps.md", tmp_path / "trades.csv"
    run = [
        *(*base, "backtest", "--study", str(study), "--out", str(out), "--trades", str(trades)),
        *("--instruments", str(contracts), "--policy", str(ROOT / "config/risk-policy.yaml")),
        *("--assumptions", str(ROOT / "config/costs/kraken-futures.yaml")),
        *("--fees", str(ROOT / "config/fees/kraken-futures.yaml")),
    ]
    fetch = [*base, "fetch", "--study", str(study), "--funding-archive", str(funding)]
    assert main(fetch, ctx) == 0
    # O okres zamrożony komenda nawet nie pyta, a walut nie pobiera wcale.
    assert max(last for _, last in exchange.asked) < END.timestamp()
    assert not any("EUR" in path for path, _ in exchange.asked)
    with MarketStore(db) as store:
        assert store.instruments(3_600) == [BTC, GONE]
        hours = store.candles(BTC, 3_600, end=FAR)
        rates = store.funding_rates(BTC, end=FAR)
        days = store.candles(BTC, 86_400, end=FAR)
        assert store.candles(EUR, 86_400, end=FAR) == []
    assert (hours[0].start, hours[-1].end) == (LISTED, END)
    assert rates[-1].start == END - HOUR
    # Cena godzinowa z rozliczeń, obrót z transakcji; dzienna świeca służy tylko do obrotu.
    assert (hours[1].close, hours[1].volume, hours[3].volume) == (Decimal(82), 500, 0)
    assert (days[0].close, days[0].volume) == (Decimal("82.25"), 12_000)

    # Powtórzone pobieranie pyta tylko o kontrakt, który skończył się przed czasem.
    before = len(exchange.asked)
    assert main(fetch, ctx) == 0
    assert {path.split("/")[1] for path, _ in exchange.asked[before:]} == {"PF_GONEUSD"}

    assert main(run, ctx) == 0
    assert "w tym dziś nienotowanych: 1" in ctx.out.getvalue()  # type: ignore[attr-defined]
    report = out.read_text("utf-8")
    assert "kontraktów perpetual" in report
    assert "`donchian_long_short`, krótkie" in report
    assert "krótka" in trades.read_text("utf-8")
    assert "GONE/USD-PERP" in trades.read_text("utf-8")


def test_commands_refuse_a_study_of_the_other_market(ctx: Context, tmp_path: Path) -> None:
    study = tmp_path / "study.yaml"
    study.write_text(STUDY.replace("market: perpetual\n", ""), encoding="utf-8")
    command = ["--db", str(tmp_path / "p.duckdb"), "perps", "backtest", "--study", str(study)]
    assert main(command, ctx) == 1
    assert "dotyczy rynku spot" in ctx.out.getvalue()  # type: ignore[attr-defined]
