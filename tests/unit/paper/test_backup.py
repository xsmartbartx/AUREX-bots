"""Kopia zrobiona w trakcie pracy bota pozwala wrócić do handlu."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from aurex_bots.core import Initiator, KillSwitchLevel
from aurex_bots.paper.backup import backup_bot
from tests.unit.paper.helpers import OPEN
from tests.unit.paper.test_watchdog import Pair


@pytest.fixture
def pair(tmp_path: Path) -> Iterator[Pair]:
    pair = Pair(tmp_path / "bot")
    yield pair
    pair.guard.close()
    pair.rig.session.close()


def test_bot_returns_from_a_copy_with_position_stop_and_block(pair: Pair, tmp_path: Path) -> None:
    rig = pair.rig
    pair.run(5)
    rig.day(OPEN)
    rig.session.host.kill_switch.engage_account(
        KillSwitchLevel.PAUSE_ACCOUNT, trigger="ćwiczenie", initiator=Initiator.USER_CONSOLE
    )
    pair.run(5)
    position = rig.position
    assert position > 0
    copy = backup_bot(rig.directory, tmp_path / "kopie", rig.clock)
    assert sorted(p.name for p in copy.iterdir()) == [
        "channel.sqlite",
        "ledger.sqlite",
        "orders.sqlite",
        "venue.sqlite",
        "watchdog.sqlite",
    ]
    before = rig.kinds()

    rig.session.close()
    rig.directory = copy
    rig.start(rig.history)
    rig.tick()
    assert rig.position == position
    assert len(rig.session.venue.state().open_orders) == 1  # stop-loss
    assert rig.session.host.kill_switch.account_level is KillSwitchLevel.PAUSE_ACCOUNT
    assert rig.session.executor.mismatches == ()
    assert rig.kinds() == [*before, "bot_started"]


def test_ledger_older_than_the_venue_catches_up(pair: Pair, tmp_path: Path) -> None:
    """Między kopiowaniem dziennika a giełdy bot zdążył kupić."""
    rig = pair.rig
    pair.run(5)
    early = backup_bot(rig.directory, tmp_path / "a", rig.clock)
    rig.day(OPEN)
    late = backup_bot(rig.directory, tmp_path / "b", rig.clock)
    (early / "ledger.sqlite").replace(late / "ledger.sqlite")
    position = rig.position
    rig.session.close()
    rig.directory = late
    rig.start(rig.history)
    rig.tick()
    assert rig.position == position > 0
    assert [item.purpose for item in rig.session.journal.fills()] == ["entry"]
    assert rig.session.executor.mismatches == ()
