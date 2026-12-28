"""Komenda ``stocks run`` od konfiguracji do zlecenia, na atrapie Alpaki."""

from __future__ import annotations

import io
import os
import re
import signal
import sqlite3
import subprocess
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest
import yaml
from prometheus_client import generate_latest

from aurex_bots.cli.context import Context
from aurex_bots.cli.main import main
from aurex_bots.cli.stock_bot import bot_plan
from aurex_bots.core import BotConfig, load_fee_schedule
from aurex_bots.core.config import load_yaml
from aurex_bots.ledger import EventKind, Ledger
from aurex_bots.monitoring import MetricsServer, Reading
from aurex_bots.quant_lab.stock_study import load_stock_study
from aurex_bots.risk import load_bot_config, load_policy
from aurex_bots.stocks.release import LEDGER_FILE
from tests.unit.cli.alerts import AlertServer, write_alert_secrets
from tests.unit.stock_panels import sessions
from tests.unit.stocks.fake_alpaca import FakeAlpaca, FakeTime

ROOT = Path(__file__).resolve().parents[3]
NEW_YORK = ZoneInfo("America/New_York")
#: Sesje znane przed dniem handlu i sam dzień handlu.
*PAST, TODAY = sessions(61)
NAMES = {
    "SPY": "SPDR S&P 500 ETF Trust",
    "QQQ": "Invesco QQQ Trust, Series 1",
    "AAA": "Alfa Inc.",
    "BBB": "Beta Corp.",
    "HALT": "Wstrzymana Inc.",
}


@dataclass
class LiveAlpaca(FakeAlpaca):
    """Konto razem z listą spółek i świecami: AAA wczoraj wybiła się na nowy szczyt."""

    bars: list[dict[str, str]] = field(default_factory=list)
    #: Spółki, dla których Alpaca nie podaje cen skorygowanych.
    only_raw: frozenset[str] = frozenset()

    def handle(self, request: httpx.Request) -> httpx.Response:
        params = dict(request.url.params)
        if request.url.path == "/v2/assets":
            return httpx.Response(200, json=[_asset(s, n) for s, n in NAMES.items()])
        if request.url.path == "/v2/stocks/bars":
            self.bars.append(params)
            days = [d for d in PAST if params["start"] <= d.isoformat() <= params["end"]]
            asked = params["symbols"].split(",")
            known = set(NAMES) - (self.only_raw if params["adjustment"] != "raw" else set())
            found = {s: [_bar(s, d) for d in days] for s in asked if s in known}
            return httpx.Response(200, json={"bars": found, "next_page_token": None})
        return super().handle(request)


def _asset(symbol: str, name: str) -> dict[str, Any]:
    flags = {"tradable": symbol != "HALT", "fractionable": True, "shortable": True}
    return {"symbol": symbol, "name": name, "exchange": "NASDAQ", "status": "active", **flags}


def _bar(symbol: str, day: date) -> dict[str, Any]:
    row = PAST.index(day)
    price = 100 + (row % 3) / 10
    if symbol == "SPY":
        price = 400.0 + row
    elif symbol in {"AAA", "HALT"} and day == PAST[-1]:
        price = 103.0
    # Różne obroty, bo dwie identyczne historie bot uznaje za jedną spółkę po zmianie symbolu.
    volume = 5e6 + list(NAMES).index(symbol)
    values = {"o": price, "h": price + 1, "l": price - 1, "c": price, "v": volume}
    return {"t": f"{day}T05:00:00Z", **values}


