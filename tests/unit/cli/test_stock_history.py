"""Pobieranie historii akcji od listy spółek do tablicy cen, na atrapie Alpaki."""

from __future__ import annotations

import io
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pytest
import yaml

from aurex_bots.cli.context import Context
from aurex_bots.cli.main import main
from aurex_bots.cli.stock_history import load_panel
from aurex_bots.core import ConfigurationError
from aurex_bots.integration.alpaca import (
    DATA_URL,
    PAPER_URL,
    AlpacaDataClient,
    AlpacaHttp,
    AlpacaTradingClient,
)
from aurex_bots.market_data.stock_store import StockStore
from aurex_bots.quant_lab.stock_study import load_stock_study
from tests.unit.stock_panels import sessions
from tests.unit.stocks.fake_alpaca import FakeTime

ROOT = Path(__file__).resolve().parents[3]
DAYS = sessions(80)
#: Ostatni dzień okresu badawczego; dalsze sesje są zamrożone.
LAST = DAYS[59]
SPLIT_DAY = DAYS[30]
ASSETS = {
    "active": [
        ("SPY", "SPDR S&P 500 ETF Trust"),
        ("QQQ", "Invesco QQQ Trust, Series 1"),
        ("AAA", "Alfa Inc."),
        ("BBB", "Beta Corp."),
        ("META", "Meta Platforms, Inc."),
        ("SMALL", "Mała Inc."),
        ("BAD", "Nieznana Inc."),
        ("AAA.PRA", "Alfa Inc. Preferred"),
    ],
    "inactive": [("GONE", "Dawna Inc."), ("FB", "Facebook, Inc."), ("AAA", "Alfa stara")],
}
VOLUME = {"SPY": 9e7, "QQQ": 8e7, "AAA": 5e6, "BBB": 4e6, "META": 6e6, "FB": 6e6, "GONE": 7e6}


@dataclass
class History:
    """Świece dzienne z podziałem na strony; AAA dzieli akcje 4:1 w ``SPLIT_DAY``."""

    page: int = 50
    requests: list[dict[str, str]] = field(default_factory=list)
    fail_after: int | None = None
    #: Dwie spółki z tą samą dawną nazwą: w jednym zapytaniu Alpaca gubi pierwszą z nich.
    clash: tuple[str, str] | None = None
    #: Spółka, dla której Alpaca nigdy nie podaje cen skorygowanych.
    only_raw: str | None = None

    def handle(self, request: httpx.Request) -> httpx.Response:
        params = dict(request.url.params)
        if request.url.path == "/v2/assets":
            return httpx.Response(
                200, json=[_asset(*a, params["status"]) for a in ASSETS[params["status"]]]
            )
        assert request.url.path == "/v2/stocks/bars"
        self.requests.append(params)
        if self.fail_after is not None and len(self.requests) > self.fail_after:
            raise httpx.ConnectError("zerwane połączenie", request=request)
        symbols = params["symbols"].split(",")
        if "BAD" in symbols:
            return httpx.Response(400, json={"message": "invalid symbol: BAD"})
        if self.clash and set(self.clash) <= set(symbols) and params.get("asof") != "-":
            symbols.remove(self.clash[0])
        if self.only_raw in symbols and params["adjustment"] != "raw":
            symbols.remove(self.only_raw)
        rows = [
            (s, _bar(s, i, d, params["adjustment"]))
            for s in symbols
            for i, d in enumerate(DAYS)
            if params["start"] <= d.isoformat() <= params["end"] and _listed(s, i)
        ]
        first = int(params.get("page_token", 0))
        bars: dict[str, list[Any]] = {}
        for symbol, bar in rows[first : first + self.page]:
            bars.setdefault(symbol, []).append(bar)
        more = first + self.page < len(rows)
        token = str(first + self.page) if more else None
        return httpx.Response(200, json={"bars": bars, "next_page_token": token})


def _asset(symbol: str, name: str, status: str) -> dict[str, Any]:
    flags = {"tradable": status == "active", "fractionable": True, "shortable": True}
    return {"symbol": symbol, "name": name, "exchange": "NASDAQ", "status": status, **flags}


def _listed(symbol: str, row: int) -> bool:
    return row < {"GONE": 40, "FB": 25}.get(symbol, len(DAYS))


