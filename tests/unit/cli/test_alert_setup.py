"""Wpisywanie danych kanałów alarmów: nic na ekranie, a zapis dopiero po udanej próbie."""

from __future__ import annotations

import io
import re
import stat
from pathlib import Path

import httpx
import pytest
import yaml

from aurex_bots.cli.context import Context
from aurex_bots.cli.main import build_parser, main
from aurex_bots.monitoring import load_channels
from tests.unit.cli.alerts import AlertServer
from tests.unit.stocks.fake_alpaca import FakeTime

ROOT = Path(__file__).resolve().parents[3]
TOKEN = "123456789:" + "Aa0_-" * 7
USER, APP = "u" * 30, "a" * 30


class Owner:
    """Właściciel przy klawiaturze: odpowiada na pytania i przepisuje kod do Telegrama."""

    def __init__(self, directory: Path, *answers: str) -> None:
        self.directory = directory
        self.answers = list(answers)
        self.asked: list[str] = []
        self.server = AlertServer()
        self.out = io.StringIO()
        self.time = FakeTime()
        self.keyboard = True
        self.writes_code = True

    def ask(self, question: str) -> str:
        self.asked.append(question)
        return self.answers.pop(0)

    def sleep(self, seconds: float) -> None:
        self.time.sleep(seconds)
        code = re.search(r"kod: (\d{6})", self.text)
        if code and self.writes_code:
            self.server.updates.append(_said(42, "Ala", f" {code[1]}\n"))

    def run(self, *extra: str) -> int:
        ctx = Context(
            alert_transport=httpx.MockTransport(self.server),
            out=self.out,
            interactive=lambda: self.keyboard,
            ask_secret=self.ask,
            sleep=self.sleep,
            monotonic=self.time.monotonic,
        )
        return main(["alerts", "setup", "--secrets", str(self.directory), *extra], ctx)

    @property
    def text(self) -> str:
        return self.out.getvalue()

    @property
    def saved(self) -> dict[str, str]:
        if not self.directory.is_dir():
            return {}
        return {p.name: p.read_text(encoding="utf-8") for p in self.directory.iterdir()}


def _said(chat: int, name: str, text: str) -> dict[str, object]:
    return {"message": {"chat": {"id": chat, "first_name": name}, "text": text}}


@pytest.fixture
def directory(tmp_path: Path) -> Path:
    return tmp_path / "alerts"


def test_telegram_is_saved_after_the_owner_sends_the_code(directory: Path) -> None:
    owner = Owner(directory, f" {TOKEN} ")
    # Bota znalazł też ktoś obcy; jego rozmowa nie może dostać wiadomości.
    owner.server.updates.append(_said(7, "Obcy", "000"))

    assert owner.run() == 0, owner.text
    assert owner.saved == {"telegram-token": TOKEN, "telegram-chat-id": "42"}
    assert all(stat.S_IMODE(p.stat().st_mode) == 0o600 for p in directory.iterdir())
    assert len(owner.server.telegram) == 1
    assert "Kod przyszedł z rozmowy: Ala" in owner.text
    assert TOKEN not in owner.text + "".join(owner.asked)
    assert [c.name for c in load_channels(directory)] == ["telegram"]


def test_pushover_is_saved_next_to_telegram(directory: Path) -> None:
    assert Owner(directory, TOKEN).run() == 0
    owner = Owner(directory, USER, APP)

    assert owner.run("--channel", "pushover") == 0, owner.text
    assert owner.saved["pushover-user"] == USER
    assert owner.saved["pushover-token"] == APP
    assert len(owner.server.phone) == 1
    assert USER not in owner.text
    assert APP not in owner.text
    assert [c.name for c in load_channels(directory)] == ["telegram", "telefon"]


@pytest.mark.parametrize(
    ("extra", "answers"),
    [
        ((), ("hasło",)),
        ((), (f"{TOKEN}/../x",)),
        (("--channel", "pushover"), (USER, "za-krótki")),
    ],
)
def test_wrong_format_is_refused_without_repeating_it(
    directory: Path, extra: tuple[str, ...], answers: tuple[str, ...]
) -> None:
    owner = Owner(directory, *answers)

    assert owner.run(*extra) == 1
    assert "Niczego nie zapisałem" in owner.text
    assert owner.saved == {}
    assert owner.server.telegram == owner.server.phone == []
    assert not any(a in owner.text for a in answers)


def test_failed_setup_keeps_the_working_channel(directory: Path) -> None:
    assert Owner(directory, TOKEN).run() == 0
    owner = Owner(directory, "987654321:" + "b" * 35)
    owner.writes_code = False

    assert owner.run() == 1
    assert "Kod nie przyszedł w ciągu pięciu minut. Niczego nie zapisałem." in owner.text
    assert owner.saved["telegram-token"] == TOKEN


def test_refused_message_is_not_saved(directory: Path) -> None:
    owner = Owner(directory, TOKEN)
    owner.server.status = 403

    assert owner.run() == 1
    assert "Telegram odmówił: 403" in owner.text
    assert owner.saved == {}


@pytest.mark.parametrize("key", [KeyboardInterrupt, EOFError])
def test_interrupted_question_ends_quietly(directory: Path, key: type[BaseException]) -> None:
    owner = Owner(directory)

    def interrupted(_question: str) -> str:
        raise key

    owner.ask = interrupted  # type: ignore[method-assign]
    assert owner.run() == 130
    assert owner.text.endswith("Przerwane.\n")
    assert owner.saved == {}


def test_only_a_person_can_enter_the_channel(directory: Path) -> None:
    owner = Owner(directory, TOKEN)
    owner.keyboard = False

    assert owner.run() == 1
    assert "tylko człowiek przy klawiaturze" in owner.text
    assert owner.asked == []


def test_server_gives_each_program_its_own_channels() -> None:
    services = yaml.safe_load((ROOT / "ops/stocks/compose.yaml").read_text(encoding="utf-8"))
    for name in ("bot", "watchdog"):
        service = services["services"][name]
        args = build_parser().parse_args(service["command"])
        assert (args.alerts, args.alerts_optional) == (Path("/run/aurex/alerts"), True)
        mounts = [v for v in service["volumes"] if "alerts" in v]
        assert mounts == [f"./secrets/alerts-{name}:/run/aurex/alerts:ro"]
    for name in ("console", "lab", "backup"):
        assert not any("alerts" in v for v in services["services"][name]["volumes"])