class Rig:
    def __init__(self, directory: Path, start: str) -> None:
        self.directory = directory
        self.alpaca = LiveAlpaca()
        self.time = FakeTime(on_sleep=self._follow)
        self.out = io.StringIO()
        self.start = datetime.fromisoformat(f"{TODAY}T{start}").replace(tzinfo=NEW_YORK)
        self.after: list[tuple[float, Callable[[], object]]] = []
        self.alerts = AlertServer()
        self.trial = True
        for symbol, price in (("AAA", "103"), ("BBB", "100"), ("HALT", "103")):
            self.alpaca.quote(symbol, price)
        self._follow()

    def now(self) -> datetime:
        return (self.start + timedelta(seconds=self.time.now - 1000)).astimezone(UTC)

    def _follow(self) -> None:
        self.alpaca.now = self.now()
        self.alpaca.is_open = "09:30" <= f"{self.now().astimezone(NEW_YORK):%H:%M}" < "16:00"
        self.alpaca.match()
        while self.after and self.time.now - 1000 >= self.after[0][0]:
            self.after.pop(0)[1]()

    def run(self, *extra: str, lifecycle: str = "paper") -> tuple[int, str]:
        argv = ["stocks", "run", "--dir", str(self.directory / "stocks")]
        argv += ["--bot", str(self._bot(lifecycle)), "--study", str(self._study())]
        argv += ["--policy", str(ROOT / "config/risk-policy-stocks.yaml")]
        argv += ["--fees", str(ROOT / "config/fees/alpaca-stocks.yaml")]
        argv += ["--catalog", str(ROOT / "config/console/strategies.yaml")]
        return self._main([*argv, "--secrets", "brak-kluczy", *extra])

    def watch(self, *extra: str) -> tuple[int, str]:
        argv = ["stocks", "watchdog", "--dir", str(self.directory / "stocks")]
        argv += ["--bot", str(self._bot("paper"))]
        argv += ["--limits", str(ROOT / "config/watchdog-stocks.yaml")]
        return self._main([*argv, "--secrets", "brak-kluczy", *extra])

    def consent(self) -> None:
        """Pierwszy start, a potem zgoda właściciela: bez niej bot nie kupuje."""
        code, text = self.run("--seconds", "1")
        assert code == 0, text
        assert "bot wstrzymany" in text
        argv = ["stocks", "resume", "--dir", str(self.directory / "stocks")]
        argv += ["--bot", str(self._bot("paper"))]
        argv += ["--policy", str(ROOT / "config/risk-policy-stocks.yaml")]
        code, text = self._main([*argv, "--secrets", "brak-kluczy"])
        assert code == 0, text
        self.out.truncate(0)
        self.out.seek(0)

    def messages(self) -> list[str]:
        path = self.directory / "stocks" / "stocks-paper-01" / LEDGER_FILE
        with Ledger(path, self) as ledger:
            return [e.body["message"] for e in ledger.events(EventKind.ALERT)]

    def context(self) -> Context:
        return Context(
            clock=self,
            trading_factory=lambda _keys: self.alpaca.trading(self.time),
            data_factory=lambda _keys: self.alpaca.data(self.time),
            out=self.out,
            sleep=self.time.sleep,
            monotonic=self.time.monotonic,
            alert_transport=httpx.MockTransport(self.alerts),
            ask=lambda _prompt: "URUCHOM",
            interactive=lambda: True,
        )

    def _main(self, argv: list[str]) -> tuple[int, str]:
        return main(argv, self.context()), self.out.getvalue()

    def _bot(self, lifecycle: str) -> Path:
        example = ROOT / "config/bots/stocks-paper-01.example.yaml"
        data = yaml.safe_load(example.read_text(encoding="utf-8"))
        data |= {"strategy": "stock_breakout", "lifecycle": lifecycle}
        if self.trial and lifecycle == "paper":
            data["technical_trial"] = {"decided_on": "2026-12-24", "reason": "test"}
        return self._write("bot.yaml", data)

    def _study(self) -> Path:
        study = ROOT / "config/research/stocks-2026-12.yaml"
        data = yaml.safe_load(study.read_text(encoding="utf-8"))
        data["universe"] |= {"size": 5, "turnover_days": 5, "min_history_days": 10}
        short = {"trend_days": 20, "atr_days": 5, "entry_days": 20, "exit_days": 5}
        plan = next(p for p in data["strategies"] if p["name"] == "stock_breakout")
        plan["base"] |= short
        plan["grid"] = {"stop_atr": [plan["base"]["stop_atr"], 6]}
        return self._write("study.yaml", data)

    def _write(self, name: str, data: dict[str, Any]) -> Path:
        path = self.directory / name
        path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
        return path


