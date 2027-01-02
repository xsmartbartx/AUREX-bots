"""Strażnik bota na akcje: bot, strażnik i atrapa Alpaki z jednym zegarem."""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping, Sequence
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from aurex_bots.core import ConfigurationError, KillSwitchLevel, Severity
from aurex_bots.integration.alpaca import AlpacaApiError
from aurex_bots.ledger import EventKind
from aurex_bots.monitoring import LedgerTotals, Note, Urgency, bot_messages, watchdog_messages
from aurex_bots.risk import load_policy
from aurex_bots.stocks import StockWatchdog, load_stock_watchdog
from aurex_bots.watchdog import Alert, SqliteChannel
from tests.unit.stocks.rig import MONDAY, TUESDAY, WEDNESDAY, Rig, flatten_command, order_flatten

ROOT = Path(__file__).resolve().parents[3]
LIMITS = load_stock_watchdog(ROOT / "config" / "watchdog-stocks.yaml")
NONE, PAUSE, FLATTEN = (
    KillSwitchLevel.NONE,
    KillSwitchLevel.PAUSE_ACCOUNT,
    KillSwitchLevel.FLATTEN,
)


class Pair:
    """``alive`` mówi, czy proces bota działa."""

    def __init__(self, directory: Path, steps: Mapping[date, Sequence[str]]) -> None:
        self.rig = Rig(directory, steps)
        self.alpaca = self.rig.alpaca
        self.alerts: list[Alert] = []
        self.alive = True
        self.dog = self.guard()

    def guard(self) -> StockWatchdog:
        return StockWatchdog(
            bot_id="stocks-test",
            limits=LIMITS,
            client=self.alpaca.trading(),
            clock=self.rig.clock,
            directory=self.rig.directory,
            alert=self.alerts.append,
        )

    def run(self, day: date, start: str, minutes: int = 1) -> None:
        """Co minutę krok bota, jeśli żyje, i krok strażnika."""
        moment = datetime.fromisoformat(f"{day}T{start}")
        for i in range(minutes):
            at = moment + timedelta(minutes=i)
            self.rig._move(at.date(), f"{at:%H:%M}")
            self.alpaca.match()
            if self.alive:
                self.rig.bot.tick()
            self.dog.step()

    def kill_bot(self) -> None:
        self.rig.bot.close()
        self.alive = False

    def revive_bot(self) -> None:
        self.rig.bot = self.rig.start()
        self.alive = True

    @property
    def level(self) -> KillSwitchLevel:
        return self.dog.kill_switch.account_level

    @property
    def messages(self) -> list[str]:
        return [a.message for a in self.alerts]


@pytest.fixture
def make(tmp_path: Path):
    pairs: list[Pair] = []

    def build(steps: Mapping[date, Sequence[str]] | None = None) -> Pair:
        pairs.append(Pair(tmp_path / "stocks-test", steps or {MONDAY: ["+AAA 0.1"]}))
        return pairs[-1]

    yield build
    for pair in pairs:
        pair.dog.close()
        pair.rig.bot.close()


def drop_stop(pair: Pair, symbol: str = "AAA") -> None:
    for order in pair.alpaca.live(symbol):
        if order["type"] == "stop":
            pair.alpaca._cancel(order)


# --- progi -----------------------------------------------------------------------------------


def test_thresholds_are_looser_than_the_policy_and_the_planned_gaps() -> None:
    limits = load_policy(ROOT / "config" / "risk-policy-stocks.yaml").limits
    assert limits.account_max_drawdown_pct < LIMITS.max_drawdown_pct
    assert limits.account_daily_loss_pct < LIMITS.max_daily_loss_pct
    assert limits.max_effective_leverage * 100 < LIMITS.max_exposure_pct
    # Przed splitem bot zdejmuje stop na ostatnie 10 minut sesji.
    assert LIMITS.unprotected_seconds > 10 * 60


# --- zdrowy bot ------------------------------------------------------------------------------


