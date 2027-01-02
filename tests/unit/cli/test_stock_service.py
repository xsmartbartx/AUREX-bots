"""``stocks service`` i strażnik z konsolą: prośby na wejściu, stan dla panelu na wyjściu."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest

from aurex_bots.cli.main import build_parser
from aurex_bots.cli.stock_service import BotService
from aurex_bots.control import (
    BOT_LEDGER,
    BOT_VIEW,
    WATCHDOG_LEDGER,
    WATCHDOG_VIEW,
    BotView,
    ControlAction,
    ControlRequest,
    RequestBox,
    RequestResult,
    ResultBox,
    ResultStatus,
    RunState,
    WatchdogView,
    read_password_file,
    read_view,
    set_password,
    sign,
    valid_for,
)
from aurex_bots.core import ConfigurationError, Initiator, KillSwitchLevel
from aurex_bots.integration.alpaca import AlpacaTransportError
from aurex_bots.stocks import (
    CHANNEL_FILE,
    LEDGER_FILE,
    BotRelease,
    ProcessLock,
    StockWatchdog,
    load_stock_watchdog,
)
from aurex_bots.stocks.lock import WATCHDOG_LOCK
from aurex_bots.watchdog import Command, Pulse, SqliteChannel
from tests.unit.cli.test_stock_bot import ROOT, LiveAlpaca, Rig

PHRASE = "przykładowe hasło testowe"
BOT = "stocks-paper-01"


class Site:
    """Katalogi jak na serwerze: dane bota, prośby, widok dla panelu i klucz publiczny."""

    def __init__(self, tmp_path: Path, start: str = "09:22") -> None:
        self.path = tmp_path
        self.rig = Rig(tmp_path, start)
        self.requests = RequestBox(tmp_path / "inbox")
        self.results = ResultBox(tmp_path / "view" / "results")
        set_password(tmp_path / "console", tmp_path / "control", PHRASE, actor="właściciel")
        self.count = 0
        self.opened: BotService | None = None

    @property
    def service(self) -> BotService:
        if self.opened is None:
            self.opened = self.open()
        return self.opened

    def shared(self) -> list[str]:
        argv = ["--bot", str(self.rig._bot("paper")), "--dir", str(self.path / "stocks")]
        argv += ["--requests", str(self.path / "inbox"), "--view", str(self.path / "view")]
        return [*argv, "--control-key", str(self.path / "control"), "--secrets", "brak-kluczy"]

    def open(self, lifecycle: str = "paper") -> BotService:
        argv = ["stocks", "service", *self.shared(), "--study", str(self.rig._study())]
        argv += ["--policy", str(ROOT / "config/risk-policy-stocks.yaml")]
        argv += ["--fees", str(ROOT / "config/fees/alpaca-stocks.yaml")]
        argv += ["--catalog", str(ROOT / "config/console/strategies.yaml")]
        self.rig._bot(lifecycle)
        return BotService(build_parser().parse_args(argv), self.rig.context())

    def restart(self) -> None:
        self.service.close()
        self.opened = None

    def run(self, seconds: int = 1) -> None:
        for _ in range(seconds):
            self.service.step()
            self.rig.time.sleep(1)

    def send(self, action: ControlAction, *, signed: bool = False, **extra: object) -> str:
        self.count += 1
        now = self.rig.now()
        name = f"req-{self.count}"
        fields = {"request_id": name, "target": BOT, "action": action, "actor": "właściciel"}
        times = {"issued_at": now, "expires_at": now + valid_for(action)}
        request = ControlRequest.model_validate(fields | times | extra)
        if signed:
            saved = read_password_file(self.path / "console")
            assert saved is not None
            key = saved.unlock(PHRASE)
            assert key is not None
            request = sign(request, key)
        self.requests.send(request)
        return name

    def ask(self, action: ControlAction, *, signed: bool = False, **extra: object) -> RequestResult:
        """Wysyła prośbę, daje programowi sekundę i zwraca jego ostatnią odpowiedź."""
        name = self.send(action, signed=signed, **extra)
        self.run()
        return self.answer(name)

    def answer(self, name: str, source: str = "bot") -> RequestResult:
        found = [r for r in self.results.results() if (r.request_id, r.source) == (name, source)]
        assert found, f"{source} nie odpowiedział na {name}"
        return found[-1]

    @property
    def view(self) -> BotView:
        view = read_view(self.path / "view", BOT_VIEW, BotView)
        assert view is not None
        return view

    def trading_bot(self) -> None:
        """Bot po zgodzie właściciela, z pierwszą pozycją."""
        assert self.ask(ControlAction.START, signed=True).status is ResultStatus.DONE
        assert self.ask(ControlAction.RELEASE, signed=True).status is ResultStatus.DONE
        while not self.rig.alpaca.positions and f"{self.rig.now():%H:%M}" < "14:40":
            self.run(30)
        self.run(35)  # następny krok bota i świeży stan dla panelu
        assert list(self.rig.alpaca.positions) == ["AAA"]


@pytest.fixture
def site(tmp_path: Path):
    opened = Site(tmp_path)
    yield opened
    if opened.opened is not None:
        opened.opened.close()


# --- start i zatrzymanie ----------------------------------------------------------------------


def test_service_starts_with_the_bot_stopped(site: Site) -> None:
    site.run(40)
    assert site.view.state is RunState.STOPPED
    assert site.view.account is not None
    assert site.view.account.equity == 100_000
    assert {m for m, _ in site.rig.alpaca.requests} == {"GET"}


def test_start_needs_the_password_and_the_first_one_only_pauses(site: Site) -> None:
    assert site.ask(ControlAction.START).status is ResultStatus.REFUSED
    assert site.view.state is RunState.STOPPED

    answer = site.ask(ControlAction.START, signed=True)

    assert answer.status is ResultStatus.DONE
    assert "blokada" in answer.message
    assert site.view.state is RunState.RUNNING
    assert ["pierwszy start" in b.trigger for b in site.view.blocks] == [True]


def test_bot_trades_only_after_the_release_and_the_panel_sees_it(site: Site) -> None:
    site.trading_bot()

    view = site.view
    (position,) = view.positions
    assert position.symbol == "AAA"
    assert position.stop is not None
    assert position.protected == position.quantity
    assert [o.type for o in view.orders] == ["stop"]
    assert view.blocks == ()
    used = {limit.name: limit for limit in view.limits}
    assert 0 < used["Największe ryzyko do stop-lossa"].used <= Decimal("0.5")
    assert 0 < used["Największa spółka"].used <= 10
    assert (site.path / "view" / BOT_LEDGER).is_file()


def test_wanted_state_survives_a_restart(site: Site) -> None:
    site.ask(ControlAction.START, signed=True)
    site.restart()
    site.run()
    assert site.view.state is RunState.RUNNING

    assert site.ask(ControlAction.STOP).status is ResultStatus.DONE
    site.restart()
    site.run()
    assert site.view.state is RunState.STOPPED


def test_draft_bot_cannot_be_started(site: Site) -> None:
    site.opened = site.open("draft")
    answer = site.ask(ControlAction.START, signed=True)
    assert answer.status is ResultStatus.REFUSED
    assert "a nie paper" in answer.message
    site.run(3)
    assert site.view.state is RunState.STOPPED


def test_only_one_program_per_bot(site: Site) -> None:
    site.run()
    with pytest.raises(ConfigurationError, match="już działa"):
        site.open()


# --- pauza i wyłącznik ------------------------------------------------------------------------


def test_pause_works_at_once_without_a_password(site: Site) -> None:
    site.trading_bot()
    answer = site.ask(ControlAction.PAUSE)
    assert answer.status is ResultStatus.DONE
    assert "PAUSE_BOT" in {b.level for b in site.view.blocks}
    assert list(site.rig.alpaca.positions) == ["AAA"]
    assert site.view.positions[0].stop is not None


@pytest.mark.parametrize("running", [True, False])
def test_kill_empties_and_blocks_the_account(site: Site, running: bool) -> None:
    site.trading_bot()
    if not running:
        site.ask(ControlAction.STOP)
    answer = site.ask(ControlAction.KILL)
    assert answer.status is ResultStatus.DONE, answer.message
    assert site.rig.alpaca.positions == {}
    assert site.rig.alpaca.live() == []
    assert site.rig.alpaca.suspended
    assert site.view.account is not None
    assert site.view.account.suspended
    assert "FLATTEN" in {b.level for b in site.view.blocks}


def test_kill_does_not_depend_on_the_channel_file(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    site.trading_bot()

    def broken(*_: object, **__: object) -> None:
        msg = "database is locked"
        raise sqlite3.OperationalError(msg)

    monkeypatch.setattr("aurex_bots.watchdog.SqliteChannel.send_command", broken)
    assert site.ask(ControlAction.KILL).status is ResultStatus.DONE
    assert site.rig.alpaca.positions == {}


def test_failed_kill_says_so(site: Site) -> None:
    site.trading_bot()
    site.rig.alpaca.fills = False
    name = site.send(ControlAction.KILL)
    site.run()
    answer = site.answer(name)
    assert answer.status is ResultStatus.ACCEPTED
    assert "Zamykanie trwa" in answer.message
    assert "nie ma pewności" in answer.message
    assert "kill.sh" in answer.message

    site.rig.alpaca.fills = True
    site.run(60)
    assert site.answer(name).status is ResultStatus.DONE
    assert site.rig.alpaca.positions == {}
    assert site.rig.alpaca.suspended


def slow_download(site: Site, meanwhile: Callable[[], object], *, request_s: float = 60) -> None:
    """Pobieranie danych trwa kilka minut, a ``meanwhile`` dzieje się na jego początku."""
    pending = [meanwhile]

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v2/stocks/bars":
            if pending:
                pending.pop()()
            site.rig.time.sleep(request_s)
        return LiveAlpaca.handle(site.rig.alpaca, request)

    site.rig.alpaca.handle = handle  # type: ignore[method-assign]


def test_kill_works_in_the_middle_of_a_long_download(site: Site) -> None:
    site.rig.alpaca.hold("BBB", "5")
    site.rig.time.sleep(900)  # po otwarciu giełdy
    names: list[str] = []
    slow_download(site, lambda: names.append(site.send(ControlAction.KILL)))
    asked_at = site.rig.now()
    assert site.ask(ControlAction.START, signed=True).status is ResultStatus.DONE

    answer = site.answer(names[0])
    assert answer.status is ResultStatus.DONE, answer.message
    assert (answer.at - asked_at).total_seconds() < 150
    assert (site.rig.now() - asked_at).total_seconds() > 240  # pobieranie trwało dalej
    assert site.rig.alpaca.positions == {}
    assert site.rig.alpaca.suspended


def test_release_interrupts_the_download_instead_of_expiring(site: Site) -> None:
    names: list[str] = []
    ask = lambda: names.append(site.send(ControlAction.RELEASE, signed=True))  # noqa: E731
    slow_download(site, ask, request_s=30)
    assert site.ask(ControlAction.START, signed=True).status is ResultStatus.DONE
    site.run()

    answer = site.answer(names[0])
    assert answer.status is ResultStatus.DONE, answer.message
    assert "Bot wraca do pracy" in answer.message
    site.run(60)
    assert site.view.state is RunState.RUNNING
    assert site.view.blocks == ()


def test_stop_interrupts_the_download(site: Site) -> None:
    names: list[str] = []
    slow_download(site, lambda: names.append(site.send(ControlAction.STOP)))
    site.ask(ControlAction.START, signed=True)
    site.run()

    assert site.answer(names[0]).status is ResultStatus.DONE
    assert site.view.state is RunState.STOPPED


def test_kill_sent_when_alpaca_is_silent_works_when_it_returns(site: Site) -> None:
    silent: list[bool] = []

    def handle(request: httpx.Request) -> httpx.Response:
        if not silent:
            return LiveAlpaca.handle(site.rig.alpaca, request)
        site.rig.time.sleep(12)
        raise httpx.ReadTimeout("", request=request)

    site.rig.alpaca.handle = handle  # type: ignore[method-assign]
    site.trading_bot()
    silent.append(True)
    name = site.send(ControlAction.KILL)
    for _ in range(12):
        site.run()
    assert list(site.rig.alpaca.positions) == ["AAA"]
    answer = site.answer(name)
    assert answer.status is ResultStatus.ACCEPTED
    assert "Zamykanie trwa" in answer.message
    assert "kill.sh" in answer.message
    answers = [r for r in site.results.results() if (r.request_id, r.source) == (name, "bot")]
    assert len(answers) == 2  # „zamykam” i „zamykanie trwa”, bez powtórek co próbę

    silent.clear()
    site.run(60)
    assert site.rig.alpaca.positions == {}  # blokada z kanału dokończyła to, co przerwała cisza
    assert site.answer(name).status is ResultStatus.DONE
    assert site.rig.alpaca.suspended


def test_kill_before_the_opening_leaves_the_rest_to_the_watchdog(site: Site) -> None:
    site.rig.alpaca.hold("BBB", "5")  # 9:22, giełda otworzy się za osiem minut
    answer = site.ask(ControlAction.KILL)
    assert answer.status is ResultStatus.DONE
    assert "zamkną się po otwarciu" in answer.message
    assert "Strażnik sprawdzi to po otwarciu" in answer.message
    assert "jeszcze raz" not in answer.message
    watch(site, 700)
    assert site.rig.alpaca.positions == {}
    assert site.rig.alpaca.suspended


def test_kill_waits_for_a_program_that_was_down(site: Site) -> None:
    site.trading_bot()
    site.restart()
    name = site.send(ControlAction.KILL)
    site.rig.time.sleep(600)
    site.run()
    assert site.answer(name).status is ResultStatus.DONE
    assert site.rig.alpaca.positions == {}


def test_old_kill_does_not_undo_a_later_release(site: Site) -> None:
    site.ask(ControlAction.START, signed=True)
    site.restart()
    name = site.send(ControlAction.KILL)
    site.rig.time.sleep(5)
    directory = site.path / "stocks" / BOT
    with BotRelease(directory, BOT, site.rig) as release:
        blockade = release.blockade(Decimal(100_000), max_drawdown_pct=Decimal(20))
        assert blockade is not None
        release.release(blockade, reason="terminal", decided_at=site.rig.now())
    site.run()
    assert site.answer(name).status is ResultStatus.REFUSED
    assert "zdjęto później" in site.answer(name).message
    assert not site.rig.alpaca.suspended
    watch(site, 5)
    assert "zdjęto później" in site.answer(name, "watchdog").message


def test_late_release_is_answered(site: Site) -> None:
    site.ask(ControlAction.START, signed=True)
    site.restart()
    name = site.send(ControlAction.RELEASE, signed=True)
    site.rig.time.sleep(200)
    site.run()
    assert "po terminie" in site.answer(name).message
    assert site.view.blocks != ()


# --- zdjęcie blokady --------------------------------------------------------------------------


def test_release_brings_the_bot_back_after_a_kill(site: Site) -> None:
    site.trading_bot()
    site.ask(ControlAction.KILL)

    assert site.ask(ControlAction.RELEASE).status is ResultStatus.REFUSED
    assert site.rig.alpaca.suspended

    answer = site.ask(ControlAction.RELEASE, signed=True)
    assert answer.status is ResultStatus.DONE, answer.message
    assert not site.rig.alpaca.suspended
    site.run(2)
    assert site.view.state is RunState.RUNNING
    assert site.view.blocks == ()


@pytest.mark.parametrize("killed", [True, False])
def test_release_before_the_first_start_is_refused(site: Site, *, killed: bool) -> None:
    assert SILENT in watch(site, 1000)  # blokada strażnika z czasu, gdy bot jeszcze nie działał
    if killed:
        assert site.ask(ControlAction.KILL).status is ResultStatus.DONE
        watch(site, 5)
    site.run(40)  # świeży stan dla panelu
    blocks = [(b.level, b.trigger) for b in site.view.blocks]
    assert blocks
    suspended = site.rig.alpaca.suspended

    answer = site.ask(ControlAction.RELEASE, signed=True)

    assert answer.status is ResultStatus.REFUSED
    assert "Najpierw użyj „Uruchom bota”" in answer.message
    site.run(40)
    assert [(b.level, b.trigger) for b in site.view.blocks] == blocks
    assert site.rig.alpaca.suspended == suspended
    # Odmowa niczego nie zapisuje w katalogu bota.
    assert not (site.path / "stocks" / BOT / LEDGER_FILE).exists()

    assert site.ask(ControlAction.START, signed=True).status is ResultStatus.DONE
    assert any("pierwszy start" in b.trigger for b in site.view.blocks)
    answer = site.ask(ControlAction.RELEASE, signed=True)
    assert answer.status is ResultStatus.DONE, answer.message
    text = watch_with_the_program(site, 120)
    assert "bot działa" in text.splitlines()[-2]
    assert "blokada" not in text.splitlines()[-2]
    assert site.view.blocks == ()
    assert not site.rig.alpaca.suspended


def test_release_waits_for_a_position_to_disappear(site: Site) -> None:
    site.trading_bot()
    site.ask(ControlAction.KILL)
    site.rig.alpaca.hold("BBB", "5")
    answer = site.ask(ControlAction.RELEASE, signed=True)
    assert answer.status is ResultStatus.REFUSED
    assert "zostały pozycje" in answer.message
    assert site.rig.alpaca.suspended


def test_release_after_a_drawdown_needs_the_exact_percent(site: Site) -> None:
    site.trading_bot()
    site.rig.alpaca.cash -= Decimal(25_000)
    site.run(65)
    assert site.rig.alpaca.positions == {}
    assert site.view.needs_consent
    percent = site.view.drawdown_pct

    for wrong in ({}, {"drawdown_consent": percent - 1}):
        answer = site.ask(ControlAction.RELEASE, signed=True, **wrong)
        assert answer.status is ResultStatus.REFUSED
        assert f"{percent:.1f}%" in answer.message
    consent = Decimal(f"{percent:.1f}")
    answer = site.ask(ControlAction.RELEASE, signed=True, drawdown_consent=consent)
    assert answer.status is ResultStatus.DONE, answer.message


def test_release_waits_for_the_watchdog_to_let_go(site: Site) -> None:
    site.ask(ControlAction.START, signed=True)
    dog = StockWatchdog(
        bot_id=BOT,
        limits=load_stock_watchdog(ROOT / "config/watchdog-stocks.yaml"),
        client=site.rig.alpaca.trading(site.rig.time),
        clock=site.rig,
        directory=site.path / "stocks" / BOT,
        alert=lambda _: None,
    )
    site.rig.after.append((site.rig.time.now - 1000 + 5, dog.close))
    assert site.ask(ControlAction.RELEASE, signed=True).status is ResultStatus.DONE


@pytest.mark.parametrize("action", [ControlAction.PAUSE, ControlAction.KILL])
def test_block_sent_during_a_release_wins(site: Site, action: ControlAction) -> None:
    site.ask(ControlAction.START, signed=True)
    site.rig.time.sleep(900)  # po otwarciu giełdy
    site.rig.alpaca.hold("BBB", "5")
    names: list[str] = []
    lock = ProcessLock(site.path / "stocks" / BOT / WATCHDOG_LOCK, busy="strażnik")
    start = site.rig.time.now - 1000
    site.rig.after.append((start + 10, lambda: names.append(site.send(action))))
    site.rig.after.append((start + 20, lock.close))
    asked_at = site.rig.now()

    released = site.ask(ControlAction.RELEASE, signed=True)

    assert released.status is ResultStatus.REFUSED
    assert "nowsza prośba" in released.message
    answer = site.answer(names[0])
    assert answer.status is ResultStatus.DONE, answer.message
    assert (answer.at - asked_at).total_seconds() < 20  # od razu, bez czekania na strażnika
    site.run(65)
    level = "FLATTEN" if action is ControlAction.KILL else "PAUSE_BOT"
    assert level in {b.level for b in site.view.blocks}
    assert (site.rig.alpaca.positions == {}) is (action is ControlAction.KILL)
    assert site.rig.alpaca.suspended is (action is ControlAction.KILL)
    watch(site, 5)
    assert site.answer(names[0], "watchdog").status is ResultStatus.DONE


def test_block_that_arrives_just_after_the_last_look_still_counts(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    site.ask(ControlAction.START, signed=True)
    names: list[str] = []
    release = BotRelease.release

    def slow(self: BotRelease, *args: Any, **kwargs: Any) -> None:
        site.rig.time.sleep(2)
        names.append(site.send(ControlAction.KILL))
        site.rig.time.sleep(2)
        release(self, *args, **kwargs)

    monkeypatch.setattr(BotRelease, "release", slow)
    site.ask(ControlAction.RELEASE, signed=True)
    site.run(35)
    assert site.answer(names[0]).status is ResultStatus.DONE
    assert "FLATTEN" in {b.level for b in site.view.blocks}
    assert site.rig.alpaca.suspended


def test_kill_from_the_terminal_during_a_release_wins(site: Site) -> None:
    site.ask(ControlAction.START, signed=True)
    directory = site.path / "stocks" / BOT
    lock = ProcessLock(directory / WATCHDOG_LOCK, busy="strażnik")

    def kill() -> None:
        with SqliteChannel(directory / CHANNEL_FILE) as channel:
            command = Command(
                command_id="cmd-1",
                bot_id=BOT,
                level=KillSwitchLevel.FLATTEN,
                trigger="terminal",
                initiator=Initiator.USER_CONSOLE,
                issued_at=site.rig.now(),
            )
            channel.send_command(command)

    start = site.rig.time.now - 1000
    site.rig.after += [(start + 10, kill), (start + 20, lock.close)]
    answer = site.ask(ControlAction.RELEASE, signed=True)
    assert answer.status is ResultStatus.REFUSED
    assert "terminal" in answer.message
    site.run(35)
    assert "FLATTEN" in {b.level for b in site.view.blocks}


def test_release_works_when_the_watchdog_passed_the_kill_on(site: Site) -> None:
    """Strażnik przesyła wyłącznik dalej ze swoją godziną. To nie jest nowsza blokada."""
    site.trading_bot()
    site.ask(ControlAction.KILL)
    name = site.send(ControlAction.RELEASE, signed=True)
    site.service.close()  # strażnik zobaczy wyłącznik dopiero po prośbie o zdjęcie
    site.opened = None
    site.rig.time.sleep(3)
    done = lambda: site.results.answer(  # noqa: E731
        RequestResult(
            request_id=name, source="bot", status=ResultStatus.DONE, message="ok", at=site.rig.now()
        )
    )
    site.rig.after.append((site.rig.time.now - 1000 + 5, done))
    watch(site, 10)
    site.run()
    assert "Blokada zdjęta" in site.answer(name).message


@pytest.mark.parametrize("action", [ControlAction.PAUSE, ControlAction.KILL, ControlAction.STOP])
def test_block_survives_a_crash_before_it_is_saved(
    site: Site, monkeypatch: pytest.MonkeyPatch, action: ControlAction
) -> None:
    site.trading_bot()
    name = site.send(action)

    class PowerCut(BaseException):
        pass

    def cut(*_: object, **__: object) -> None:
        raise PowerCut

    with monkeypatch.context() as patch:
        for method in ("_block", "_set_wanted"):
            patch.setattr(BotService, method, cut)
        with pytest.raises(PowerCut):
            site.run()
    site.restart()
    site.run()
    assert site.answer(name).status is ResultStatus.DONE
    assert (site.rig.alpaca.positions == {}) is (action is ControlAction.KILL)

    count = len(site.results.results())
    site.restart()
    site.run()
    assert len(site.results.results()) == count  # wykonana prośba już nie wraca


# --- awarie -----------------------------------------------------------------------------------


def test_refused_keys_do_not_end_the_program(site: Site) -> None:
    site.trading_bot()
    read_at = site.view.account.read_at  # type: ignore[union-attr]
    before = len(site.rig.alpaca.requests)

    def refused() -> httpx.Response:
        return httpx.Response(401, json={"message": "unauthorized."})

    for path in ("/account", "/clock", "/positions", "/orders"):
        for _ in range(3):
            site.rig.alpaca.fail_next("GET", path, refused)
    site.run(120)

    view = site.view
    assert view.state is RunState.TROUBLE
    assert "stocks keys" in view.message
    assert view.account is not None
    assert view.account.read_at < view.at  # panel pokaże, że dane są stare
    assert view.account.read_at >= read_at
    # Bez ważnych kluczy program pyta rzadko.
    assert len(site.rig.alpaca.requests) - before < 12


def test_broken_panel_directory_does_not_stop_the_bot(site: Site) -> None:
    (site.path / "view").write_text("to jest plik", encoding="utf-8")
    site.send(ControlAction.START, signed=True)
    site.run(65)
    assert site.service._session is not None
    assert "bot pracuje dalej" in site.rig.out.getvalue()


# --- pełny dysk -------------------------------------------------------------------------------


def disk_is_full(patch: pytest.MonkeyPatch) -> None:
    def refuse(*_: object, **__: object) -> None:
        msg = "database or disk is full"
        raise sqlite3.OperationalError(msg)

    for target in ("ledger.Ledger.append", "ledger.Ledger.save_state"):
        patch.setattr(f"aurex_bots.{target}", refuse)
    for name in ("send_pulse", "send_command"):
        patch.setattr(f"aurex_bots.watchdog.SqliteChannel.{name}", refuse)
    patch.setattr("aurex_bots.cli.stock_service.save_wanted", refuse)


def test_bot_returns_after_a_full_disk(site: Site, monkeypatch: pytest.MonkeyPatch) -> None:
    site.trading_bot()
    held = dict(site.rig.alpaca.positions)
    with monkeypatch.context() as full:
        disk_is_full(full)
        site.run(200)
        assert "disk is full" in site.view.message
        assert site.rig.alpaca.positions == held
    site.run(120)
    assert site.view.state is RunState.RUNNING
    assert site.rig.alpaca.positions == held


def test_stop_works_on_a_full_disk(site: Site, monkeypatch: pytest.MonkeyPatch) -> None:
    site.trading_bot()
    with monkeypatch.context() as full:
        disk_is_full(full)
        name = site.send(ControlAction.STOP)
        site.run(100)
        assert site.service._session is None
    site.run(60)
    assert site.answer(name).status is ResultStatus.DONE
    assert site.view.state is RunState.STOPPED


# --- strażnik ---------------------------------------------------------------------------------


def watch(site: Site, seconds: int) -> str:
    argv = ["stocks", "watchdog", *site.shared(), "--seconds", str(seconds)]
    argv += ["--limits", str(ROOT / "config/watchdog-stocks.yaml")]
    code, text = site.rig._main(argv)
    assert code == 0, text
    return text


def test_watchdog_kills_without_the_bot_program(site: Site) -> None:
    site.trading_bot()
    site.ask(ControlAction.STOP)
    site.restart()
    name = site.send(ControlAction.KILL)

    watch(site, 40)

    assert site.answer(name, "watchdog").status is ResultStatus.DONE
    assert site.rig.alpaca.positions == {}
    assert site.rig.alpaca.suspended
    view = read_view(site.path / "view", WATCHDOG_VIEW, WatchdogView)
    assert view is not None
    assert view.level == KillSwitchLevel.FLATTEN.name
    assert (site.path / "view" / WATCHDOG_LEDGER).is_file()


def watch_with_the_program(site: Site, seconds: int, *, alive_for: int | None = None) -> str:
    """Strażnik obok programu bota, który pracuje przez pierwsze ``alive_for`` sekund."""
    passed = site.rig.time.now - 1000
    for second in range(0, seconds if alive_for is None else alive_for, 10):
        site.rig.after.append((passed + second, site.service.step))
    return watch(site, seconds)


SILENT = "PAUSE_ACCOUNT: brak pulsu bota"


@pytest.mark.parametrize("was_running", [False, True])
def test_bot_switched_off_by_the_owner_raises_no_alarm(site: Site, *, was_running: bool) -> None:
    if was_running:
        site.ask(ControlAction.START, signed=True)
        site.ask(ControlAction.STOP)
    site.restart()

    text = watch_with_the_program(site, 3000)

    assert "bot jest wyłączony" in text
    assert "brak pulsu" not in text
    assert "blokada" not in text


@pytest.mark.parametrize("running", [False, True])
def test_dead_program_raises_the_alarm(site: Site, *, running: bool) -> None:
    if running:
        site.ask(ControlAction.START, signed=True)
    assert SILENT not in watch_with_the_program(site, 900, alive_for=100)
    assert SILENT in watch(site, 1000)


@pytest.mark.parametrize("running", [False, True])
def test_program_that_did_not_come_back_raises_the_alarm(site: Site, *, running: bool) -> None:
    if running:
        site.ask(ControlAction.START, signed=True)
    else:
        site.run(3)
    site.restart()
    assert SILENT in watch(site, 1000)


@pytest.mark.parametrize("last", ["zwykły", "zatrzymany", "czekający"])
@pytest.mark.parametrize("reason", ["dysk", "sieć"])
def test_bot_that_cannot_get_up_raises_the_alarm(
    site: Site, monkeypatch: pytest.MonkeyPatch, reason: str, last: str
) -> None:
    site.ask(ControlAction.START, signed=True)
    site.restart()
    if last != "zwykły":
        # Tak zostawiał puls program w starszej wersji albo zatrzymany tuż po starcie.
        flags = {"stopped": last == "zatrzymany", "waiting": last == "czekający"}
        with SqliteChannel(site.path / "stocks" / BOT / CHANNEL_FILE) as channel:
            pulse = channel.last_pulse(BOT)
            assert pulse is not None
            channel.send_pulse(pulse.model_copy(update=flags))

    def fail(*_: object, **__: object) -> None:
        if reason == "sieć":
            msg = "zegar: brak pewnej odpowiedzi"
            raise AlpacaTransportError(msg)
        msg = "database or disk is full"
        raise sqlite3.OperationalError(msg)

    monkeypatch.setattr("aurex_bots.cli.stock_service.open_bot", fail)
    text = watch_with_the_program(site, 1100)

    assert SILENT in text
    assert site.view.state is RunState.TROUBLE


def test_failed_first_step_after_the_start_is_not_a_switched_off_bot(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    site.run(3)

    def fail(*_: object) -> None:
        msg = "zegar: brak pewnej odpowiedzi"
        raise AlpacaTransportError(msg)

    monkeypatch.setattr("aurex_bots.stocks.StockBot.tick", fail)
    site.ask(ControlAction.START, signed=True)
    assert SILENT in watch_with_the_program(site, 1100)


def test_switched_off_bot_leaves_its_positions_guarded(site: Site) -> None:
    site.rig.alpaca.hold("AAA", "10")  # bez stop-lossa
    site.rig.start += timedelta(minutes=30)  # sesja trwa

    text = watch_with_the_program(site, 1100)

    assert "bez pełnego stop-lossa: AAA" in text
    assert SILENT not in text
    assert site.rig.alpaca.positions == {}


def test_program_pulse_keeps_what_the_bot_last_reported(site: Site) -> None:
    site.run(1)
    with SqliteChannel(site.path / "stocks" / BOT / CHANNEL_FILE) as channel:
        first = channel.last_pulse(BOT)
        assert first is not None
        empty = Pulse(bot_id=BOT, sent_at=first.sent_at, level=KillSwitchLevel.NONE, waiting=True)
        assert first == empty
        channel.send_pulse(first.model_copy(update={"rejections_in_row": 12, "waiting": False}))
        site.run(40)
        later = channel.last_pulse(BOT)
    assert later is not None
    assert (later.rejections_in_row, later.waiting) == (12, True)
    assert later.sent_at > first.sent_at


def test_watchdog_steps_aside_only_for_a_signed_release(site: Site) -> None:
    site.send(ControlAction.RELEASE)
    assert "zdejmuje blokadę" not in watch(site, 20)

    name = site.send(ControlAction.RELEASE, signed=True)
    done = RequestResult(
        request_id=name, source="bot", status=ResultStatus.DONE, message="ok", at=site.rig.now()
    )
    site.rig.after.append((site.rig.time.now - 1000 + 10, lambda: site.results.answer(done)))
    text = watch(site, 60)
    assert text.count("właściciel zdejmuje blokadę") == 1
    assert text.count("pilnuje konta paper") == 3  # dwa starty testu i powrót po zdjęciu blokady
