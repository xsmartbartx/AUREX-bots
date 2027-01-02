"""Skrzynka próśb, podpis z hasła i strona wykonująca: co przechodzi, a co nie."""

from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from aurex_bots.control import (
    ControlAction,
    ControlRequest,
    Desk,
    PasswordFile,
    RequestBox,
    ResultBox,
    ResultStatus,
    Verifier,
    read_password_file,
    set_password,
    sign,
)
from aurex_bots.control.password import KEY_FILE, LOGIN_FILE
from aurex_bots.core import ConfigurationError, FixedClock
from aurex_bots.ledger import BotLedger, Ledger
from tests import factories as f

PHRASE = "przykładowe hasło testowe"
BOT = "stocks-test"
DAY = timedelta(hours=24)


def request(action: ControlAction, name: str = "req-1", **extra: object) -> ControlRequest:
    fields = {
        "request_id": name,
        "target": BOT,
        "action": action,
        "actor": "właściciel",
        "issued_at": f.NOW,
        "expires_at": f.NOW + timedelta(minutes=2),
    }
    return ControlRequest.model_validate(fields | extra)


class Office:
    """Konsola po jednej stronie, program wykonujący po drugiej."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.clock = FixedClock(f.NOW)
        self.console, self.control = path / "console", path / "control"
        set_password(self.console, self.control, PHRASE, actor="właściciel")
        self.requests, self.results = RequestBox(path / "in"), ResultBox(path / "out")
        self.ledger = Ledger(path / "service.sqlite", self.clock)
        self.released_at: datetime | None = None
        self.desk = self.open_desk()

    def open_desk(self) -> Desk:
        return Desk(
            source="bot",
            target=BOT,
            actions=frozenset(ControlAction) - {ControlAction.BACKTEST},
            requests=self.requests,
            results=self.results,
            journal=BotLedger(self.ledger, BOT, self.clock),
            verifier=Verifier(self.control),
            clock=self.clock,
            released_at=lambda: self.released_at,
        )

    def signed(self, item: ControlRequest, password: str = PHRASE) -> ControlRequest:
        saved = read_password_file(self.console)
        assert saved is not None
        key = saved.unlock(password)
        assert key is not None
        return sign(item, key)

    def taken(self) -> list[str]:
        return [r.action.value for r in self.desk.take()]


@pytest.fixture
def office(tmp_path: Path):
    opened = Office(tmp_path)
    yield opened
    opened.ledger.close()


# --- hasło --------------------------------------------------------------------------------------


def test_files_hold_neither_the_password_nor_the_private_key(office: Office) -> None:
    saved = read_password_file(office.console)
    assert saved is not None
    assert saved.unlock("inne hasło, też długie") is None
    key = saved.unlock(PHRASE)
    assert key is not None
    login = (office.console / LOGIN_FILE).read_text(encoding="utf-8")
    public = (office.control / KEY_FILE).read_text(encoding="utf-8")
    assert key.public_key().public_bytes_raw().hex() == public
    for secret in (PHRASE, key.private_bytes_raw().hex()):
        assert secret not in login + public
    assert public not in login
    for path in (office.console / LOGIN_FILE, office.control / KEY_FILE):
        assert path.stat().st_mode & 0o077 == 0


@pytest.mark.parametrize("password", ["krótkie hasło", "x" * 257])
def test_password_has_length_limits(tmp_path: Path, password: str) -> None:
    with pytest.raises(ConfigurationError, match="od 14 do 256"):
        set_password(tmp_path, tmp_path, password, actor="właściciel")
    assert list(tmp_path.iterdir()) == []


def test_damaged_login_file_is_explained(tmp_path: Path) -> None:
    assert read_password_file(tmp_path) is None
    (tmp_path / LOGIN_FILE).write_text("{}", encoding="utf-8")
    (tmp_path / LOGIN_FILE).chmod(0o600)
    with pytest.raises(ConfigurationError, match="Ustaw hasło jeszcze raz"):
        read_password_file(tmp_path)


def test_new_password_invalidates_old_signatures_and_sessions(office: Office) -> None:
    before = read_password_file(office.console)
    old = office.signed(request(ControlAction.START))
    set_password(office.console, office.control, "zupełnie nowe hasło", actor="właściciel")
    after = read_password_file(office.console)
    assert isinstance(before, PasswordFile)
    assert isinstance(after, PasswordFile)
    assert before.fingerprint != after.fingerprint
    assert not Verifier(office.control).accepts(old)


# --- podpis -------------------------------------------------------------------------------------


@pytest.mark.parametrize("action", [ControlAction.START, ControlAction.RELEASE])
def test_riskier_request_needs_a_signature(office: Office, action: ControlAction) -> None:
    office.requests.send(request(action))
    assert office.taken() == []
    [answer] = office.results.results()
    assert answer.status is ResultStatus.REFUSED

    office.requests.send(office.signed(request(action, "req-2")))
    assert office.taken() == [action.value]


@pytest.mark.parametrize(
    "change",
    [
        {"action": ControlAction.RELEASE},
        {"target": "inny-bot"},
        {"request_id": "req-9"},
        {"expires_at": f.NOW + timedelta(seconds=90)},
        {"actor": "ktoś inny"},
        {"drawdown_consent": Decimal("22.0"), "action": ControlAction.RELEASE},
        {"signature": ""},
        {"signature": "00" * 64},
    ],
)
def test_signature_covers_every_field(office: Office, change: dict[str, object]) -> None:
    signed = office.signed(request(ControlAction.START))
    assert Verifier(office.control).accepts(signed)
    assert not Verifier(office.control).accepts(signed.model_copy(update=change))


def test_missing_key_file_refuses_only_riskier_requests(office: Office) -> None:
    signed = office.signed(request(ControlAction.START))
    (office.control / KEY_FILE).unlink()
    office.requests.send(signed)
    office.requests.send(request(ControlAction.KILL, "req-2"))
    assert office.taken() == ["kill"]


# --- kolejność i powtórki -------------------------------------------------------------------------


def test_request_works_once_also_after_a_restart(office: Office) -> None:
    office.requests.send(office.signed(request(ControlAction.START)))
    assert office.taken() == ["start"]
    assert office.taken() == []
    office.desk = office.open_desk()
    assert office.taken() == []


def test_late_start_is_refused_once_and_a_late_kill_still_works(office: Office) -> None:
    office.requests.send(office.signed(request(ControlAction.START)))
    kill = request(ControlAction.KILL, "req-2", expires_at=f.NOW + DAY)
    office.requests.send(kill)
    office.clock.set(f.NOW + timedelta(minutes=10))

    assert office.taken() == ["kill"]
    [answer] = office.results.results()
    assert (answer.request_id, answer.status) == ("req-1", ResultStatus.REFUSED)
    assert "po terminie" in answer.message

    office.desk.done(kill, "gotowe")
    office.desk = office.open_desk()
    assert office.taken() == []
    assert len(office.results.results()) == 2


def test_kill_older_than_a_day_is_refused(office: Office) -> None:
    office.requests.send(request(ControlAction.KILL, expires_at=f.NOW + DAY))
    office.clock.set(f.NOW + DAY)
    assert office.taken() == []
    assert office.results.results()[0].status is ResultStatus.REFUSED


@pytest.mark.parametrize("action", [ControlAction.KILL, ControlAction.PAUSE, ControlAction.STOP])
def test_block_older_than_the_release_does_not_come_back(
    office: Office, action: ControlAction
) -> None:
    office.released_at = f.NOW + timedelta(seconds=1)
    office.requests.send(request(action, expires_at=f.NOW + DAY))
    later = f.NOW + timedelta(seconds=2)
    fresh = {"issued_at": later, "expires_at": later + DAY}
    office.clock.set(later)
    office.requests.send(request(action, "req-2", **fresh))
    assert office.taken() == [action.value]
    [answer] = office.results.results()
    assert answer.request_id == "req-1"
    assert "blokadę zdjęto później" in answer.message


def test_start_from_the_future_is_refused_but_a_kill_is_not(office: Office) -> None:
    later = f.NOW + timedelta(minutes=3)
    times = {"issued_at": later, "expires_at": later + timedelta(minutes=2)}
    office.requests.send(office.signed(request(ControlAction.START, **times)))
    office.requests.send(request(ControlAction.KILL, "req-2", **times))
    assert office.taken() == ["kill"]


def test_program_can_take_only_the_urgent_requests(office: Office) -> None:
    office.requests.send(request(ControlAction.STOP))
    office.requests.send(request(ControlAction.KILL, "req-2"))
    assert [r.action for r in office.desk.take({ControlAction.KILL})] == [ControlAction.KILL]
    assert office.taken() == ["stop"]


def test_request_cannot_be_valid_for_long() -> None:
    with pytest.raises(ValidationError, match="najwyżej"):
        request(ControlAction.PAUSE, expires_at=f.NOW + DAY + timedelta(seconds=1))
    with pytest.raises(ValidationError, match="najwyżej"):
        request(ControlAction.START, expires_at=f.NOW + timedelta(minutes=3))


def test_study_belongs_only_to_a_backtest() -> None:
    with pytest.raises(ValidationError, match="Nazwę badania"):
        request(ControlAction.PAUSE, study="stocks-2026-12")
    with pytest.raises(ValidationError, match="Nazwę badania"):
        request(ControlAction.BACKTEST)


# --- zepsuta skrzynka i dziennik ----------------------------------------------------------------


def test_garbage_in_the_box_does_not_hide_a_kill(office: Office, tmp_path: Path) -> None:
    box = tmp_path / "in"
    office.requests.send(request(ControlAction.KILL))
    (box / "20260101000000000000-zly.json").write_text("{", encoding="utf-8")
    (box / "20260101000001000000-duzy.json").write_bytes(b"[" * 100_000)
    (box / "20260101000002000000-link.json").symlink_to("/etc/hosts")
    (box / "20260101000003000000-katalog.json").mkdir()
    os.mkfifo(box / "20260101000004000000-kolejka.json")
    (box / "obcy plik").write_text("x", encoding="utf-8")
    opened = len(os.listdir("/dev/fd"))
    assert office.taken() == ["kill"]
    assert len(os.listdir("/dev/fd")) == opened


def test_box_never_grows_without_limit(office: Office, tmp_path: Path) -> None:
    for i in range(230):
        office.requests.send(request(ControlAction.PAUSE, f"req-{i:03}"))
    assert len(list((tmp_path / "in").iterdir())) == 200
    office.requests.send(request(ControlAction.KILL, "req-zz"))
    assert office.taken()[-1] == "kill"


def test_missing_box_is_like_an_empty_one(tmp_path: Path) -> None:
    assert RequestBox(tmp_path / "brak").waiting(BOT) == []
    assert ResultBox(tmp_path / "brak").results() == []


def test_broken_journal_stops_a_start_but_not_a_kill(
    office: Office, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_args: object, **_kwargs: object) -> None:
        msg = "disk full"
        raise sqlite3.OperationalError(msg)

    monkeypatch.setattr(BotLedger, "record_command", broken)
    office.requests.send(office.signed(request(ControlAction.START)))
    office.requests.send(request(ControlAction.KILL, "req-2"))
    assert office.taken() == ["kill"]
    [answer] = office.results.results()
    assert "dzienniku" in answer.message


def test_block_waits_in_the_box_until_it_is_finished(office: Office) -> None:
    kill = request(ControlAction.KILL, expires_at=f.NOW + DAY)
    office.requests.send(kill)
    assert office.taken() == ["kill"]
    assert office.taken() == []
    office.desk = office.open_desk()  # awaria w trakcie
    assert office.taken() == ["kill"]

    office.desk.accept(kill, "zamykam")
    office.desk.retry(kill, "cisza", after_s=30)
    office.desk.retry(kill, "cisza", after_s=30)
    office.desk.accept(kill, "zamykam")
    assert [r.message for r in office.results.results()] == ["cisza"]  # ta sama chwila, jeden plik
    assert office.taken() == []
    office.clock.set(f.NOW + timedelta(seconds=30))
    assert office.taken() == ["kill"]

    office.desk.done(kill, "gotowe")
    office.desk = office.open_desk()
    assert office.taken() == []


def test_unwritable_answers_do_not_stop_the_program(office: Office, tmp_path: Path) -> None:
    (tmp_path / "out").write_text("to jest plik, a nie katalog", encoding="utf-8")
    office.requests.send(request(ControlAction.START))
    assert office.taken() == []