def test_two_normal_days_with_a_split_raise_no_alarm(make) -> None:
    pair = make({MONDAY: ["+AAA 0.1"], TUESDAY: ["+BBB 0.1"]})
    pair.alpaca.splits = [("AAA", TUESDAY, 4)]
    pair.run(MONDAY, "09:20", 60)
    pair.run(MONDAY, "15:40", 200)
    pair.alpaca.split("AAA", 4)
    pair.run(TUESDAY, "08:00", 180)
    assert sorted(pair.alpaca.positions) == ["AAA", "BBB"]
    assert pair.level is NONE
    assert pair.messages == []


# --- cisza -----------------------------------------------------------------------------------


def test_silent_bot_is_paused_after_a_quarter_and_closed_after_a_day(make) -> None:
    pair = make()
    pair.run(MONDAY, "09:35", 5)
    pair.kill_bot()
    pair.run(MONDAY, "09:40", 14)
    assert pair.level is NONE
    pair.run(MONDAY, "09:54", 3)
    assert pair.level is PAUSE
    assert pair.messages[0] == "brak pulsu bota"
    assert pair.alpaca.positions == {"AAA": Decimal(45)}
    assert pair.rig.stops() == [(Decimal(45), Decimal("90.00"))]
    pair.run(TUESDAY, "09:31", 5)
    assert pair.level is PAUSE
    pair.run(TUESDAY, "09:40", 5)
    assert pair.level is FLATTEN
    assert pair.alpaca.positions == {}
    assert pair.alpaca.live() == []


def test_returning_bot_obeys_the_pause(make) -> None:
    pair = make({TUESDAY: ["+BBB 0.1"]})
    pair.run(MONDAY, "15:00", 2)
    pair.kill_bot()
    pair.run(MONDAY, "15:02", 20)
    pair.revive_bot()
    pair.run(TUESDAY, "09:30", 15)
    assert pair.rig.sent("buy") == []
    assert pair.rig.bot.host.kill_switch.account_level is PAUSE


def test_dead_bot_leaves_no_waiting_purchases(make) -> None:
    pair = make()
    pair.alpaca.fills = False
    pair.run(MONDAY, "09:35")
    assert pair.rig.sent("buy") == ["AAA"]
    pair.kill_bot()
    pair.run(MONDAY, "09:36", 17)
    assert pair.alpaca.live() == []


def test_planned_stop_is_not_silence(make) -> None:
    pair = make()
    pair.run(MONDAY, "09:35", 5)
    pair.rig.bot.stop("zatrzymany ręcznie")
    pair.kill_bot()
    pair.run(MONDAY, "09:40", 60)
    pair.run(WEDNESDAY, "09:40", 60)
    assert pair.level is NONE
    assert pair.messages == []


def test_break_at_alpaca_is_not_blamed_on_the_bot(make) -> None:
    pair = make()
    pair.run(MONDAY, "09:35", 5)
    pair.alive = False  # bez Alpaki każdy krok bota kończy się błędem, więc pulsu nie ma
    for minute in range(40):
        for _ in range(2):
            pair.alpaca.fail_next("GET", "/clock")
        pair.run(MONDAY, f"10:{minute:02}")
    pair.run(MONDAY, "10:40", 5)
    pair.alive = True
    pair.run(MONDAY, "10:45", 5)
    assert pair.level is NONE
    assert len(pair.messages) == 2  # początek i koniec przerwy
    assert pair.messages[1] == "koniec: giełda nie odpowiada strażnikowi"


def test_dead_bot_is_found_despite_a_flaky_connection(make) -> None:
    pair = make()
    pair.run(MONDAY, "09:35", 5)
    pair.kill_bot()
    for minute in range(35):
        if minute % 2:
            for _ in range(2):
                pair.alpaca.fail_next("GET", "/clock")
        pair.run(MONDAY, f"{9 + (40 + minute) // 60}:{(40 + minute) % 60:02}".zfill(5))
    assert pair.level is PAUSE


# --- brak stop-lossa -------------------------------------------------------------------------


def test_dead_bot_and_a_position_without_a_stop_are_closed(make) -> None:
    pair = make()
    pair.alpaca.partial = Decimal(10)
    pair.run(MONDAY, "09:35")
    assert pair.alpaca.positions == {"AAA": Decimal(10)}
    pair.alpaca.partial = None
    pair.alpaca.fills = False  # reszta wejścia czeka, więc stop z OTO jest nieaktywny
    pair.kill_bot()
    pair.run(MONDAY, "09:36", 14)
    assert pair.level is NONE
    pair.alpaca.fills = True
    for order in pair.alpaca.live():
        order["limit_price"] = "1"
    pair.run(MONDAY, "09:50", 4)
    assert pair.level is FLATTEN
    assert pair.alpaca.positions == {}
    assert "bez pełnego stop-lossa: AAA" in pair.messages