def test_bot_loads_data_before_the_open_and_buys_after_it(tmp_path: Path) -> None:
    rig = Rig(tmp_path, "08:40")
    rig.consent()

    code, text = rig.run("--seconds", "4500")

    assert code == 0, text
    # HALT też się wybiła, ale nie wolno nią handlować.
    assert list(rig.alpaca.positions) == ["AAA"]
    (stop,) = rig.alpaca.live()
    assert (stop["type"], stop["time_in_force"]) == ("stop", "gtc")
    assert Decimal(stop["qty"]) == rig.alpaca.positions["AAA"]
    assert "pozycje: AAA" in text
    assert "Błąd" not in text
    assert "koniec zaplanowanego czasu. Stop-lossy zostają" in text


def test_prices_end_yesterday_and_stay_out_of_the_study_file(tmp_path: Path) -> None:
    rig = Rig(tmp_path, "09:00")

    code, text = rig.run("--seconds", "60")

    assert code == 0, text
    assert {b["end"] for b in rig.alpaca.bars} == {(TODAY - timedelta(days=1)).isoformat()}
    assert list(tmp_path.rglob("*.duckdb")) == []
    assert "103" not in text


def test_company_without_adjusted_prices_is_skipped_and_reported(tmp_path: Path) -> None:
    rig = Rig(tmp_path, "08:40")
    rig.consent()
    rig.alpaca.only_raw = frozenset({"AAA"})

    code, text = rig.run("--seconds", "4500")

    assert code == 0, text
    assert rig.alpaca.positions == {}
    assert rig.messages() == ["brak cen skorygowanych, pomijam: AAA"]


def test_draft_bot_never_reaches_the_account(tmp_path: Path) -> None:
    rig = Rig(tmp_path, "09:00")

    code, text = rig.run(lifecycle="draft")

    assert code == 1
    assert "a nie paper" in text
    assert rig.alpaca.requests == []


def test_strategy_that_failed_the_study_needs_a_written_exception(tmp_path: Path) -> None:
    rig = Rig(tmp_path, "09:00")
    rig.trial = False

    code, text = rig.run()

    assert code == 1
    assert "nie przeszła bramki B2" in text
    assert rig.alpaca.requests == []


@pytest.mark.parametrize("change", [{"account": "live"}, {"lifecycle": "live"}])
def test_technical_trial_is_only_for_the_paper_account(change: dict[str, str]) -> None:
    path = ROOT / "config/bots/stocks-paper-01.yaml"
    data = load_yaml(path, what="bota")
    assert BotConfig.model_validate(data).technical_trial is not None
    with pytest.raises(ValueError, match="tylko na koncie paper"):
        BotConfig.model_validate(data | change)


def test_server_bot_uses_the_base_variant_and_approved_limits() -> None:
    bot = load_bot_config(ROOT / "config/bots/stocks-paper-01.yaml")
    study = load_stock_study(ROOT / "config/research/stocks-2026-12.yaml")
    policy = load_policy(ROOT / "config/risk-policy-stocks.yaml")
    plan = bot_plan(bot, study, policy, load_fee_schedule(ROOT / "config/fees/alpaca-stocks.yaml"))
    assert (plan.strategy.name, plan.strategy.version) == ("stock_breakout", "0.1.0")
    assert (bot.risk.risk_per_trade_pct, bot.risk.daily_loss_limit_pct) == (0.5, 5)
    assert (bot.risk.max_drawdown_pct, bot.risk.max_effective_leverage) == (20, 1)


