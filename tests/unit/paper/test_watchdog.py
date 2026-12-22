"""Bot i strażnik na jednej giełdzie: co się dzieje, gdy bot przestaje działać."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from aurex_bots.core import Initiator, KillSwitchLevel, OrderStatus
from aurex_bots.execution import OrderKind
from aurex_bots.ledger import EventKind, build_daily_report
from aurex_bots.paper import PaperWatchdog
from aurex_bots.paper.session import CHANNEL_FILE
from aurex_bots.watchdog import Alert, Command, SqliteChannel, load_watchdog_config
from tests.unit.paper.helpers import BOT, CONFIG, OPEN, START, Rig

LIMITS = load_watchdog_config(Path(__file__).parents[3] / "config" / "watchdog.yaml")
FLATTEN = KillSwitchLevel.FLATTEN
PAUSE = KillSwitchLevel.PAUSE_ACCOUNT


class Pair:
    """Dwa procesy z jednym zegarem. ``alive`` mówi, czy proces bota działa."""

    def __init__(self, directory: Path) -> None:
        self.rig = Rig(directory)
        self.alerts: list[Alert] = []
        self.alive = True
        self.start_guard()

    def start_guard(self) -> None:
        self.guard = PaperWatchdog(
            CONFIG,
            LIMITS,
            clock=self.rig.clock,
            directory=self.rig.directory,
            alert=self.alerts.append,
        )

    def run(self, seconds: int, price: int | None = None) -> None:
        if price is not None:
            self.rig.price = Decimal(price)
        for _ in range(seconds):
            self.rig.clock.advance(timedelta(seconds=1))
            if self.alive:
                self.rig.session.on_quote(self.rig.quote())
                self.rig.session.heartbeat()
            self.guard.on_quote(self.rig.quote())
            self.guard.tick()

    def open_position(self) -> None:
        self.run(5)
        self.rig.day(OPEN)
        assert self.rig.position > 0
        self.run(5)

    def kill_bot(self) -> None:
        self.rig.session.close()
        self.alive = False

    def revive_bot(self) -> None:
        self.rig.start(self.rig.history)
        self.alive = True

    @property
    def level(self) -> KillSwitchLevel:
        return self.guard.watchdog.kill_switch.account_level

    @property
    def bot_level(self) -> KillSwitchLevel:
        return self.rig.session.host.kill_switch.account_level

    @property
    def position(self) -> Decimal:
        return self.guard.venue.state().position

    def close(self) -> None:
        self.guard.close()
        if self.alive:
            self.rig.session.close()


@pytest.fixture
def pair(tmp_path: Path) -> Iterator[Pair]:
    opened = Pair(tmp_path / "bot")
    yield opened
    opened.close()


def test_healthy_bot_is_left_alone(pair: Pair) -> None:
    pair.open_position()
    pair.run(200, 99_000)
    assert pair.level is KillSwitchLevel.NONE
    assert pair.position > 0
    assert pair.alerts == []


def test_silent_bot_is_blocked_then_its_position_closed(pair: Pair) -> None:
    pair.open_position()
    pair.kill_bot()
    pair.run(50)
    assert pair.level is KillSwitchLevel.NONE
    pair.run(20)
    assert pair.level is PAUSE
    assert pair.position > 0  # stop-loss na giełdzie dalej pracuje
    pair.run(800)
    assert pair.position > 0
    pair.run(60)
    assert pair.level is FLATTEN
    assert pair.position == 0
    assert pair.guard.venue.state().open_orders == ()


def test_bot_accepts_what_the_watchdog_did_and_stays_blocked(pair: Pair) -> None:
    pair.open_position()
    pair.kill_bot()
    pair.run(1000)
    pair.revive_bot()
    pair.run(100)
    session = pair.rig.session
    assert pair.bot_level is FLATTEN
    assert session.executor.mismatches == ()
    assert session.executor.position_quantity() == 0
    assert [i.purpose for i in session.journal.fills()] == ["entry", "emergency"]
    pair.rig.day(OPEN)
    assert pair.position == 0
    # Po decyzji właściciela stare polecenie nie wraca, nawet po restarcie.
    session.host.kill_switch.release_account(
        KillSwitchLevel.NONE,
        reason="sprawdzone",
        initiator=Initiator.USER_CONSOLE,
        reauthenticated=True,
    )
    pair.run(10)
    session.close()
    pair.revive_bot()
    pair.run(100)
    assert pair.bot_level is KillSwitchLevel.NONE
    assert session.executor.mismatches == ()
    report = build_daily_report(
        pair.rig.session.ledger, BOT, pair.rig.history[0].start.date(), quote_currency="USD"
    )
    assert report.bot_id == BOT


def test_stop_loss_still_works_while_the_bot_is_dead(pair: Pair) -> None:
    pair.open_position()
    pair.kill_bot()
    pair.run(100)
    pair.run(5, 89_000)
    assert pair.position == 0
    pair.revive_bot()
    pair.run(5, 89_000)
    purposes = [i.purpose for i in pair.rig.session.journal.fills()]
    assert purposes == ["entry", "stop"]


def test_live_bot_executes_the_order_itself(pair: Pair) -> None:
    pair.open_position()
    pair.guard.watchdog.kill_switch.engage_account(
        FLATTEN, trigger="ćwiczenie", initiator=Initiator.WATCHDOG
    )
    pair.run(10)
    assert pair.bot_level is FLATTEN
    assert pair.position == 0
    assert [i.purpose for i in pair.rig.session.journal.fills()] == ["entry", "exit"]


def test_disobedient_bot_is_overruled(pair: Pair, monkeypatch: pytest.MonkeyPatch) -> None:
    pair.open_position()
    monkeypatch.setattr(pair.rig.session.host, "_flatten", lambda *_: None)
    pair.guard.watchdog.kill_switch.engage_account(
        FLATTEN, trigger="ćwiczenie", initiator=Initiator.WATCHDOG
    )
    pair.run(85)
    assert pair.position > 0
    pair.run(15)
    assert pair.position == 0
    assert pair.rig.session.executor.mismatches == ()


def test_position_without_a_stop_is_closed(pair: Pair, monkeypatch: pytest.MonkeyPatch) -> None:
    pair.open_position()
    monkeypatch.setattr(pair.rig.session.executor, "_protect", lambda: None)
    for order in pair.guard.venue.state().open_orders:
        pair.guard.venue.cancel(order.client_order_id)
    pair.run(110)
    assert pair.level is not FLATTEN
    pair.run(30)
    assert pair.level is FLATTEN
    assert pair.position == 0


def test_planned_stop_is_not_an_outage(pair: Pair) -> None:
    pair.open_position()
    pair.rig.session.stop("aktualizacja")
    pair.alive = False
    pair.run(1000)
    assert pair.level is KillSwitchLevel.NONE
    assert pair.position > 0
    # Straty strażnik mierzy dalej sam, a bez bota zamyka od razu.
    pair.guard.watchdog.kill_switch.engage_account(
        FLATTEN, trigger="ćwiczenie", initiator=Initiator.WATCHDOG
    )
    pair.run(5)
    assert pair.position == 0


def test_block_survives_restart_of_the_watchdog(pair: Pair) -> None:
    pair.open_position()
    pair.kill_bot()
    pair.run(100)
    assert pair.level is PAUSE
    pair.guard.close()
    pair.start_guard()
    assert pair.level is PAUSE
    pair.revive_bot()
    pair.run(10)
    assert pair.bot_level is PAUSE
    commands = list(pair.rig.session.ledger.events(EventKind.COMMAND))
    assert [c.body["trigger"] for c in commands] == ["brak pulsu bota"]


def test_alerts_are_raised_once_and_called_off(pair: Pair) -> None:
    pair.run(5)
    pair.kill_bot()
    pair.run(200)
    pair.revive_bot()
    pair.run(10)
    assert [(a.severity.value, a.event) for a in pair.alerts] == [
        ("WARN", "pulse"),
        ("ERROR", "kill_switch"),
        ("INFO", "pulse"),
    ]


def halt(pair: Pair, level: KillSwitchLevel) -> None:
    with SqliteChannel(pair.rig.directory / CHANNEL_FILE) as channel:
        channel.send_command(
            Command(
                command_id=f"halt-{level}",
                bot_id=BOT,
                level=level,
                trigger="decyzja właściciela",
                initiator=Initiator.USER_CONSOLE,
                issued_at=pair.rig.clock.now(),
            )
        )


def test_owner_can_pause_the_bot_alone(pair: Pair) -> None:
    pair.open_position()
    held = pair.position
    halt(pair, KillSwitchLevel.PAUSE_BOT)
    pair.run(5)
    assert pair.rig.session.host.kill_switch.is_bot_paused(BOT)
    assert pair.level is KillSwitchLevel.NONE
    assert pair.position == held
    assert pair.guard.venue.state().open_orders != ()  # stop-loss pracuje dalej


def test_waiting_entry_of_a_dead_bot_is_cancelled(pair: Pair) -> None:
    pair.run(5)
    pair.rig.strategy.next = OPEN
    pair.rig.session.on_candle(pair.rig.candle(START))
    pair.kill_bot()
    pair.run(50, 103_000)  # cena uciekła ponad limit wejścia
    assert len(pair.guard.venue.state().open_orders) == 1
    pair.run(20)
    assert pair.level is PAUSE
    pair.run(20, 100_000)
    assert pair.guard.venue.state().open_orders == ()
    assert pair.position == 0


def test_watchdog_without_a_price_reports_and_keeps_trying(pair: Pair) -> None:
    pair.open_position()
    pair.kill_bot()
    pair.run(61)
    pair.guard.guard.quote = None
    halt(pair, FLATTEN)
    pair.guard.tick()
    assert pair.position > 0
    assert "nie ma ceny" in pair.alerts[-1].message
    pair.run(5)
    assert pair.position == 0


def test_owner_can_stop_everything_even_if_the_bot_is_dead(pair: Pair) -> None:
    pair.open_position()
    pair.kill_bot()
    pair.run(61)
    halt(pair, FLATTEN)
    pair.run(5)
    assert pair.position == 0
    pair.revive_bot()
    pair.run(5)
    event = pair.rig.session.host.kill_switch.events[-1]
    assert (event.level, event.initiator) == (FLATTEN, Initiator.USER_CONSOLE)


def test_slow_market_fills_one_closing_order_piece_by_piece(pair: Pair) -> None:
    pair.open_position()
    held = pair.position
    pair.kill_bot()
    pair.run(61)
    pair.rig.size = Decimal("0.0005")
    pair.guard.watchdog.kill_switch.engage_account(
        FLATTEN, trigger="ćwiczenie", initiator=Initiator.WATCHDOG
    )
    pair.run(6)
    (order,) = pair.guard.venue.state().open_orders
    assert (order.quantity, order.filled) == (held, Decimal("0.0025"))
    # Bot wraca w trakcie: nie dokłada stop-lossa, który zablokowałby monety strażnikowi.
    pair.revive_bot()
    pair.run(20)
    session = pair.rig.session
    stops = [o for o in session.orders.orders() if o.kind is OrderKind.STOP]
    assert not any(o.status is OrderStatus.REJECTED for o in stops)
    pair.rig.size = Decimal(10)
    pair.run(60)
    assert pair.position == 0
    assert session.executor.mismatches == ()
