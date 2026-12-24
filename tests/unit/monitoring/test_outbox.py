"""Kolejka alertów: nic nie ginie, nic nie wstrzymuje bota."""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from concurrent.futures import wait
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from aurex_bots.core import FixedClock, Severity
from aurex_bots.ledger import BotLedger, Ledger, LedgerEvent
from aurex_bots.monitoring import DeliveryError, Note, Notifier, Outbox, Urgency
from tests.unit.monitoring.helpers import OFFLINE, FakeChannel

START = datetime(2026, 1, 1, 23, 0, tzinfo=UTC)
BOT = "bot-1"


def describe(event: LedgerEvent) -> Note | None:
    if event.body["name"] == "cisza":
        return None
    urgent = event.body["severity"] == "ERROR"
    urgency = Urgency.CRITICAL if urgent else Urgency.NORMAL
    return Note(event.occurred_at, event.body["message"], urgency)


class Desk:
    """Dziennik z kolejką jednego kanału; ``restart`` udaje nowy proces."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.clock = FixedClock(START)
        self.channel = FakeChannel()
        self.reports: list[str] = []
        self.describe: Callable[[LedgerEvent], Note | None] = describe
        self.ledger = Ledger(path, self.clock)

    def start(self) -> Notifier:
        self.outbox = Outbox(
            self.ledger,
            bot_id=BOT,
            title="Bot",
            describe=self.describe,
            channel=self.channel,
            clock=self.clock,
            since=self.clock.now(),
        )
        self.notifier = Notifier(
            [(self.outbox, self.channel)], clock=self.clock, report=self.reports.append
        )
        return self.notifier

    def restart(self) -> Notifier:
        self.ledger.close()
        self.ledger = Ledger(self.path, self.clock)
        return self.start()

    def say(self, message: str, severity: Severity = Severity.WARN, name: str = "x") -> None:
        BotLedger(self.ledger, BOT, self.clock).record_alert(name, severity, message)

    def turn(self, seconds: float = 1) -> None:
        """Wysyła, czeka na wątek kanału i zbiera wynik."""
        self.clock.advance(timedelta(seconds=seconds))
        self.notifier.poll()
        wait([lane.sending for lane in self.notifier._lanes if lane.sending], timeout=5)
        self.notifier.poll()


@pytest.fixture
def desk(tmp_path: Path) -> Iterator[Desk]:
    desk = Desk(tmp_path / "ledger.sqlite")
    yield desk
    desk.notifier.close()
    desk.ledger.close()


def test_history_from_before_the_first_use_is_skipped(desk: Desk) -> None:
    desk.say("stare")
    desk.clock.advance(timedelta(seconds=1))
    desk.start()
    desk.say("nowe")
    desk.turn()
    assert desk.channel.sent == [("Bot\n23:00 UTC  nowe", Urgency.NORMAL)]
    desk.turn()
    assert len(desk.channel.sent) == 1


def test_pending_messages_go_out_together_with_the_highest_urgency(desk: Desk) -> None:
    desk.start()
    desk.say("pierwsza", Severity.ERROR)
    desk.say("nieważne", name="cisza")
    desk.say("druga")
    desk.turn()
    ((text, urgency),) = desk.channel.sent
    assert text.splitlines() == ["Bot", "23:00 UTC  pierwsza", "23:00 UTC  druga"]
    assert urgency is Urgency.CRITICAL


def test_outage_and_restart_lose_nothing(desk: Desk) -> None:
    desk.start()
    desk.channel.error = OFFLINE
    desk.say("w trakcie awarii")
    desk.turn()
    assert desk.notifier.failing == ("test",)
    desk.restart()
    desk.clock.advance(timedelta(hours=2))
    desk.say("po restarcie")
    desk.channel.error = None
    desk.turn()
    ((text, _),) = desk.channel.sent
    # Zdarzenie z poprzedniego dnia ma datę.
    assert text.splitlines()[1:] == [
        "01.01 23:00 UTC  w trakcie awarii",
        "01:00 UTC  po restarcie",
    ]
    desk.restart()
    desk.turn()
    assert len(desk.channel.sent) == 1


def test_retries_slow_down_and_report_once(desk: Desk) -> None:
    desk.start()
    desk.channel.error = OFFLINE
    desk.say("x")
    for _ in range(60):
        desk.turn()
    # Po 1, 6, 16 i 36 sekundach.
    assert desk.channel.attempts == 4
    assert desk.reports == ["test: wiadomość nie doszła (brak odpowiedzi (ConnectError)), ponawiam"]
    desk.channel.error = None
    desk.turn(300)
    assert desk.reports[-1] == "test: wysyłka znów działa"
    assert desk.notifier.failing == ()


@pytest.mark.parametrize(
    ("error", "silent_for"),
    [
        (DeliveryError("zły token", permanent=True), 890),
        (DeliveryError("za często", retry_after=120), 110),
        (ZeroDivisionError("błąd w kanale"), 3),
    ],
)
def test_pause_depends_on_the_error(desk: Desk, error: Exception, silent_for: int) -> None:
    desk.start()
    desk.channel.error = error
    desk.say("x")
    desk.turn()
    desk.turn(silent_for)
    assert desk.channel.attempts == 1
    desk.turn(15)
    assert desk.channel.attempts == 2


def test_phone_gets_only_urgent_messages(desk: Desk) -> None:
    desk.channel = FakeChannel(minimum=Urgency.CRITICAL)
    desk.start()
    desk.say("zwykła")
    desk.turn()
    assert desk.channel.sent == []
    desk.say("pilna", Severity.ERROR)
    desk.turn()
    assert desk.channel.text == "Bot\n23:00 UTC  pilna"


def test_long_backlog_is_split_and_a_long_line_is_cut(desk: Desk) -> None:
    desk.channel = FakeChannel(max_length=60)
    desk.start()
    desk.say("a" * 30)
    desk.say("b" * 30)
    desk.say("c" * 100)
    for _ in range(3):
        desk.turn()
    assert [text[17:18] for text, _ in desk.channel.sent] == ["a", "b", "c"]
    assert all(len(text) <= 60 for text, _ in desk.channel.sent)
    assert desk.channel.sent[-1][0].endswith("c…")


def test_error_in_a_description_does_not_block_the_queue(desk: Desk) -> None:
    desk.describe = lambda event: describe(event) if event.seq > 1 else event.body["brak"]
    desk.start()
    desk.say("zepsuta")
    desk.say("dobra")
    desk.turn()
    lines = desk.channel.text.splitlines()
    assert lines[1].endswith("Zdarzenie alert nr 1: błąd opisu (KeyError), sprawdź dziennik")
    assert lines[2].endswith("dobra")


def test_slow_channel_never_holds_the_loop(desk: Desk) -> None:
    release = threading.Event()
    desk.start()
    desk.channel.send = lambda *_: release.wait(5)  # type: ignore[method-assign]
    desk.say("x")
    for _ in range(3):
        desk.notifier.poll()  # wraca, choć kanał wciąż wysyła
    assert not release.is_set()
    release.set()


def test_closing_sends_the_last_message(desk: Desk) -> None:
    notifier = desk.start()
    desk.say("w drodze")
    notifier.poll()
    desk.say("Bot zatrzymany")
    notifier.close()
    assert desk.channel.text.endswith("Bot zatrzymany")
    desk.restart()
    desk.turn()
    assert len(desk.channel.sent) == 2