@pytest.mark.parametrize("number", [signal.SIGTERM, signal.SIGINT])
def test_stop_signal_ends_after_the_current_step(tmp_path: Path, number: int) -> None:
    rig = Rig(tmp_path, "18:00")
    before = signal.getsignal(number)
    rig.after = [(45, lambda: os.kill(os.getpid(), number))]

    code, text = rig.run()

    assert code == 0, text
    assert "Bot zatrzymany: zatrzymany ręcznie" in text
    assert signal.getsignal(number) is before


def test_broken_connection_is_reported_and_the_bot_goes_on(tmp_path: Path) -> None:
    rig = Rig(tmp_path, "18:00")

    def outage() -> None:
        for _ in range(2):
            rig.alpaca.fail_next("GET", "/clock")

    rig.after = [(40, outage)]
    code, text = rig.run("--seconds", "150")

    assert code == 0, text
    assert text.count("Próbuję dalej") == 1
    assert text.rstrip().splitlines()[-2].endswith("czekających zleceń: 0, bot wstrzymany")


def test_refused_keys_stop_the_bot_with_a_hint(tmp_path: Path) -> None:
    rig = Rig(tmp_path, "18:00")
    refuse = ("GET", "/clock", lambda: httpx.Response(401, json={}))
    rig.after = [(40, lambda: rig.alpaca.fail_next(*refuse))]

    code, text = rig.run("--seconds", "150")

    assert code == 1
    assert "aurex-bots stocks keys" in text


# --- alerty, wskaźniki i strażnik ----------------------------------------------------------


