from __future__ import annotations

import io
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr

from aurex_bots.cli.context import Context
from aurex_bots.cli.main import main
from aurex_bots.core import FixedClock, KillSwitchLevel
from aurex_bots.integration.alpaca import AlpacaKeys, AlpacaTradingClient, read_keys, save_keys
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
    # Katalog bez kluczy, żeby test nie czytał prawdziwych z tego komputera.
    return main(["stocks", *argv, "--secrets", "brak-kluczy"], ctx), out.getvalue()


@pytest.mark.parametrize(
    ("saved", "status", "hint"),
    [
        (False, 401, "nie są zapisane"),
        (True, 401, "nie przyjmuje zapisanych kluczy"),
        (True, 403, None),
    ],
)
def test_refused_access_says_what_to_do_about_the_keys(
    tmp_path: Path, saved: bool, status: int, hint: str | None
) -> None:
    alpaca, out = FakeAlpaca(), io.StringIO()
    if saved:
        save_keys(tmp_path, AlpacaKeys(SecretStr("PKEXAMPLE"), SecretStr("example-secret")))
    alpaca.fail_next("GET", "/account", lambda: httpx.Response(status, json={}))
    ctx = Context(trading_factory=lambda _keys: alpaca.trading(), out=out)
    assert main(["stocks", "status", "--secrets", str(tmp_path)], ctx) == 1
    text = out.getvalue()
    assert "PKEXAMPLE" not in text
    if hint is None:
        assert "stocks keys" not in text
    else:
        assert hint in text
        assert "aurex-bots stocks keys" in text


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
    assert "Po otwarciu uruchom wyłącznik jeszcze raz" in text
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


class TestKeys:
    @staticmethod
    def save(
        directory: Path, key_id: str, secret: str, *, refused: bool = False
    ) -> tuple[int, str, list[AlpacaKeys | None]]:
        alpaca, time, out = FakeAlpaca(), FakeTime(), io.StringIO()
        if refused:
            alpaca.fail_next("GET", "/account", lambda: httpx.Response(401, json={}))
        used: list[AlpacaKeys | None] = []

        def connect(keys: AlpacaKeys | None) -> AlpacaTradingClient:
            used.append(keys)
            return alpaca.trading(time)

        answers = iter([key_id, secret])
        ctx = Context(
            clock=FixedClock(alpaca.now),
            trading_factory=connect,
            out=out,
            ask_secret=lambda _prompt: next(answers),
        )
        code = main(["stocks", "keys", "--secrets", str(directory)], ctx)
        return code, out.getvalue(), used

    def test_checked_keys_are_saved_for_the_owner_only(self, tmp_path: Path) -> None:
        directory = tmp_path / "keys"
        code, text, used = self.save(directory, " PKEXAMPLE ", "example-secret")

        assert code == 0
        assert "Połączono z kontem paper" in text
        assert "PKEXAMPLE" not in text
        assert "example-secret" not in text
        saved = read_keys(directory)
        assert saved == used[0]
        assert saved is not None
        assert saved.key_id.get_secret_value() == "PKEXAMPLE"
        assert directory.stat().st_mode & 0o077 == 0
        assert all(f.stat().st_mode & 0o077 == 0 for f in directory.iterdir())

    def test_new_keys_replace_the_old_and_narrow_the_rights(self, tmp_path: Path) -> None:
        old = tmp_path / "alpaca_secret_key"
        old.write_text("a much longer old value")
        old.chmod(0o644)

        assert self.save(tmp_path, "PKNEW", "new")[0] == 0

        assert old.read_text() == "new"
        assert old.stat().st_mode & 0o077 == 0

    def test_refused_keys_are_not_saved(self, tmp_path: Path) -> None:
        code, text, _ = self.save(tmp_path, "PKBAD", "bad", refused=True)

        assert code == 1
        assert "nie przyjęła" in text
        assert list(tmp_path.iterdir()) == []

    def test_live_or_swapped_key_never_leaves_the_computer(self, tmp_path: Path) -> None:
        code, text, used = self.save(tmp_path, "AKLIVE", "secret")

        assert code == 1
        assert "nie zaczyna się od PK" in text
        assert used == []
        assert self.save(tmp_path, "PKONLY", " ")[0] == 1
        assert list(tmp_path.iterdir()) == []
