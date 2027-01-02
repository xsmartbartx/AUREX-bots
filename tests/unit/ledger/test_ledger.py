"""Dziennik: tylko dopisywanie, brak dubli i wykrywanie zmian w pliku."""

from __future__ import annotations

import contextlib
import sqlite3
from collections.abc import Iterator
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from aurex_bots.core import FixedClock, Severity
from aurex_bots.ledger import BotLedger, BufferedBotLedger, EventKind, Ledger, LedgerError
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


# --- pełny dysk ------------------------------------------------------------------------------


def fill_disk(ledger: Ledger, *, full: bool = True) -> None:
    """Prawdziwy błąd SQLite „database or disk is full”, a nie jego atrapa."""
    size = 1 if full else 1_000_000
    ledger._db.execute(f"PRAGMA max_page_count = {size}")


def crowd(ledger: Ledger) -> None:
    """Zapełnia wolne strony, żeby następny wpis potrzebował nowej."""
    fill_disk(ledger)
    with contextlib.suppress(sqlite3.Error):
        for n in range(1_000):
            add(ledger, f"wypełnienie-{n}", value=n)
        pytest.fail("dysk się nie zapełnił")


def test_conflicting_entry_does_not_hold_the_next_ones(ledger: Ledger) -> None:
    journal = BufferedBotLedger(ledger, "bot-1", FixedClock(f.NOW))
    crowd(ledger)
    journal.record_command("polecenie", f.NOW, {"pełne": "x" * 5_000})
    journal.record_command("następne", f.NOW, {"pełne": "x" * 5_000})
    fill_disk(ledger, full=False)
    BotLedger(ledger, "bot-1", FixedClock(f.NOW)).record_command("polecenie", f.NOW, {"inne": 1})

    assert journal.flush() is not None
    assert journal.flush() is None
    assert BotLedger(ledger, "bot-1", FixedClock(f.NOW)).has_command("następne")


def test_full_disk_loses_nothing_in_the_buffered_journal(ledger: Ledger) -> None:
    journal = BufferedBotLedger(ledger, "bot-1", FixedClock(f.NOW))
    crowd(ledger)
    before = len(list(ledger.events()))

    for name in ("pierwszy", "drugi"):
        journal.record_alert(name, Severity.WARN, "x" * 5_000)
    journal.record_command("polecenie", f.NOW, {"pełne": "x" * 5_000})
    journal.save_baseline(f.NOW, Decimal(100), Decimal(120))

    assert journal.problem is not None
    assert "full" in journal.problem
    assert len(list(ledger.events())) == before
    assert journal.has_command("polecenie")
    known = journal.baseline()
    assert known is not None
    assert known.peak == Decimal(120)

    fill_disk(ledger, full=False)
    assert journal.flush() is None
    saved = [e for e in ledger.events() if e.seq > before]
    assert [e.body.get("name", e.kind.value) for e in saved][:3] == [
        "pierwszy",
        "drugi",
        "command",
    ]
    assert BotLedger(ledger, "bot-1", FixedClock(f.NOW)).baseline() == known
    ledger.verify()