def test_live_bot_that_cannot_restore_a_stop_is_only_paused(
    make, monkeypatch: pytest.MonkeyPatch
) -> None:
    pair = make()
    pair.run(MONDAY, "09:35", 5)
    drop_stop(pair)
    with monkeypatch.context() as patch:
        patch.setattr(pair.rig.bot._keeper, "keep", lambda *_a, **_k: None)
        pair.run(MONDAY, "09:40", 17)
    assert pair.level is PAUSE
    assert pair.alpaca.positions == {"AAA": Decimal(45)}
    pair.run(MONDAY, "09:57", 2)
    assert pair.rig.stops() == [(Decimal(45), Decimal("90.00"))]
    assert pair.messages[-1] == "każda pozycja ma znowu stop-loss"
    assert pair.alerts[-1].severity is Severity.INFO


def test_short_gaps_of_different_companies_do_not_add_up(make) -> None:
    pair = make({MONDAY: ["+AAA 0.1", "+BBB 0.1"]})
    pair.run(MONDAY, "09:35", 5)
    pair.kill_bot()
    pair.rig.bot.stop = lambda _reason: None  # type: ignore[method-assign]
    stops = {o["symbol"]: o for o in pair.alpaca.live()}
    for start, bare in (("09:40", "AAA"), ("09:47", "BBB"), ("09:54", "AAA")):
        for symbol, order in stops.items():
            order["status"] = "canceled" if symbol == bare else "new"
        pair.run(MONDAY, start, 7)
    assert "bez pełnego" not in " ".join(pair.messages)


def test_missing_stop_counts_only_during_the_session(make) -> None:
    pair = make()
    pair.run(MONDAY, "09:35", 5)
    pair.rig.bot.stop("na noc")
    pair.kill_bot()
    pair.run(MONDAY, "15:50")
    drop_stop(pair)
    pair.run(MONDAY, "15:51", 200)
    pair.run(TUESDAY, "09:20", 24)
    assert pair.messages == []
    pair.run(TUESDAY, "09:44", 3)
    assert pair.level is FLATTEN


# --- straty i wyłącznik ----------------------------------------------------------------------


def test_losses_are_measured_without_the_bot(make) -> None:
    pair = make()
    pair.run(MONDAY, "09:00", 2)
    pair.rig.bot.stop("test")
    pair.kill_bot()
    pair.alpaca.cash = Decimal(92_900)
    pair.run(MONDAY, "09:02")
    assert pair.level is PAUSE
    pair.alpaca.cash = Decimal(72_900)
    pair.run(MONDAY, "09:03")
    assert pair.level is FLATTEN


def test_watchdog_finishes_the_owners_kill_when_the_bot_is_dead(make) -> None:
    pair = make()
    pair.run(MONDAY, "09:35", 5)
    pair.kill_bot()
    order_flatten(pair.rig)
    pair.run(MONDAY, "09:40")
    assert pair.alpaca.positions == {"AAA": Decimal(45)}  # bot ma minutę na potwierdzenie
    pair.run(MONDAY, "09:41")
    assert pair.alpaca.positions == {}


def test_bot_that_confirmed_the_kill_gets_time_to_finish(make) -> None:
    pair = make()
    pair.run(MONDAY, "09:35", 5)
    pair.alpaca.fills = False
    order_flatten(pair.rig)
    pair.run(MONDAY, "09:40", 4)
    assert ("DELETE", "/positions") not in pair.alpaca.requests
    pair.run(MONDAY, "09:44", 2)
    assert ("DELETE", "/positions") in pair.alpaca.requests


def test_account_emptied_after_the_open_is_blocked_too(make) -> None:
    pair = make()
    pair.run(MONDAY, "09:35", 5)
    pair.rig.bot.stop("test")
    pair.kill_bot()
    order_flatten(pair.rig)
    pair.run(MONDAY, "17:00", 2)
    assert not pair.alpaca.suspended  # zlecenia zamykające czekają na otwarcie
    pair.run(TUESDAY, "09:31", 3)
    assert pair.alpaca.positions == {}
    assert pair.alpaca.suspended
    assert pair.messages.count("konto puste, nowe zlecenia zablokowane w Alpace") == 1


