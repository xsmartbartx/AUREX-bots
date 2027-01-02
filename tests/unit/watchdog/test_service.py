"""Reguły strażnika na sztucznym koncie: progi, własny zegar i awarie giełdy."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from aurex_bots.core import FixedClock, KillSwitchLevel, Quote
from aurex_bots.ledger import BufferedBotLedger, Ledger
from aurex_bots.risk import load_policy
from aurex_bots.watchdog import (
    AccountView,
    Alert,
    Command,
    GuardUnavailableError,
    Pulse,
    SqliteChannel,
    Watchdog,
    load_watchdog_config,
)
from tests import factories as f

ROOT = Path(__file__).parents[3]
CONFIG = load_watchdog_config(ROOT / "config" / "watchdog.yaml")
BOT = "trend-btc-01"
NONE, PAUSE, FLATTEN = (
    KillSwitchLevel.NONE,
    KillSwitchLevel.PAUSE_ACCOUNT,
    KillSwitchLevel.FLATTEN,
)


class FakeGuard:
    def __init__(self, clock: FixedClock) -> None:
        self.clock = clock
        self.cash = Decimal(8_000)
        self.position = Decimal("0.02")
        self.protected = Decimal("0.02")
        self.entries = 0
        self.online = True
        self.calls: list[str] = []

    def view(self) -> AccountView:
        if not self.online:
            msg = "brak połączenia"
            raise GuardUnavailableError(msg)
        return AccountView(
            as_of=self.clock.now(),
            cash=self.cash,
            position=self.position,
            protected=self.protected,
            entries=self.entries,
        )

    def cancel_entries(self) -> None:
        self.calls.append("cancel_entries")
        self.entries = 0

    def close_position(self, key: str) -> None:
        self.calls.append(key)


class Rig:
    def __init__(self, path: Path) -> None:
        self.clock = FixedClock(f.NOW)
        self.guard = FakeGuard(self.clock)
        self.channel = SqliteChannel(path / "channel.sqlite")
        self.ledger = Ledger(path / "watchdog.sqlite", self.clock)
        self.alerts: list[Alert] = []
        self.price = Decimal(100_000)
        self.rejections = 0
        self.beating = True
        self.quoting = True
        self.dog = Watchdog(
            bot_id=BOT,
            instrument=f.instrument(),
            config=CONFIG,
            guard=self.guard,
            channel=self.channel,
            journal=BufferedBotLedger(self.ledger, BOT, self.clock),
            clock=self.clock,
            alert=self.alerts.append,
        )

    def run(self, seconds: int, *, clock_error: timedelta = timedelta(0)) -> None:
        for _ in range(seconds):
            self.clock.advance(timedelta(seconds=1))
            if self.beating:
                self.channel.send_pulse(
                    Pulse(
                        bot_id=BOT,
                        sent_at=self.clock.now() + clock_error,
                        level=NONE,
                        rejections_in_row=self.rejections,
                    )
                )
            if self.quoting:
                self.dog.on_quote(
                    Quote(
                        instrument_id=f.BTC,
                        bid=self.price,
                        ask=self.price,
                        bid_size=Decimal(1),
                        ask_size=Decimal(1),
                        received_at=self.clock.now(),
                    )
                )
            self.dog.step()

    @property
    def level(self) -> KillSwitchLevel:
        return self.dog.kill_switch.account_level

    @property
    def triggers(self) -> list[str]:
        return [c.trigger for c in self.channel.commands(BOT)]


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[Rig]:
    opened = Rig(tmp_path)
    yield opened
    opened.ledger.close()
    opened.channel.close()


def test_thresholds_are_looser_than_the_risk_policy() -> None:
    limits = load_policy(ROOT / "config" / "risk-policy.yaml").limits
    assert limits.account_max_drawdown_pct < CONFIG.max_drawdown_pct
    assert limits.account_daily_loss_pct < CONFIG.max_daily_loss_pct
    assert limits.max_instrument_exposure_pct < CONFIG.max_exposure_pct


def test_channel_cannot_carry_a_release() -> None:
    with pytest.raises(ValidationError, match="bez jej zdejmowania"):
        Command(command_id="c-1", bot_id=BOT, level=NONE, trigger="t", issued_at=f.NOW)


def test_drawdown_is_measured_from_the_exchange(rig: Rig) -> None:
    rig.run(3)
    rig.guard.cash = Decimal(6_400)  # kapitał 8400 zamiast 10 000: 16% obsunięcia
    rig.run(3)
    assert rig.level is PAUSE  # dzienna strata ponad 4%
    rig.guard.cash = Decimal(6_300)  # 17%
    rig.run(1)
    assert rig.level is FLATTEN
    assert rig.triggers == [
        "dzienna strata ponad próg strażnika",
        "obsunięcie konta ponad próg strażnika",
    ]


def test_peak_and_day_start_survive_restart_and_midnight(rig: Rig) -> None:
    rig.run(1)
    rig.price = Decimal(110_000)
    rig.run(1)
    journal = BufferedBotLedger(rig.ledger, BOT, rig.clock)
    baseline = journal.baseline()
    assert baseline is not None
    assert (baseline.day_start_equity, baseline.peak) == (10_000, 10_200)
    rig.price = Decimal(105_000)
    rig.clock.advance(timedelta(hours=13))
    rig.run(1)
    baseline = journal.baseline()
    assert baseline is not None
    assert (baseline.day_start_equity, baseline.peak) == (10_100, 10_200)


def test_exposure_and_rejections_pause_the_account(rig: Rig) -> None:
    rig.run(1)
    rig.rejections = CONFIG.max_rejections_in_row
    rig.run(1)
    assert rig.triggers == ["seria zleceń odrzuconych przez giełdę"]


def test_exposure_pauses_the_account(rig: Rig) -> None:
    rig.guard.cash = Decimal(1_900)  # pozycja 2000 USD z 3900 USD kapitału
    rig.run(1)
    assert (rig.level, rig.triggers) == (PAUSE, ["ekspozycja ponad próg strażnika"])


def test_stale_prices_are_reported_and_not_used(rig: Rig) -> None:
    rig.run(1)
    rig.quoting = False
    rig.guard.cash = Decimal(1_000)
    rig.clock.advance(timedelta(seconds=CONFIG.max_quote_age_seconds))
    rig.run(1)
    assert rig.level is NONE
    assert [a.event for a in rig.alerts] == ["quotes"]


def test_exchange_outage_raises_an_alarm_and_does_not_stop_the_watchdog(rig: Rig) -> None:
    rig.run(1)
    rig.guard.online = False
    rig.beating = False
    rig.run(CONFIG.pulse_timeout_seconds)
    assert rig.level is PAUSE  # puls sprawdza także bez giełdy
    assert [a.event for a in rig.alerts] == ["venue", "pulse", "kill_switch"]
    rig.guard.online = True
    rig.guard.entries = 1
    rig.run(1)
    assert rig.guard.calls == ["cancel_entries"]


def test_wrong_clock_of_the_bot_does_not_hide_its_silence(rig: Rig) -> None:
    rig.run(1, clock_error=timedelta(days=1))
    rig.beating = False
    rig.run(CONFIG.pulse_timeout_seconds)
    assert rig.level is PAUSE


def test_silence_counts_from_the_start_of_the_watchdog(rig: Rig) -> None:
    rig.beating = False
    rig.run(CONFIG.pulse_timeout_seconds - 1)
    assert rig.level is NONE
    rig.run(1)
    assert rig.level is PAUSE


def test_small_leftovers_are_not_a_position(rig: Rig) -> None:
    rig.guard.position = Decimal("0.00009")  # mniej niż minimum giełdy
    rig.guard.protected = Decimal(0)
    rig.beating = False
    rig.run(CONFIG.takeover_seconds + 10)
    assert rig.level is PAUSE
    assert rig.guard.calls == []


def test_closing_is_retried_with_a_new_key(rig: Rig) -> None:
    rig.beating = False
    rig.run(CONFIG.takeover_seconds + 2 * CONFIG.close_retry_seconds)
    assert rig.level is FLATTEN
    keys = list(dict.fromkeys(rig.guard.calls))
    assert [k.rsplit(":", 1)[1] for k in keys] == ["0", "1", "2"]
    assert "position" in {a.event for a in rig.alerts}


def test_unprotected_time_must_be_continuous(rig: Rig) -> None:
    for _ in range(3):
        rig.guard.protected = Decimal(0)
        rig.run(CONFIG.unprotected_seconds - 5)
        rig.guard.protected = Decimal("0.02")
        rig.run(1)
    assert rig.level is NONE


def test_unreadable_command_is_reported_once_and_does_not_stop_the_watchdog(
    rig: Rig, tmp_path: Path
) -> None:
    with sqlite3.connect(next(tmp_path.glob("channel*"))) as db:
        db.execute("INSERT INTO commands (command_id, bot_id, body) VALUES ('x', ?, '{')", [BOT])
    db.close()
    rig.run(3)
    assert [a.event for a in rig.alerts] == ["channel"]
    assert rig.level is NONE
