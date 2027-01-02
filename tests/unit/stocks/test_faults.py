"""Awarie, po których bot albo wyłącznik mógłby zrobić coś, czego właściciel nie chce."""

from __future__ import annotations

import io
import shutil
import sqlite3
from collections.abc import Callable, Collection, Iterator
from datetime import date
from pathlib import Path

import pytest
import yaml

from aurex_bots.cli.context import Context
from aurex_bots.cli.main import main
from aurex_bots.core import KillSwitchLevel
from aurex_bots.ledger import EventKind
from aurex_bots.stocks import CHANNEL_FILE, StockData
from aurex_bots.stocks.bot import FIRST_START
from aurex_bots.watchdog import UNREADABLE, SqliteChannel
from tests.unit.stocks.fake_alpaca import FakeTime
from tests.unit.stocks.rig import MONDAY, TUESDAY, Rig, order_flatten

ROOT = Path(__file__).resolve().parents[3]
BUY_TWO = {MONDAY: ["+AAA 0.1", "+BBB 0.1"], TUESDAY: ["+AAA 0.1", "+BBB 0.1"]}


@pytest.fixture
def make(tmp_path: Path) -> Iterator[Callable[..., Rig]]:
    rigs: list[Rig] = []

    def build(*, waiting: bool = False) -> Rig:
        rigs.append(Rig(tmp_path / "stocks-test", BUY_TWO, waiting=waiting))
        return rigs[-1]

    yield build
    for rig in rigs:
        rig.bot.close()


def write_garbage(directory: Path) -> None:
    with sqlite3.connect(directory / CHANNEL_FILE) as db:
        db.execute(
            "INSERT INTO commands (command_id, bot_id, body) VALUES ('x', 'stocks-test', '{')"
        )
    db.close()


# --- wyłącznik z terminala ------------------------------------------------------------------


@pytest.mark.parametrize("damage", ["corrupted", "locked"])
def test_kill_closes_positions_when_the_channel_does_not_work(make, damage: str) -> None:
    rig = make()
    rig.at(MONDAY, "09:35", "09:36")
    assert rig.alpaca.positions
    rig.bot.close()
    path = rig.directory / CHANNEL_FILE
    holder = None
    if damage == "corrupted":
        path.write_bytes(b"to nie jest baza" * 100)
    else:
        holder = sqlite3.connect(path, isolation_level=None)
        holder.execute("BEGIN EXCLUSIVE")
    example = ROOT / "config/bots/stocks-paper-01.example.yaml"
    data = yaml.safe_load(example.read_text(encoding="utf-8")) | {"bot_id": "stocks-test"}
    config = rig.directory.parent / "bot.yaml"
    config.write_text(yaml.safe_dump(data), encoding="utf-8")
    time, out = FakeTime(on_sleep=rig.alpaca.match), io.StringIO()
    ctx = Context(
        clock=rig.clock,
        trading_factory=lambda _keys: rig.alpaca.trading(time),
        out=out,
        sleep=time.sleep,
        monotonic=time.monotonic,
    )

    argv = ["stocks", "kill", "--bot", str(config), "--dir", str(rig.directory.parent)]
    code = main([*argv, "--secrets", "brak-kluczy"], ctx)

    if holder is not None:
        holder.close()
    assert code == 0, out.getvalue()
    assert "Nie udało się powiadomić bota" in out.getvalue()
    assert rig.alpaca.positions == {}


# --- pierwszy start i utrata dziennika --------------------------------------------------------


def test_first_start_waits_for_the_owner_also_after_a_restart(make) -> None:
    rig = make(waiting=True)
    rig.at(MONDAY, "09:35", "09:36")
    rig.restart()
    rig.at(TUESDAY, "09:35", "09:36")

    assert rig.sent("buy") == []
    [pause] = [e.body for e in rig.bot.ledger.events(EventKind.KILL_SWITCH)]
    assert (pause["trigger"], pause["expires_at"]) == (FIRST_START, None)


def test_bot_that_lost_its_data_does_not_buy(make) -> None:
    rig = make()
    rig.at(MONDAY, "09:00")
    rig.bot.close()
    shutil.rmtree(rig.directory)

    rig.bot = rig.start()
    rig.at(MONDAY, "09:35", "09:36")

    assert rig.sent("buy") == []


# --- blokada, która przychodzi w trakcie kroku ------------------------------------------------


def test_block_sent_while_the_data_load_stops_the_purchase(
    make, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = make()
    load = rig._load

    def slow(day: date, held: Collection[str]) -> StockData:
        order_flatten(rig)
        return load(day, held)

    monkeypatch.setattr(rig.bot, "_load", slow)
    rig.at(MONDAY, "09:35")

    assert rig.loads
    assert rig.sent("buy") == []
    assert rig.bot.host.kill_switch.account_level is KillSwitchLevel.FLATTEN


def test_block_sent_after_the_first_order_stops_the_second(
    make, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = make()
    submit = rig.bot.account.submit

    def then_block(order: object) -> None:
        submit(order)
        order_flatten(rig)

    monkeypatch.setattr(rig.bot.account, "submit", then_block)
    rig.at(MONDAY, "09:35")

    assert rig.sent("buy") == ["AAA"]


# --- nieczytelny wpis w kanale ------------------------------------------------------------------


def test_unreadable_command_pauses_the_bot_once(make) -> None:
    rig = make()
    write_garbage(rig.directory)
    rig.at(MONDAY, "09:35", "09:36")
    rig.restart()
    rig.at(TUESDAY, "09:35", "09:36")

    assert rig.sent("buy") == []
    assert rig.bot.host.kill_switch.is_bot_paused("stocks-test")
    assert rig.alerts() == [f"{UNREADABLE}, wpis 1"]


def test_later_command_still_works_after_an_unreadable_one(make) -> None:
    rig = make()
    write_garbage(rig.directory)
    order_flatten(rig)
    rig.at(MONDAY, "09:35")

    assert rig.bot.host.kill_switch.account_level is KillSwitchLevel.FLATTEN


def test_unreadable_pulse_counts_as_silence(tmp_path: Path) -> None:
    path = tmp_path / CHANNEL_FILE
    with SqliteChannel(path) as channel:
        with sqlite3.connect(path) as db:
            db.execute("INSERT INTO pulses VALUES ('stocks-test', '{}')")
        db.close()
        assert channel.last_pulse("stocks-test") is None