def test_closing_is_not_repeated_before_the_retry_time(make) -> None:
    pair = make()
    pair.run(MONDAY, "09:35", 5)
    pair.rig.bot.stop("test")
    pair.kill_bot()
    pair.alpaca.fills = False
    order_flatten(pair.rig)
    pair.run(MONDAY, "09:40")
    sent = [o["id"] for o in pair.alpaca.live()]
    pair.dog.step()
    assert [o["id"] for o in pair.alpaca.live()] == sent
    pair.run(MONDAY, "09:42")
    assert [o["id"] for o in pair.alpaca.live()] != sent


def test_borrowed_money_pauses_the_account(make) -> None:
    pair = make({})
    pair.run(MONDAY, "09:35")
    pair.alpaca.hold("AAA", "1200")  # 120 000 USD przy kapitale 100 000
    pair.alpaca.cash -= Decimal(120_000)
    pair.run(MONDAY, "09:36")
    assert pair.level is PAUSE
    assert "PAUSE_ACCOUNT: ekspozycja ponad próg strażnika" in pair.messages


def test_closing_orders_wait_for_the_open_without_being_resent(make) -> None:
    pair = make()
    pair.run(MONDAY, "09:35", 5)
    pair.rig.bot.stop("test")
    pair.kill_bot()
    order_flatten(pair.rig)
    pair.run(MONDAY, "17:00", 2)
    waiting = [o["id"] for o in pair.alpaca.live()]
    assert len(waiting) == 1
    pair.run(MONDAY, "17:02", 20)
    assert [o["id"] for o in pair.alpaca.live()] == waiting


# --- uruchamianie ----------------------------------------------------------------------------


def test_only_one_watchdog_and_only_with_working_keys(make) -> None:
    pair = make()
    with pytest.raises(ConfigurationError, match="już działa"):
        pair.guard()
    pair.alpaca.fail_next("GET", "/account", lambda: httpx.Response(401, json={}))
    with pytest.raises(AlpacaApiError):
        pair.guard()


# --- wiadomości dla właściciela --------------------------------------------------------------


def bot_notes(pair: Pair) -> list[Note]:
    ledger = pair.rig.bot.ledger
    describe = bot_messages(ledger, base=None, currency="USD")
    return [note for event in ledger.events() if (note := describe(event)) is not None]


def test_messages_name_the_company_and_the_result_of_the_day(make) -> None:
    pair = make({MONDAY: ["+BRK.B 0.1"], TUESDAY: ["-BRK.B"]})
    pair.run(MONDAY, "09:35", 5)
    pair.run(TUESDAY, "09:35", 5)
    texts = [n.text for n in bot_notes(pair)]
    assert "Kupno (wejście): 45 szt. BRK/B po 100.01 USD, opłata 0.00 USD" in texts
    assert "Sprzedaż (wyjście): 45 szt. BRK/B po 99.99 USD, opłata 0.00 USD" in texts
    assert "Wynik 15.01: -0.45 USD. Kapitał 99 999.55 USD" in texts


def test_loss_limit_mismatch_and_missing_data_reach_the_owner(make) -> None:
    pair = make()
    pair.run(MONDAY, "09:35", 2)
    pair.alpaca.hold("TSLA", "3")
    pair.run(MONDAY, "09:40", 4)
    pair.alpaca.cash -= Decimal(5_600)
    pair.run(MONDAY, "10:00")
    pair.rig.missing_sessions = 1
    pair.run(TUESDAY, "09:35")
    notes = bot_notes(pair)
    texts = "\n".join(n.text for n in notes)
    assert "Zapis bota nie zgadza się z giełdą: TSLA: na koncie 3" in texts
    assert "bot wstrzymany. Powód: dzienna strata bota. Do 16.01 00:00 UTC" in texts
    assert "Brak danych na 2024-01-16" in texts
    assert [n.text for n in notes if n.urgency is Urgency.CRITICAL] == [
        "BLOKADA, konto wstrzymane. Powód: rekonsyliacja"
    ]


