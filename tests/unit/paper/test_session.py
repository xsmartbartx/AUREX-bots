"""Cały bot paper: od kwotowania do dziennika, także po nagłym końcu procesu."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from aurex_bots.core import (
    Candle,
    ConfigurationError,
    FixedClock,
    Initiator,
    IntentAction,
    KillSwitchLevel,
    Lifecycle,
    Quote,
)
from aurex_bots.ledger import EventKind, build_daily_report
from aurex_bots.paper import PaperConfig, PaperSession
from aurex_bots.strategies import Proposal, StrategyContext
from tests import factories as f
from tests.unit.execution.helpers import costs

START = datetime(2026, 1, 1, tzinfo=UTC)
DAY = timedelta(days=1)
OPEN = Proposal(action=IntentAction.OPEN, rationale="test", stop_loss=Decimal(90_000))
CLOSE = Proposal(action=IntentAction.CLOSE, rationale="test")
BOT = "trend-btc-01"


class Scripted:
    """Strategia, która proponuje to, co każe test, i zapamiętuje, co jej powiedziano."""

    name = "time_series_momentum"
    version = "0.1.0"
    interval = 86_400
    warmup = 1

    def __init__(self) -> None:
        self.next: Proposal | None = None
        self.seen: list[StrategyContext] = []

    def on_candle(self, candle: Candle, context: StrategyContext) -> Proposal | None:
        self.seen.append(context)
        return self.next


class Rig:
    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.clock = FixedClock(START + timedelta(hours=1))
        self.history: list[Candle] = []
        self.price = Decimal(100_000)
        self.start()

    def start(self, history: Sequence[Candle] = ()) -> PaperSession:
        """Nowy proces na tych samych plikach."""
        self.strategy = Scripted()
        self.session = PaperSession(
            PaperConfig(
                bot=f.bot(instruments=["BTCUSD"]),
                instrument=f.instrument(),
                policy=f.policy(),
                costs=costs(),
                starting_cash=Decimal(10_000),
                adv_notional=Decimal(1_000_000_000),
            ),
            strategy=self.strategy,
            clock=self.clock,
            directory=self.directory,
            history=history,
        )
        return self.session

    def restart(self) -> PaperSession:
        self.session.close()
        return self.start(self.history)

    def tick(self, price: int | None = None, *, after: timedelta = timedelta(seconds=1)) -> None:
        if price is not None:
            self.price = Decimal(price)
        self.clock.advance(after)
        self.session.on_quote(
            Quote(
                instrument_id=f.BTC,
                bid=self.price,
                ask=self.price,
                bid_size=Decimal(10),
                ask_size=Decimal(10),
                received_at=self.clock.now(),
            )
        )

    def day(self, proposal: Proposal | None = None) -> None:
        """Kończy dobę: kwotowanie tuż po północy, zamknięta świeca i dwa kwotowania."""
        start = self.clock.now().replace(hour=0, minute=0, second=0, microsecond=0)
        self.tick(after=start + DAY - self.clock.now())
        candle = Candle(
            instrument_id=f.BTC,
            interval=86_400,
            start=start,
            open=self.price,
            high=self.price,
            low=self.price,
            close=self.price,
            volume=Decimal(1),
        )
        self.history.append(candle)
        self.strategy.next = proposal
        self.session.on_candle(candle)
        self.tick()
        self.tick()

    @property
    def position(self) -> Decimal:
        return self.session.venue.state().position

    def kinds(self) -> list[str]:
        return [e.kind.value for e in self.session.ledger.events()]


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
