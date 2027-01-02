"""Zdjęcie blokady komendą ``stocks resume``: co wolno, czego nie i co zostaje w dzienniku."""

from __future__ import annotations

import io
from collections.abc import Mapping, Sequence
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
import yaml

from aurex_bots.cli.context import Context
from aurex_bots.cli.main import main
from aurex_bots.core import KillSwitchLevel
from aurex_bots.core.enums import Initiator
from aurex_bots.ledger import BotLedger, EventKind, Ledger
from aurex_bots.risk import KillSwitch
from aurex_bots.stocks import CHANNEL_FILE
from aurex_bots.watchdog import WATCHDOG_DRAWDOWN, SqliteChannel, send_blocks
from tests.unit.stocks.rig import MONDAY, TUESDAY, WEDNESDAY, Rig, order_flatten

ROOT = Path(__file__).resolve().parents[3]
BUY_EACH_DAY = {MONDAY: ["+AAA 0.1"], TUESDAY: ["+BBB 0.1"], WEDNESDAY: ["+BBB 0.1"]}


@pytest.fixture
def make(tmp_path: Path):
    rigs: list[Rig] = []

    def build(steps: Mapping[date, Sequence[str]] = BUY_EACH_DAY) -> Rig:
        rigs.append(Rig(tmp_path / "stocks-test", steps))
        return rigs[-1]

    yield build
    for rig in rigs:
        rig.bot.close()


def resume(rig: Rig, *answers: str, interactive: bool = True) -> tuple[int, str, list[str]]:
    """Uruchamia komendę; ostatni element to pytania, które zadała."""
    example = ROOT / "config/bots/stocks-paper-01.example.yaml"
    data = yaml.safe_load(example.read_text(encoding="utf-8")) | {"bot_id": "stocks-test"}
    config = rig.directory.parent / "bot.yaml"
    config.write_text(yaml.safe_dump(data), encoding="utf-8")
    out, asked, left = io.StringIO(), [], list(answers)

    def ask(prompt: str) -> str:
        asked.append(prompt)
        return left.pop(0)

    ctx = Context(
        clock=rig.clock,
        trading_factory=lambda _keys: rig.alpaca.trading(),
        out=out,
        ask=ask,
        interactive=lambda: interactive,
    )
    argv = ["stocks", "resume", "--bot", str(config), "--dir", str(rig.directory.parent)]
    argv += ["--policy", str(ROOT / "config/risk-policy-stocks.yaml"), "--secrets", "brak-kluczy"]
    return main(argv, ctx), out.getvalue(), asked


def stopped_by_owner(rig: Rig) -> None:
    rig.at(MONDAY, "09:35", "09:36", "09:37")
    order_flatten(rig)
    rig.at(MONDAY, "11:00", "11:01")
    assert rig.alpaca.positions == {}
    rig.bot.close()


def lose(rig: Rig, equity: int) -> None:
    rig.at(MONDAY, "09:00")
    rig.alpaca.cash = Decimal(equity)
    rig.at(MONDAY, "12:00")
    rig.bot.close()


def test_bot_buys_again_after_a_confirmed_release(make) -> None:
    rig = make()
    stopped_by_owner(rig)

    code, text, _ = resume(rig, "URUCHOM")

    assert code == 0, text
    rig.bot = rig.start()
    rig.at(TUESDAY, "09:35", "09:36")
    assert list(rig.alpaca.positions) == ["BBB"]
    release = [e.body for e in rig.bot.ledger.events(EventKind.KILL_SWITCH)][-1]
    assert release["level"] == KillSwitchLevel.NONE
    assert release["initiator"] == Initiator.USER_CONSOLE.value
    assert release["trigger"] == "potwierdzenie w terminalu, decyzja właściciela"
    assert rig.bot.ledger.verify() > 0


@pytest.mark.parametrize("answer", ["", "tak", "uruchom"])
def test_any_other_word_keeps_the_block(make, answer: str) -> None:
    rig = make()
    stopped_by_owner(rig)

    code, text, _ = resume(rig, answer)

    assert code == 1
    assert "Blokada zostaje" in text
    rig.bot = rig.start()
    rig.at(TUESDAY, "09:35", "09:36")
    assert rig.alpaca.positions == {}


def test_script_cannot_answer_for_a_human(make) -> None:
    rig = make()
    stopped_by_owner(rig)
    code, _, asked = resume(rig, "URUCHOM", interactive=False)
    assert (code, asked) == (1, [])


def test_running_bot_has_to_be_stopped_first(make) -> None:
    rig = make()
    code, text, asked = resume(rig, "URUCHOM")
    assert (code, asked) == (1, [])
    assert "Najpierw zatrzymaj bota" in text


def test_old_kill_command_does_not_come_back_after_the_release(make) -> None:
    rig = make()
    rig.at(MONDAY, "08:00")
    rig.bot.close()
    order_flatten(rig)  # bot nie działał, więc polecenie czeka w kanale

    code, text, _ = resume(rig, "URUCHOM")

    assert code == 0, text
    rig.bot = rig.start()
    rig.at(TUESDAY, "09:35", "09:36")
    assert list(rig.alpaca.positions) == ["BBB"]


def test_account_block_and_leftover_positions_come_first(make) -> None:
    rig = make()
    stopped_by_owner(rig)
    rig.alpaca.suspended = True
    code, text, asked = resume(rig, "URUCHOM")
    assert (code, asked) == (1, [])
    assert "stocks unlock" in text
    rig.alpaca.suspended = False
    rig.alpaca.hold("AAA", "3")
    code, text, asked = resume(rig, "URUCHOM")
    assert (code, asked) == (1, [])
    assert "stocks kill" in text