def test_watchdog_messages_ring_for_its_own_blocks(make) -> None:
    pair = make()
    pair.run(MONDAY, "09:35", 5)
    pair.kill_bot()
    pair.run(MONDAY, "09:40", 17)
    describe = watchdog_messages("USD")
    events = list(pair.dog.ledger.events())
    notes = [n for e in events if (n := describe(e)) is not None]
    assert [n.text for n in notes if n.urgency is Urgency.CRITICAL] == [
        "BLOKADA, konto wstrzymane. Powód: brak pulsu bota"
    ]
    assert any(e.kind is EventKind.ALERT for e in events)


def test_slippage_is_counted_from_the_middle_of_the_market(make) -> None:
    pair = make({MONDAY: ["+AAA 0.1"], TUESDAY: ["-AAA"]})
    pair.run(MONDAY, "09:35", 5)
    pair.run(TUESDAY, "09:35", 5)
    readings = LedgerTotals(pair.rig.bot.ledger, "stocks-test").readings()
    totals = {r.name: r.value for r in readings}
    # 45 akcji w obie strony, po cencie na akcji: kupno po 100,01, sprzedaż po 99,99.
    assert totals["aurex_slippage_cost"] == Decimal("0.90")


# --- pełny dysk ------------------------------------------------------------------------------


def disk_is_full(dog: StockWatchdog, monkeypatch: pytest.MonkeyPatch, *, full: bool = True) -> None:
    """Dziennik strażnika i kanał do bota odmawiają zapisu, odczyt działa."""

    def refuse(*_: object, **__: object) -> None:
        msg = "database or disk is full"
        raise sqlite3.OperationalError(msg)

    monkeypatch.undo()
    if full:
        monkeypatch.setattr(dog.ledger, "append", refuse)
        monkeypatch.setattr(dog.ledger, "save_state", refuse)
        monkeypatch.setattr(SqliteChannel, "send_command", refuse)


def test_full_disk_does_not_stop_the_watchdog(make, monkeypatch: pytest.MonkeyPatch) -> None:
    pair = make()
    pair.run(MONDAY, "09:35", 5)
    pair.kill_bot()
    disk_is_full(pair.dog, monkeypatch)

    pair.run(MONDAY, "09:40", 20)
    assert pair.level is PAUSE
    assert any("nie może pisać w dzienniku" in m for m in pair.messages)
    assert sum("nie może pisać w dzienniku" in m for m in pair.messages) == 1
    pair.run(TUESDAY, "09:55", 5)
    assert pair.level is FLATTEN
    assert pair.alpaca.positions == {}
    assert pair.dog.journal.kill_switch_events() == ()

    disk_is_full(pair.dog, monkeypatch, full=False)
    pair.run(TUESDAY, "10:05")
    assert [e.level for e in pair.dog.journal.kill_switch_events()] == [PAUSE, FLATTEN]
    assert "zaległe wpisy strażnika są już w dzienniku" in pair.messages
    pair.dog.close()
    pair.dog = pair.guard()
    assert pair.level is FLATTEN


def test_owners_kill_works_on_a_full_disk(make, monkeypatch: pytest.MonkeyPatch) -> None:
    pair = make()
    pair.run(MONDAY, "09:35", 5)
    pair.kill_bot()
    disk_is_full(pair.dog, monkeypatch)

    command = flatten_command(pair.rig)
    with pytest.raises(sqlite3.OperationalError):
        pair.dog.forward(command)
    pair.run(MONDAY, "09:41", 3)
    assert pair.level is FLATTEN
    assert pair.alpaca.positions == {}


def test_unreadable_channel_file_counts_as_silence(make, monkeypatch: pytest.MonkeyPatch) -> None:
    pair = make()
    pair.run(MONDAY, "09:35", 5)

    def broken(*_: object) -> None:
        msg = "disk I/O error"
        raise sqlite3.OperationalError(msg)

    monkeypatch.setattr(pair.dog._file, "last_pulse", broken)
    monkeypatch.setattr(pair.dog._file, "commands", broken)
    pair.run(MONDAY, "09:40", 20)
    assert pair.level is PAUSE
    assert any("nie może czytać poleceń" in m for m in pair.messages)