def _bar(symbol: str, row: int, day: date, adjustment: str) -> dict[str, Any]:
    level = {"SMALL": 2, "META": 200, "FB": 200}.get(symbol, 100)
    price, volume = level + row % 7 / 10, VOLUME.get(symbol, 1000.0) + row
    if symbol == "AAA":
        shares = 4 if day < SPLIT_DAY else 1
        price, volume = (
            (price * shares, volume) if adjustment == "raw" else (price, volume * shares)
        )
    values = {"o": price, "h": price + 1, "l": price * 0.99, "c": price, "v": volume}
    return {"t": f"{day}T05:00:00Z", **values}


@pytest.fixture
def study(tmp_path: Path) -> Path:
    data = yaml.safe_load(
        (ROOT / "config/research/stocks-2026-12.yaml").read_text(encoding="utf-8")
    )
    after = LAST + timedelta(days=1)
    data |= {
        "history_start": DAYS[0],
        "research": {"start": DAYS[20], "end": after},
        "frozen": {"start": after, "end": after + timedelta(days=365)},
        "second_half_from": DAYS[40],
    }
    # Z zapasem to pięć miejsc: FB zajmuje jedno, a SMALL jest tańsza niż 5 USD.
    data["universe"] |= {"size": 4, "turnover_days": 5, "min_history_days": 10}
    path = tmp_path / "study.yaml"
    path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    return path


def run(history: History, study: Path, command: str = "history") -> tuple[int, str]:
    time, out = FakeTime(), io.StringIO()

    def http(url: str) -> AlpacaHttp:
        return AlpacaHttp(
            base_url=url,
            transport=httpx.MockTransport(history.handle),
            sleep=time.sleep,
            monotonic=time.monotonic,
            max_retries=0,
        )

    ctx = Context(
        trading_factory=lambda _keys: AlpacaTradingClient(http(PAPER_URL)),
        data_factory=lambda _keys: AlpacaDataClient(http(DATA_URL)),
        out=out,
    )
    argv = ["stocks", command, "--study", str(study), "--history", str(study.parent / "h.duckdb")]
    if command == "history":
        argv += ["--secrets", "brak-kluczy"]
    return main(argv, ctx), out.getvalue()


def test_history_becomes_a_panel_of_companies(study: Path) -> None:
    history = History()
    code, text = run(history, study)

    assert code == 0, text
    assert "Alpaca nie przyjęła symboli: BAD" in text
    with StockStore(study.parent / "h.duckdb") as store:
        panel, notes = load_panel(load_stock_study(study), store)
    # Bez funduszy, akcji uprzywilejowanych, spółki poniżej 5 USD i dawnego symbolu Mety.
    assert panel.symbols == ("AAA", "BBB", "GONE", "META")
    assert panel.days == DAYS[:60]
    assert panel.split[30, 0] == 4
    assert notes.splits == 1
    assert notes.dividends == 0
    assert np.isnan(panel.close[40:, 2]).all()


def test_frozen_period_is_never_requested(study: Path) -> None:
    history = History()
    run(history, study)

    assert {r["end"] for r in history.requests} == {LAST.isoformat()}
    assert {r["start"] for r in history.requests} == {DAYS[0].isoformat()}


def test_adjusted_prices_are_fetched_only_for_candidates(study: Path) -> None:
    history = History()
    run(history, study)

    asked = Counter(
        s for r in history.requests if r["adjustment"] == "split" for s in r["symbols"].split(",")
    )
    assert set(asked) == {"AAA", "BBB", "GONE", "META"}


def test_interrupted_download_continues(study: Path) -> None:
    broken = History(fail_after=6)
    code, text = run(broken, study)
    assert code == 1
    assert "Błąd" in text

    assert run(History(), study)[0] == 0
    again = History()
    assert run(again, study)[0] == 0
    assert again.requests == []


def test_candidates_shows_names_without_prices(study: Path) -> None:
    run(History(), study)

    code, text = run(History(), study, "candidates")

    assert code == 0
    assert "GONE    Dawna Inc. (dziś nienotowana)" in text
    assert "Razem 4, w tym dziś nienotowanych: 1" in text
    assert "Pominięte FB: ta sama historia co META" in text


