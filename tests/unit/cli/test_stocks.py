from __future__ import annotations

import io
from pathlib import Path

import httpx

from aurex_bots.cli.context import Context
from aurex_bots.cli.main import main
from aurex_bots.core import FixedClock, KillSwitchLevel
from aurex_bots.risk import load_bot_config
from aurex_bots.watchdog import SqliteChannel
from tests.unit.stocks.fake_alpaca import FakeAlpaca, FakeTime

BOT = Path(__file__).resolve().parents[3] / "config" / "bots" / "trend-btc-01.example.yaml"


def run(alpaca: FakeAlpaca, *argv: str, answer: str = "") -> tuple[int, str]:
    time, out = FakeTime(), io.StringIO()
    ctx = Context(
        clock=FixedClock(alpaca.now),
        trading_factory=lambda _keys: alpaca.trading(time),
        out=out,
        ask=lambda _prompt: answer,
        sleep=time.sleep,
        monotonic=time.monotonic,
    )
    return main(["stocks", *argv], ctx), out.getvalue()


def test_status_lists_positions_and_their_stops() -> None:
    alpaca = FakeAlpaca()
    alpaca.hold("AAPL", "10", "200")
    alpaca.add_order("AAPL", "sell", "10", type="stop", stop_price="180")
    code, text = run(alpaca, "status")
    assert code == 0
    assert "AAPL: 10 szt., wartość 2000.00" in text
    assert "AAPL: sell stop 10 szt. po 180" in text


def test_kill_closes_everything_and_blocks_new_orders() -> None:
    alpaca = FakeAlpaca()
    alpaca.hold("AAPL", "10")
    alpaca.hold("MSFT", "3")
    code, text = run(alpaca, "kill")
    assert code == 0
    assert alpaca.positions == {}
    assert alpaca.suspended
    assert "Zamknięte pozycje: AAPL, MSFT" in text


def test_kill_with_closed_market_says_that_positions_are_still_open() -> None:
    alpaca = FakeAlpaca(is_open=False)
    alpaca.hold("AAPL", "10")
    code, text = run(alpaca, "kill")
    assert code == 3
    assert "zamkną się po otwarciu" in text
    # Blokada zatrzymałaby także czekające zamknięcia, więc zapada dopiero na pustym koncie.
    assert not alpaca.suspended


def test_failed_kill_points_to_the_broker_panel() -> None:
    alpaca = FakeAlpaca(fills=False)
    alpaca.hold("AAPL", "10")
    code, text = run(alpaca, "kill")
    assert code == 1
    assert "nie ma pewności" in text
    assert "AAPL, 10 szt." in text
    assert "https://app.alpaca.markets" in text


def test_kill_reports_when_only_the_block_failed() -> None:
    alpaca = FakeAlpaca()
    alpaca.fail_next("PATCH", "/account/configurations", lambda: httpx.Response(403, json={}))
    code, text = run(alpaca, "kill")
    assert code == 1
    assert "nie przyjęła blokady" in text


def test_kill_stops_a_running_bot(tmp_path: Path) -> None:
    bot_id = load_bot_config(BOT).bot_id
    (tmp_path / bot_id).mkdir()
    arguments = ("kill", "--bot", str(BOT), "--dir", str(tmp_path), "--reason", "test")
    assert run(FakeAlpaca(), *arguments)[0] == 0
    with SqliteChannel(tmp_path / bot_id / "channel.sqlite") as channel:
        (command,) = channel.commands(bot_id)
    assert (command.level, command.trigger) == (KillSwitchLevel.FLATTEN, "test")


def test_kill_works_without_a_readable_bot_configuration(tmp_path: Path) -> None:
    alpaca = FakeAlpaca()
    alpaca.hold("AAPL", "10")
    code, text = run(alpaca, "kill", "--bot", str(tmp_path / "brak.yaml"))
    assert code == 0
    assert alpaca.positions == {}
    assert "Zamykam pozycje mimo to" in text


def test_unlock_needs_the_exact_word() -> None:
    alpaca = FakeAlpaca(suspended=True)
    assert run(alpaca, "unlock", answer="tak")[0] == 1
    assert alpaca.suspended
    assert run(alpaca, "unlock", answer="ODBLOKUJ")[0] == 0
    assert not alpaca.suspended
    assert "nie jest zablokowany" in run(alpaca, "unlock")[1]
