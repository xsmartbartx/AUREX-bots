"""Cały bot paper: od kwotowania do dziennika, także po nagłym końcu procesu."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from aurex_bots.core import (
    ConfigurationError,
    Initiator,
    IntentAction,
    KillSwitchLevel,
    Lifecycle,
    Quote,
)
from aurex_bots.ledger import EventKind, build_daily_report
from aurex_bots.paper import PaperConfig, PaperSession
from aurex_bots.strategies import Proposal
from tests import factories as f
from tests.unit.execution.helpers import costs
from tests.unit.paper.helpers import BOT, CLOSE, OPEN, START, Rig, Scripted


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[Rig]:
    opened = Rig(tmp_path / "bot")
    yield opened
    opened.session.close()


def test_every_step_from_signal_to_fill_is_in_the_ledger(rig: Rig) -> None:
    rig.day(OPEN)
    assert rig.position > 0
    rig.day(CLOSE)
    assert rig.position == 0
    kinds = rig.kinds()
    assert kinds.count("decision") == 2
    assert kinds.count("fill") == 2
    assert kinds.index("decision") < kinds.index("order") < kinds.index("fill")
    purposes = [item.purpose for item in rig.session.journal.fills()]
    assert purposes == ["entry", "exit"]
    assert rig.session.ledger.verify() == len(kinds)


def test_ledger_result_matches_the_account(rig: Rig) -> None:
    rig.day(OPEN)
    rig.tick(103_000)
    rig.day(CLOSE)
    rig.day(OPEN)
    report = build_daily_report(
        rig.session.ledger, BOT, rig.clock.now().date(), quote_currency="USD"
    )
    state = rig.session.venue.state()
    mark = Decimal(103_000)
    assert report.total.quantity == state.position
    assert report.total.net(mark) == state.cash + state.position * mark - 10_000


def test_restart_does_not_duplicate_anything(rig: Rig) -> None:
    rig.day(OPEN)
    before = rig.kinds()
    rig.restart()
    rig.tick()
    assert rig.kinds() == [*before, "bot_started"]


def test_planned_stop_is_recorded_with_a_reason(rig: Rig) -> None:
    rig.day(OPEN)
    rig.session.stop("aktualizacja")
    rig.start(rig.history)
    (event,) = rig.session.ledger.events(EventKind.BOT_STOPPED)
    assert event.body == {"reason": "aktualizacja"}
    assert len(rig.session.venue.state().open_orders) == 1  # stop-loss czeka dalej


def test_fills_unseen_by_a_dead_process_reach_the_ledger(rig: Rig) -> None:
    rig.session._mirror = lambda: None  # type: ignore[method-assign]
    rig.day(OPEN)
    assert "fill" not in rig.kinds()
    rig.restart()
    assert [item.purpose for item in rig.session.journal.fills()] == ["entry"]


def test_loss_limits_do_not_start_over_after_restart(rig: Rig) -> None:
    rig.tick()
    rig.day(OPEN)
    rig.tick(110_000)
    peak = rig.session.journal.baseline()
    assert peak is not None
    assert peak.peak > 10_000
    rig.tick(100_000)
    rig.restart()
    rig.tick()
    after = rig.session.journal.baseline()
    assert after == peak


def test_block_survives_restart_until_the_owner_lifts_it(rig: Rig) -> None:
    rig.tick()
    rig.session.host.kill_switch.pause_bot(BOT, initiator=Initiator.WATCHDOG, trigger="test")
    rig.restart()
    assert rig.session.host.kill_switch.is_bot_paused(BOT)
    rig.day(OPEN)
    assert rig.position == 0
    rig.session.host.kill_switch.resume_bot(
        BOT, reason="sprawdzone", initiator=Initiator.USER_CONSOLE, reauthenticated=True
    )
    rig.restart()
    rig.day(OPEN)
    assert rig.position > 0


def test_strategy_learns_about_a_stop_hit_before_the_restart(rig: Rig) -> None:
    rig.day(OPEN)
    rig.tick(89_000)
    rig.tick()
    assert rig.position == 0
    rig.restart()
    # Historia kończy się przed stopem, więc strategia dowie się o nim z następną świecą.
    assert [c.stopped_out for c in rig.strategy.seen] == [False]
    rig.day()
    assert [c.stopped_out for c in rig.strategy.seen] == [False, True]
    rig.restart()
    assert [(c.position_open, c.stopped_out) for c in rig.strategy.seen] == [
        (False, False),
        (False, True),
    ]


def test_warm_up_replays_what_the_strategy_saw(rig: Rig) -> None:
    plan = [None, OPEN, None, "stop", OPEN, CLOSE, None, OPEN]
    for step in plan:
        rig.price = Decimal(100_000)
        if step == "stop":
            rig.tick(89_000)
            rig.tick(100_000)
            rig.day()
        else:
            assert not isinstance(step, str)
            rig.day(step)
    seen = rig.strategy.seen
    assert {c.stopped_out for c in seen} == {True, False}
    rig.restart()
    assert rig.strategy.seen == seen


def test_flatten_completes_even_when_prices_arrive_very_often(rig: Rig) -> None:
    """Wcześniej każde kwotowanie anulowało zlecenie zamykające, zanim się wykonało."""
    rig.day(OPEN)
    rig.session.host.kill_switch.engage_account(
        KillSwitchLevel.FLATTEN, initiator=Initiator.USER_CONSOLE, trigger="test"
    )
    for _ in range(20):
        rig.tick(after=timedelta(milliseconds=50))
    assert rig.position == 0
    sells = [i for i in rig.session.journal.fills() if i.purpose == "exit"]
    assert len(sells) == 1
    assert rig.session.venue.state().open_orders == ()


def test_only_paper_bots_and_known_instruments(rig: Rig, tmp_path: Path) -> None:
    config = PaperConfig(
        bot=f.bot(instruments=["BTCUSD"], lifecycle=Lifecycle.BACKTEST),
        instrument=f.instrument(),
        policy=f.policy(),
        costs=costs(),
        starting_cash=Decimal(10_000),
        adv_notional=Decimal(1),
    )
    with pytest.raises(ConfigurationError, match="paper"):
        PaperSession(config, strategy=Scripted(), clock=rig.clock, directory=tmp_path / "x")
    assert not (tmp_path / "x").exists()
    other = Quote(
        instrument_id=f.ETH,
        bid=Decimal(1),
        ask=Decimal(1),
        bid_size=Decimal(1),
        ask_size=Decimal(1),
        received_at=rig.clock.now(),
    )
    rig.session.on_quote(other)
    assert rig.kinds() == ["bot_started"]


def test_rate_limit_counts_orders_from_before_the_restart(rig: Rig) -> None:
    rejected = Proposal(action=IntentAction.OPEN, rationale="test", stop_loss=Decimal(110_000))
    rig.day(rejected)
    rig.day(OPEN)
    decided = rig.clock.now() - timedelta(seconds=2)  # po decyzji były dwa kwotowania
    journal = rig.session.journal
    assert journal.order_times(START) == (decided,)
    assert journal.order_times(rig.clock.now()) == ()


def test_mismatch_is_recorded_when_it_starts_and_ends(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.tick()
    problems: list[tuple[str, ...]] = [("brak odpowiedzi",), ("brak odpowiedzi",), ()]
    original: Callable[[], None] = rig.session._mirror
    for problem in problems:
        monkeypatch.setattr(type(rig.session.executor), "mismatches", problem)
        original()
    events = list(rig.session.ledger.events(EventKind.MISMATCH))
    assert [e.body["problems"] for e in events] == [["brak odpowiedzi"], []]


@pytest.mark.parametrize(("hours_late", "decides"), [(3, True), (12, True), (13, False)])
def test_candle_missed_during_an_outage(rig: Rig, hours_late: int, decides: bool) -> None:
    rig.day()
    rig.session.close()
    start = rig.history[-1].start + timedelta(days=1)
    rig.clock.set(start + timedelta(days=1, hours=hours_late) - timedelta(seconds=2))
    rig.history.append(rig.history[-1].model_copy(update={"start": start}))
    rig.start(rig.history)
    rig.strategy.next = OPEN
    rig.tick()
    rig.tick()
    assert (rig.position > 0) is decides
    assert len(rig.strategy.seen) == len(rig.history)
    rig.restart()
    rig.strategy.next = OPEN
    decisions = rig.kinds().count("decision")
    rig.tick()
    assert rig.kinds().count("decision") == decisions  # jedna świeca, jedna decyzja


def test_new_bot_waits_for_its_first_candle(tmp_path: Path) -> None:
    rig = Rig(tmp_path / "old")
    rig.day()
    rig.session.close()
    rig.directory = tmp_path / "new"
    rig.start(rig.history)
    rig.strategy.next = OPEN
    rig.tick()
    rig.tick()
    assert rig.position == 0
    rig.session.close()