# --- spadek od szczytu -------------------------------------------------------------------------


@pytest.mark.parametrize("second", ["", "URUCHOM", "ZGODA NA SPADEK", "ZGODA NA SPADEK 20.0%"])
def test_drawdown_needs_its_own_confirmation(make, second: str) -> None:
    rig = make()
    lose(rig, 78_000)

    code, text, asked = resume(rig, "URUCHOM", second)

    assert code == 1
    assert len(asked) == 2
    assert "kapitał 78000.00 jest o 22.0% niższy niż szczyt 100000.00" in text
    rig.bot = rig.start()
    rig.at(TUESDAY, "09:35", "09:36")
    assert rig.alpaca.positions == {}


def test_accepted_drawdown_sets_a_new_peak_and_leaves_a_trace(make) -> None:
    rig = make()
    lose(rig, 78_000)

    code, text, _ = resume(rig, "URUCHOM", "ZGODA NA SPADEK 22.0%")

    assert code == 0, text
    rig.bot = rig.start()
    rig.at(TUESDAY, "09:35", "09:36")
    assert list(rig.alpaca.positions) == ["BBB"]
    trigger = [e.body for e in rig.bot.ledger.events(EventKind.KILL_SWITCH)]
    released = [b["trigger"] for b in trigger if b["reauthenticated"]]
    assert released == [
        "zgoda na pierwszy start",
        "potwierdzenie w terminalu, decyzja właściciela, zgoda na spadek 22.0%, "
        "szczyt 100000.00 zmieniony na 78000.00",
    ]
    # Limit liczy się od nowego szczytu, a nie znika.
    rig.alpaca.cash -= Decimal(16_000)
    rig.at(TUESDAY, "12:00")
    assert rig.bot.host.kill_switch.is_bot_paused("stocks-test")


def test_kill_after_a_drawdown_does_not_hide_it(make) -> None:
    rig = make()
    lose(rig, 78_000)
    order_flatten(rig)

    code, _, asked = resume(rig, "URUCHOM", "")

    assert code == 1
    assert len(asked) == 2


def test_drawdown_the_bot_never_saw_needs_consent_too(make) -> None:
    rig = make()
    stopped_by_owner(rig)
    rig.alpaca.cash = Decimal(70_000)

    code, _, asked = resume(rig, "URUCHOM", "")

    assert code == 1
    assert len(asked) == 2


def test_drawdown_that_partly_recovered_still_needs_consent(make) -> None:
    rig = make()
    lose(rig, 78_000)
    rig.alpaca.cash = Decimal(90_000)

    code, text, asked = resume(rig, "URUCHOM", "ZGODA NA SPADEK 10.0%")

    assert code == 0, text
    assert len(asked) == 2
    assert "nowy szczyt" not in text
    rig.bot = rig.start()
    baseline = rig.bot.journal.baseline()
    assert baseline is not None
    assert baseline.peak == Decimal(100_000)


def test_daily_pause_is_left_to_expire(make) -> None:
    rig = make()
    lose(rig, 94_000)
    code, text, asked = resume(rig)
    assert (code, asked) == (0, [])
    assert "mija sama" in text
    rig.bot = rig.start()
    assert rig.bot.host.kill_switch.is_bot_paused("stocks-test")


# --- strażnik ------------------------------------------------------------------------------------


def test_owner_command_seen_late_by_the_watchdog_does_not_return(make) -> None:
    rig = make()
    rig.at(MONDAY, "08:00")
    rig.bot.close()
    path = rig.directory / "watchdog.sqlite"
    Ledger(path, rig.clock).close()
    order_flatten(rig)

    assert resume(rig, "URUCHOM")[0] == 0

    with Ledger(path, rig.clock) as ledger, SqliteChannel(rig.directory / CHANNEL_FILE) as channel:
        events = BotLedger(ledger, "stocks-test", rig.clock).kill_switch_events()
        # To robi strażnik w każdym kroku, także pierwszym po starcie.
        send_blocks(channel, "stocks-test", KillSwitch.restore(events, rig.clock))
    rig.bot = rig.start()
    rig.at(TUESDAY, "09:35", "09:36")
    assert list(rig.alpaca.positions) == ["BBB"]


def test_block_raised_by_the_watchdog_is_released_in_both_ledgers(make) -> None:
    rig = make()
    rig.at(MONDAY, "08:00")
    rig.bot.close()
    path = rig.directory / "watchdog.sqlite"
    with Ledger(path, rig.clock) as ledger:
        journal = BotLedger(ledger, "stocks-test", rig.clock)
        switch = KillSwitch(rig.clock, on_event=journal.record_kill_switch)
        switch.engage_account(
            KillSwitchLevel.FLATTEN, initiator=Initiator.WATCHDOG, trigger=WATCHDOG_DRAWDOWN
        )

    code, text, asked = resume(rig, "URUCHOM", "ZGODA NA SPADEK 0.0%")

    assert code == 0, text
    assert len(asked) == 2
    with Ledger(path, rig.clock) as ledger:
        events = BotLedger(ledger, "stocks-test", rig.clock).kill_switch_events()
        assert KillSwitch.restore(events, rig.clock).account_level is KillSwitchLevel.NONE
    rig.bot = rig.start()
    rig.at(TUESDAY, "09:35", "09:36")
    assert list(rig.alpaca.positions) == ["BBB"]