@pytest.fixture
def published(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    pages: list[str] = []
    update = MetricsServer.update

    def spy(self: MetricsServer, readings: Iterable[Reading]) -> None:
        update(self, readings)
        pages.append(generate_latest(self).decode())

    monkeypatch.setattr(MetricsServer, "update", spy)
    return pages


def test_bot_sends_alerts_and_metrics(tmp_path: Path, published: list[str]) -> None:
    rig = Rig(tmp_path, "09:20")
    rig.consent()
    alerts = write_alert_secrets(tmp_path / "alerts")

    code, text = rig.run("--seconds", "1800", "--alerts", str(alerts), "--metrics", "127.0.0.1:0")

    assert code == 0, text
    assert "nie działają" not in text
    sent = "\n".join(rig.alerts.telegram)
    assert "Bot uruchomiony (stock_breakout" in sent
    assert " szt. AAA po " in sent
    assert "Bot zatrzymany: koniec zaplanowanego czasu" in sent
    assert rig.alerts.phone == []
    labels = '{bot="stocks-paper-01",role="bot"}'
    assert f"aurex_open_positions{labels} 0.0" in published[0]
    assert f"aurex_open_positions{labels} 1.0" in published[-1]
    assert f"aurex_kill_switch_level{labels} 0.0" in published[-1]
    assert 'aurex_limit_used_ratio{bot="stocks-paper-01",limit="obsunięcie"' in published[-1]


def test_watchdog_raises_the_alarm_for_a_silent_bot(tmp_path: Path, published: list[str]) -> None:
    rig = Rig(tmp_path, "10:00")
    rig.alpaca.hold("AAA", "10")
    alerts = write_alert_secrets(tmp_path / "alerts")

    code, text = rig.watch("--seconds", "1000", "--alerts", str(alerts), "--metrics", "127.0.0.1:0")

    assert code == 0, text
    assert "nie działają" not in text
    assert "bot milczy albo jest zatrzymany, blokada konta" in text
    assert "Brak pulsu bota" in "\n".join(rig.alerts.telegram)
    assert any("BLOKADA" in message for message in rig.alerts.phone)
    assert "Strażnik zatrzymany: koniec zaplanowanego czasu" in "\n".join(rig.alerts.telegram)
    labels = '{bot="stocks-paper-01",role="watchdog"}'
    assert any(f"aurex_unprotected_positions{labels} 1.0" in page for page in published)
    # Pozycja bez stop-lossa i bez bota: strażnik ją zamknął.
    assert rig.alpaca.positions == {}


def test_watchdog_alarms_also_on_a_full_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = Rig(tmp_path, "10:00")
    rig.alpaca.hold("AAA", "10")
    alerts = write_alert_secrets(tmp_path / "alerts")

    def refuse(*_: object, **__: object) -> None:
        msg = "database or disk is full"
        raise sqlite3.OperationalError(msg)

    def fill() -> None:
        monkeypatch.setattr(Ledger, "append", refuse)
        monkeypatch.setattr(Ledger, "save_state", refuse)

    rig.after.append((60, fill))
    code, text = rig.watch("--seconds", "1000", "--alerts", str(alerts))

    assert code == 0, text
    assert rig.alpaca.positions == {}
    phone = "\n".join(rig.alerts.phone)
    assert phone.count("brak pulsu bota") == 1
    assert phone.count("strażnik nie może pisać w dzienniku") == 1


def test_watchdog_on_the_server_works_without_alert_channels(tmp_path: Path) -> None:
    rig = Rig(tmp_path, "10:00")
    rig.alpaca.hold("AAA", "10")
    alerts = write_alert_secrets(tmp_path / "alerts")
    for file in alerts.iterdir():
        file.unlink()

    code, text = rig.watch("--seconds", "1000", "--alerts", str(alerts), "--alerts-optional")

    assert code == 0, text
    reason = "nie ma sekretów żadnego kanału"
    assert re.search(f"Alerty wyłączone: .*{reason}", text)
    assert "bot milczy albo jest zatrzymany, blokada konta" in text
    assert rig.alpaca.positions == {}
    # Bez zgody na pracę bez alarmów pomyłka w katalogu dalej zatrzymuje program.
    code, text = rig.watch("--seconds", "60", "--alerts", str(alerts))
    assert code == 1
    assert reason in text


@pytest.mark.parametrize("damage", ["brak", "prawa", "bajty", "pusty"])
def test_one_broken_channel_does_not_silence_the_other(tmp_path: Path, damage: str) -> None:
    rig = Rig(tmp_path, "10:00")
    rig.alpaca.hold("AAA", "10")
    alerts = write_alert_secrets(tmp_path / "alerts")
    file = alerts / "pushover-user"
    if damage == "brak":
        file.unlink()
    elif damage == "prawa":
        file.chmod(0o000 if os.geteuid() else 0o644)
    else:
        file.write_bytes(b"\xff\xfe" if damage == "bajty" else b"")

    code, text = rig.watch("--seconds", "1000", "--alerts", str(alerts), "--alerts-optional")

    assert code == 0, text
    assert "Alerty, telefon: NIE DZIAŁA (" in text
    assert "Alerty: telegram\n" in text
    assert "Brak pulsu bota" in "\n".join(rig.alerts.telegram)
    assert rig.alerts.phone == []


def test_watchdog_refuses_wrong_keys_at_start(tmp_path: Path) -> None:
    rig = Rig(tmp_path, "10:00")
    rig.alpaca.fail_next("GET", "/account", lambda: httpx.Response(401, json={}))

    code, text = rig.watch("--seconds", "60")

    assert code == 1
    assert "aurex-bots stocks keys" in text


def test_running_bot_does_not_load_the_backtesting_engine() -> None:
    """Obraz na serwer nie ma silnika backtestów, a sam import zajmowałby około 190 MB."""
    code = (
        "import sys, aurex_bots.cli.stock_bot, aurex_bots.cli.stock_watch;"
        "print(sorted({'nautilus_trader', 'pandas', 'pyarrow'} & sys.modules.keys()))"
    )
    loaded = subprocess.check_output([sys.executable, "-c", code], text=True)  # noqa: S603
    assert loaded.strip() == "[]"
