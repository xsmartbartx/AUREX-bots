"""Dziennik: tylko dopisywanie, brak dubli i wykrywanie zmian w pliku."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest

from aurex_bots.core import FixedClock
from aurex_bots.ledger import EventKind, Ledger, LedgerError
from tests import factories as f


@pytest.fixture
def path(tmp_path: Path) -> Path:
    return tmp_path / "ledger.sqlite"


@pytest.fixture
def ledger(path: Path) -> Iterator[Ledger]:
    with Ledger(path, FixedClock(f.NOW)) as opened:
        yield opened


def add(ledger: Ledger, key: str, *, bot: str = "bot-1", hours: int = 0, value: int = 1) -> bool:
    return ledger.append(
        EventKind.EQUITY,
        key=key,
        bot_id=bot,
        occurred_at=f.NOW + timedelta(hours=hours),
        body={"value": value, "opis": "zażółć"},
    )


def test_append_is_idempotent_but_never_overwrites(ledger: Ledger) -> None:
    assert add(ledger, "a")
    assert not add(ledger, "a")
    with pytest.raises(LedgerError, match="inną treścią"):
        add(ledger, "a", value=2)
    assert add(ledger, "a", bot="bot-2")
    (first, second) = ledger.events()
    assert (first.seq, second.seq, first.body["opis"]) == (1, 2, "zażółć")
    assert second.previous == first.digest
    assert ledger.verify() == 2
    assert ledger.bots() == ["bot-1", "bot-2"]


def test_filters_by_bot_kind_and_time(ledger: Ledger) -> None:
    for hour in range(4):
        add(ledger, f"k{hour}", hours=hour)
    add(ledger, "inny", bot="bot-2", hours=1)
    ledger.append(EventKind.FILL, key="f", bot_id="bot-1", occurred_at=f.NOW, body={})
    found = ledger.events(
        EventKind.EQUITY,
        bot_id="bot-1",
        since=f.NOW + timedelta(hours=1),
        until=f.NOW + timedelta(hours=3),
    )
    assert [e.key for e in found] == ["k1", "k2"]
    assert ledger.has(EventKind.FILL, key="f", bot_id="bot-1")
    assert not ledger.has(EventKind.FILL, key="f", bot_id="bot-2")


def test_database_refuses_changes_to_events(ledger: Ledger, path: Path) -> None:
    add(ledger, "a")
    other = sqlite3.connect(path)
    for sql in ("UPDATE events SET body = '{}'", "DELETE FROM events"):
        with pytest.raises(sqlite3.IntegrityError, match="tylko do dopisywania"):
            other.execute(sql)
    other.close()


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE events SET body = replace(body, '1', '9') WHERE seq = 2",
        "UPDATE events SET occurred_at = '2020-01-01T00:00:00.000000+00:00' WHERE seq = 2",
        "DELETE FROM events WHERE seq = 2",
        "DELETE FROM events WHERE seq = 1",
    ],
)
def test_manual_edit_is_detected(ledger: Ledger, path: Path, sql: str) -> None:
    for key in ("a", "b", "c"):
        add(ledger, key)
    other = sqlite3.connect(path)
    other.executescript(f"DROP TRIGGER events_no_update; DROP TRIGGER events_no_delete; {sql};")
    other.close()
    with pytest.raises(LedgerError, match="został zmieniony"):
        ledger.verify()


def test_survives_reopening_and_keeps_mutable_state_apart(path: Path) -> None:
    clock = FixedClock(f.NOW)
    with Ledger(path, clock) as ledger:
        add(ledger, "a")
        assert ledger.load_state("bot-1") is None
        ledger.save_state("bot-1", {"peak": "1"})
        ledger.save_state("bot-1", {"peak": "2"})
    with Ledger(path, clock) as again:
        assert not add(again, "a")
        assert add(again, "b")
        assert again.verify() == 2
        assert again.load_state("bot-1") == {"peak": "2"}