def test_company_dropped_from_a_batch_is_fetched_alone(study: Path) -> None:
    history = History(clash=("BBB", "GONE"))
    code, text = run(history, study)

    assert code == 0, text
    with StockStore(study.parent / "h.duckdb") as store:
        panel, notes = load_panel(load_stock_study(study), store)
    assert panel.symbols == ("AAA", "BBB", "GONE", "META")
    assert not np.isnan(panel.close[:, 1]).any()
    assert notes.dropped == 0
    alone = {r["adjustment"] for r in history.requests if r["symbols"] == "BBB" and "asof" not in r}
    assert alone >= {"all", "split"}
    again = History()
    assert run(again, study)[0] == 0
    assert again.requests == []


def add_gap(study: Path, symbol: str) -> None:
    data = yaml.safe_load(study.read_text(encoding="utf-8"))
    data["known_gaps"].append({"symbol": symbol, "reason": "Powód z karty."})
    study.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")


def test_company_without_adjusted_prices_stops_the_download_and_the_study(study: Path) -> None:
    # Na liście jest inna spółka, więc BBB dalej zatrzymuje.
    add_gap(study, "AAA")
    code, text = run(History(only_raw="BBB"), study)

    assert code == 1
    assert "bez skorygowanych: BBB. Nie ma ich na liście znanych luk" in text
    with (
        StockStore(study.parent / "h.duckdb") as store,
        pytest.raises(ConfigurationError, match="bez skorygowanych: BBB"),
    ):
        load_panel(load_stock_study(study), store)


def test_known_gap_is_named_and_the_company_stays_without_prices(study: Path) -> None:
    add_gap(study, "BBB")
    code, text = run(History(only_raw="BBB"), study)

    assert code == 0, text
    assert "Znana luka w historii, BBB: Powód z karty." in text
    # DOW jest na liście, ale w tych danych jej nie ma, więc nie ma o czym pisać.
    assert "DOW" not in text
    with StockStore(study.parent / "h.duckdb") as store:
        panel, notes = load_panel(load_stock_study(study), store)
    assert notes.gaps == ("BBB",)
    # Spółka zostaje w tablicy, więc skrót danych jest taki jak przed wprowadzeniem listy.
    assert panel.symbols == ("AAA", "BBB", "GONE", "META")
    assert np.isnan(panel.close[:, 1]).all()


def test_panel_needs_a_complete_download(study: Path) -> None:
    config = load_stock_study(study)
    with StockStore() as store, pytest.raises(ConfigurationError, match="stocks history"):
        load_panel(config, store)


@pytest.mark.parametrize(("jobs", "gap"), [("1", None), ("2", None), ("1", "BBB")])
def test_study_runs_from_download_to_report(study: Path, jobs: str, gap: str | None) -> None:
    data = yaml.safe_load(study.read_text(encoding="utf-8"))
    for plan in data["strategies"]:
        # Rozbieg musi się zmieścić w dwudziestu sesjach atrapy.
        short = {"trend_days": 10, "atr_days": 5, "lookback_days": 12, "skip_days": 2}
        short |= {"entry_days": 8, "exit_days": 4}
        plan["base"] |= {k: v for k, v in short.items() if k in plan["base"]}
        plan["grid"] = {"stop_atr": [plan["base"]["stop_atr"], 6]}
    data |= {"cscv_blocks": 4, "bootstrap_samples": 1000}
    study.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    if gap:
        add_gap(study, gap)
    run(History(only_raw=gap), study)
    out, report = io.StringIO(), study.parent / "reports" / "stocks.md"
    argv = ["stocks", "backtest", "--study", str(study), "--jobs", jobs, "--out", str(report)]
    argv += ["--history", str(study.parent / "h.duckdb"), "--trades", str(study.parent / "t.csv")]
    argv += ["--policy", str(ROOT / "config/risk-policy-stocks.yaml")]
    argv += ["--fees", str(ROOT / "config/fees/alpaca-stocks.yaml")]

    code = main(argv, Context(out=out))

    assert code == 0, out.getvalue()
    assert "Spółek: 4, sesji: 60" in out.getvalue()
    text = report.read_text(encoding="utf-8")
    assert "liczy 70 prób: 6 z tego badania i 64 z wcześniejszych" in text
    members = 3 if gap else 4
    assert f"które choć raz były w koszyku: {members}, w tym dziś nienotowanych: 1" in text
    line = "Znana luka w historii, BBB: Powód z karty."
    assert (line in out.getvalue()) == (f"\n- {line}\n" in text) == bool(gap)
    assert (study.parent / "t.csv").is_file()
