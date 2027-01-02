"""Konsola od strony przeglądarki: logowanie, sesje, potwierdzenia i to, czego nie wolno."""

from __future__ import annotations

import re
import sqlite3
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from aurex_bots.console.app import Console, ConsoleSettings
from aurex_bots.console.reading import EquityPoint
from aurex_bots.console.render import equity_chart, reason
from aurex_bots.control import (
    BOT_LEDGER,
    BOT_VIEW,
    LAB_VIEW,
    WATCHDOG_VIEW,
    AccountView,
    BenchmarkView,
    BlockView,
    BotView,
    ControlAction,
    ControlRequest,
    LabView,
    LimitView,
    MarketView,
    PositionView,
    RequestBox,
    RequestResult,
    ResultBox,
    ResultStatus,
    RunState,
    StudyOption,
    Verifier,
    WatchdogView,
    publish,
    set_password,
)
from aurex_bots.core import ConfigurationError, FixedClock
from aurex_bots.ledger import BotLedger, EntryReport, Ledger
from tests import factories as f

ROOT = Path(__file__).resolve().parents[3]
PHRASE = "przykładowe hasło testowe"
BOT = "stocks-paper-01"
URL = "http://127.0.0.1:8090"


class Browser:
    """Przeglądarka właściciela: trzyma ciasteczka i dopisuje Origin do formularzy."""

    def __init__(self, path: Path, *, url: str = URL) -> None:
        self.path = path
        self.url = url
        self.clock = FixedClock(f.NOW)
        self.box = RequestBox(path / "inbox")
        set_password(path / "login", path / "control", PHRASE, actor="właściciel")
        self.client = self.restart()

    def restart(self) -> TestClient:
        settings = ConsoleSettings(
            bot_id=BOT,
            public_url=self.url,
            login=self.path / "login",
            home=self.path / "home",
            requests=self.path / "inbox",
            view=self.path / "view",
            lab=self.path / "lab",
            catalog=ROOT / "config/console/strategies.yaml",
            kill_command="sudo /opt/aurex-bots/kill.sh",
            password_command="aurex-bots console password",
        )
        app = Console(settings, self.clock).app()
        self.client = TestClient(app, base_url=self.url, follow_redirects=False)
        return self.client

    def wait(self, **delta: float) -> None:
        self.clock.set(self.clock.now() + timedelta(**delta))

    def get(self, path: str, status: int = 200, **headers: str) -> str:
        answer = self.client.get(path, headers=headers)
        assert answer.status_code == status, answer.text
        return answer.text

    def post(self, path: str, status: int = 303, *, origin: str | None = "", **form: str) -> str:
        address = self.url if origin == "" else origin
        headers = {} if address is None else {"origin": address}
        answer = self.client.post(path, data=form, headers=headers)
        assert answer.status_code == status, answer.text
        return answer.text

    def login(self, password: str = PHRASE, status: int = 303) -> str:
        return self.post("/login", status, password=password)

    def submit(self, path: str, status: int = 303, **form: str) -> str:
        """Otwiera stronę z potwierdzeniem i wysyła jej formularz."""
        token = re.search(r'name="csrf" value="([^"]+)"', self.get(path))
        assert token is not None
        return self.post(path, status, csrf=token[1], **form)

    @property
    def sent(self) -> list[ControlRequest]:
        return [*self.box.waiting(BOT), *self.box.waiting("lab")]

    def publish_bot(self, **changes: object) -> None:
        now = self.clock.now()
        view = BotView(
            at=now,
            bot_id=BOT,
            strategy="stock_breakout",
            strategy_version="0.1.0",
            lifecycle="paper",
            state=RunState.RUNNING,
            message="pozycje: AAA",
            account=AccountView(
                equity=Decimal("100250.5"),
                cash=Decimal(90000),
                day_start=Decimal(100000),
                peak=Decimal(101000),
                suspended=False,
                read_at=now,
            ),
            market=MarketView(is_open=True, next_open=now, next_close=now),
            positions=(
                PositionView(
                    symbol="AAA", quantity=Decimal(45), entry=Decimal(103), stop=Decimal(95)
                ),
            ),
            limits=(
                LimitView(name="Strata dzienna bota", used=Decimal("4.6"), limit=Decimal(5)),
                LimitView(name="Największa spółka", used=Decimal(1), limit=Decimal(10)),
            ),
        )
        publish(self.path / "view", BOT_VIEW, view.model_copy(update=changes))

    def publish_session(self, day: date, report: EntryReport | None) -> None:
        with Ledger(self.path / "view" / BOT_LEDGER, self.clock) as ledger:
            BotLedger(ledger, BOT, self.clock).record_session(day, {}, entries=report)


@pytest.fixture
def browser(tmp_path: Path) -> Browser:
    return Browser(tmp_path)


@pytest.fixture
def owner(browser: Browser) -> Browser:
    browser.login()
    return browser


PAGES = ("/", "/history", "/strategies", "/studies", "/control", "/control/kill", "/audit")


# --- wejście ------------------------------------------------------------------------------------


@pytest.mark.parametrize("path", PAGES)
def test_nothing_is_shown_without_a_session(browser: Browser, path: str) -> None:
    answer = browser.client.get(path)
    assert (answer.status_code, answer.headers["location"]) == (303, "/login")
    assert browser.get(path, 401, **{"x-auto-refresh": "1"}) == "Sesja wygasła"


@pytest.mark.parametrize("path", PAGES)
def test_every_page_opens_before_any_program_reported(owner: Browser, path: str) -> None:
    assert "konto paper" in owner.get(path)


def test_login_cookie_is_closed_to_scripts_and_other_sites(browser: Browser) -> None:
    answer = browser.client.post("/login", data={"password": PHRASE}, headers={"origin": URL})
    cookie = answer.headers["set-cookie"].lower()
    assert "httponly" in cookie
    assert "samesite=strict" in cookie
    assert "secure" not in cookie
    assert "max-age" not in cookie


def test_https_address_makes_the_cookie_secure(tmp_path: Path) -> None:
    browser = Browser(tmp_path, url="https://bots.example.com")
    answer = browser.client.post(
        "/login", data={"password": PHRASE}, headers={"origin": browser.url}
    )
    cookie = answer.headers["set-cookie"]
    assert cookie.startswith("__Host-aurex=")
    assert "Secure" in cookie
    assert "strict-transport-security" in answer.headers
    assert "Panel" in browser.get("/")


@pytest.mark.parametrize("url", ["127.0.0.1:8090", "ftp://x", "http://x/panel", "http://a@b"])
def test_wrong_public_address_is_refused(tmp_path: Path, url: str) -> None:
    with pytest.raises(ConfigurationError, match="Adres konsoli"):
        Browser(tmp_path, url=url)


def test_session_ends_after_idling_and_after_half_a_day(owner: Browser) -> None:
    owner.wait(minutes=29)
    owner.get("/")
    owner.wait(minutes=29)
    owner.get("/", **{"x-auto-refresh": "1"})  # samo odświeżanie nie przedłuża sesji
    owner.wait(minutes=2)
    owner.get("/", 303)

    owner.login()
    for _ in range(36):
        owner.get("/")
        owner.wait(minutes=20)
    owner.get("/", 303)


def test_logout_and_a_new_password_end_the_session(owner: Browser) -> None:
    thief = TestClient(owner.client.app, URL, cookies=owner.client.cookies, follow_redirects=False)
    assert thief.get("/").status_code == 200
    token = re.search(r'name="csrf" value="([^"]+)"', owner.get("/"))
    assert token is not None
    owner.post("/logout", csrf=token[1])
    assert thief.get("/").status_code == 303

    owner.login()
    owner.get("/")
    set_password(owner.path / "login", owner.path / "control", "zupełnie nowe hasło", actor="x")
    owner.get("/", 303)


def test_login_locks_after_five_mistakes_also_after_a_restart(browser: Browser) -> None:
    for _ in range(5):
        assert "nie zgadza" in browser.login("złe hasło, ale długie", 401)
    assert "Za dużo błędnych haseł" in browser.login(status=401)
    browser.restart()
    page = browser.login(status=401)
    assert "sudo /opt/aurex-bots/kill.sh" in page  # wyłącznik zostaje pod ręką
    browser.wait(seconds=61)
    browser.login("złe hasło, ale długie", 401)
    browser.wait(seconds=61)
    browser.login(status=401)  # druga kara trwa dłużej
    browser.wait(seconds=60)
    browser.login()


def test_only_one_password_is_checked_at_a_time(browser: Browser) -> None:
    app = browser.client.app
    console = app._app.routes[1].endpoint.__self__  # type: ignore[attr-defined]
    with console._password_check:
        assert "Trwa sprawdzanie" in browser.login(status=401)
    browser.login()


def test_console_without_a_password_explains_what_to_do(browser: Browser) -> None:
    for file in (browser.path / "login").iterdir():
        file.unlink()
    assert "aurex-bots console password" in browser.get("/login")
    browser.login(status=401)


# --- nagłówki i obce strony ---------------------------------------------------------------------


@pytest.mark.parametrize("path", ["/login", "/static/style.css", "/nie-ma", "/health"])
def test_headers_are_on_every_answer(browser: Browser, path: str) -> None:
    headers = browser.client.get(path).headers
    assert headers["content-security-policy"].startswith("default-src 'none'")
    assert "unsafe" not in headers["content-security-policy"]
    assert headers["cache-control"] == "no-store"
    assert headers["x-frame-options"] == "DENY"


def test_pages_have_nothing_that_the_policy_would_block(owner: Browser) -> None:
    owner.publish_bot()
    for path in PAGES:
        page = owner.get(path)
        assert not re.search(r"\sstyle=|\son[a-z]+=|<style|https?://(?!www\.w3\.org)", page), path
        assert re.findall(r"<script[^>]*>", page) == ['<script src="/static/app.js" defer>']


@pytest.mark.parametrize("host", ["evil.example", "127.0.0.1:9999", "localhost:8090"])
def test_unknown_host_name_is_refused(owner: Browser, host: str) -> None:
    assert owner.client.get("/", headers={"host": host}).status_code == 421


@pytest.mark.parametrize("origin", [None, "null", "http://evil.example", "https://127.0.0.1:8090"])
def test_forms_from_other_sites_are_refused(owner: Browser, origin: str | None) -> None:
    token = re.search(r'name="csrf" value="([^"]+)"', owner.get("/control/kill"))
    assert token is not None
    owner.post("/control/kill", 403, origin=origin, csrf=token[1])
    owner.post("/login", 403, origin=origin, password=PHRASE)
    assert owner.sent == []


def test_form_needs_the_token_of_this_session(owner: Browser) -> None:
    for token in ("", "inny"):
        owner.post("/control/kill", 403, csrf=token)
    assert owner.sent == []


def test_oversized_and_strange_forms_are_refused(owner: Browser) -> None:
    owner.post("/login", 413, password="x" * 5000)
    many = {f"pole{i}": "1" for i in range(20)}
    owner.post("/login", 400, **many)
    answer = owner.client.post("/login", json={"password": PHRASE}, headers={"origin": URL})
    assert answer.status_code == 415


# --- prośby -------------------------------------------------------------------------------------


@pytest.mark.parametrize("action", ["pause", "kill", "stop"])
def test_safe_actions_need_one_confirmation_and_no_password(owner: Browser, action: str) -> None:
    page = owner.get(f"/control/{action}")
    assert 'type="password"' not in page
    assert owner.sent == []  # samo otwarcie strony niczego nie robi
    owner.submit(f"/control/{action}")
    [request] = owner.sent
    assert (request.action.value, request.signature) == (action, "")
    assert "czekam na odpowiedź" in owner.get("/control")


@pytest.mark.parametrize("action", ["start", "release"])
def test_riskier_actions_need_the_password_every_time(owner: Browser, action: str) -> None:
    assert "nie zgadza" in owner.submit(f"/control/{action}", 401, password="złe hasło, długie")
    owner.submit(f"/control/{action}", 401)
    assert owner.sent == []
    owner.submit(f"/control/{action}", password=PHRASE)
    [request] = owner.sent
    assert Verifier(owner.path / "control").accepts(request)


def test_locked_password_does_not_block_the_kill(owner: Browser) -> None:
    for _ in range(5):
        owner.submit("/control/start", 401, password="złe hasło, długie")
    assert "Pauza i wyłącznik działają bez hasła" in owner.get("/control/start")
    owner.submit("/control/pause")
    owner.submit("/control/kill")
    assert {r.action for r in owner.sent} == {ControlAction.PAUSE, ControlAction.KILL}


def test_release_after_a_drawdown_carries_the_shown_percent(owner: Browser) -> None:
    block = BlockView(level="FLATTEN", trigger="obsunięcie bota", since=f.NOW)
    owner.publish_bot(needs_consent=True, drawdown_pct=Decimal("21.04"), blocks=(block,))
    page = owner.get("/control/release")
    assert "21,0%" in page
    assert "obsunięcie bota" in page
    owner.submit("/control/release", 400, password=PHRASE, consent="21.0")
    owner.submit("/control/release", 400, password=PHRASE, consent="NaN", agreed="yes")
    owner.submit("/control/release", password=PHRASE, consent="21.0", agreed="yes")
    [request] = owner.sent
    assert request.drawdown_consent == Decimal("21.0")


def test_broken_audit_stops_a_start_but_not_a_kill(
    owner: Browser, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: object, **__: object) -> None:
        msg = "disk full"
        raise sqlite3.OperationalError(msg)

    monkeypatch.setattr("aurex_bots.ledger.Ledger.append", broken)
    assert "dzienniku audytu" in owner.submit("/control/start", 503, password=PHRASE)
    owner.submit("/control/kill")
    assert [r.action for r in owner.sent] == [ControlAction.KILL]
    page = owner.get("/control")
    assert "czekam na odpowiedź" in page  # wyłącznik jest na liście mimo braku wpisu
    assert "Dziennik audytu nie działa: disk full" in page


def test_damaged_audit_does_not_hide_the_requests(owner: Browser) -> None:
    owner.submit("/control/kill")
    (owner.path / "home" / "audit.sqlite").write_bytes(b"to nie jest baza" * 100)
    page = owner.get("/control")
    assert "czekam na odpowiedź" in page
    assert "Dziennik audytu nie działa" in page
    assert 'class="notice critical"' in owner.get("/audit")


def test_requests_from_before_a_restart_come_from_the_audit(owner: Browser) -> None:
    owner.submit("/control/pause")
    for file in (owner.path / "inbox").iterdir():
        file.unlink()
    assert owner.get("/control").count("czekam na odpowiedź") == 1


def test_failed_kill_points_to_the_terminal(browser: Browser) -> None:
    browser.login()
    (browser.path / "inbox").write_text("to jest plik", encoding="utf-8")
    browser.client = TestClient(
        browser.client.app, URL, raise_server_exceptions=False, cookies=browser.client.cookies
    )
    assert "sudo /opt/aurex-bots/kill.sh" in browser.submit("/control/kill", 500)


def test_answers_are_shown_next_to_the_request(owner: Browser) -> None:
    owner.submit("/control/kill")
    [request] = owner.sent
    answer = RequestResult(
        request_id=request.request_id,
        source="bot",
        status=ResultStatus.DONE,
        message="Konto jest puste <b>",
        at=f.NOW,
    )
    box = ResultBox(owner.path / "view" / "results")
    box.answer(answer.model_copy(update={"status": ResultStatus.ACCEPTED, "message": "w drodze"}))
    box.answer(answer)
    page = owner.get("/control")
    assert "w drodze" not in page  # zostaje tylko ostatnia odpowiedź programu
    assert "Konto jest puste &lt;b&gt;" in page
    owner.submit("/control/pause")
    owner.wait(minutes=3)
    assert "Żaden program nie odpowiedział" in owner.get("/control")


def test_audit_shows_who_did_what(owner: Browser) -> None:
    owner.submit("/control/kill")
    owner.submit("/control/start", 401, password="złe hasło, długie")
    page = owner.get("/audit")
    for text in ("logowanie", "Wyłącznik", "błędne hasło", "właściciel", "nieznany"):
        assert text in page
    assert "nikt nie zmienił wpisów" in page
    assert "złe hasło, długie" not in page

    with sqlite3.connect(owner.path / "home" / "audit.sqlite") as db:
        db.execute("DROP TRIGGER events_no_update")
        db.execute("UPDATE events SET body = replace(body, 'Wyłącznik', 'Pauza') WHERE seq = 2")
    assert "został zmieniony przy zdarzeniu 2" in owner.get("/audit")


# --- panel --------------------------------------------------------------------------------------


def test_panel_says_the_strategy_did_not_pass(owner: Browser) -> None:
    benchmark = BenchmarkView(
        symbol="SPY", since=f.NOW.date(), bot_pct=Decimal("0.25"), index_pct=Decimal("-1.5")
    )
    owner.publish_bot(benchmark=benchmark)
    page = owner.get("/")
    assert "próba techniczna, nie przeszła backtestu" in page
    assert "Żadna z dotąd zbadanych strategii nie przeszła badania" in page
    assert "+0,25%" in page
    assert "trzymanie SPY: \N{MINUS SIGN}1,50%" in page
    assert "100\u00a0250,50" in page
    assert "+250,50 USD" in page
    assert "blisko limitu" in page


def looked(**counts: Any) -> EntryReport:
    return EntryReport(**{"rising_market": True, "basket": 200, "signals": 0, **counts})


@pytest.mark.parametrize(
    ("report", "sentence", "rows"),
    [
        (looked(rising_market=False, signals=3), "filtr rynku jest zamknięty", 2),
        (looked(), "żadna spółka z koszyka nie wybiła się na nowy szczyt", 2),
        (looked(signals=2, not_tried=2, blocked=True), "bo trzymała go blokada", 3),
        (looked(signals=9, no_room=5, over_limits=3, refused=1), "choć były sygnały", 5),
        (looked(signals=5, bought=4, unfilled=1), "Bot kupił akcje. Spółek: 4.", 4),
        (None, "nie ma zapisanego powodu", 0),
    ],
)
def test_panel_says_why_the_bot_bought_nothing(
    owner: Browser, report: EntryReport | None, sentence: str, rows: int
) -> None:
    owner.publish_bot()
    assert "Zakupy w sesji" not in owner.get("/")
    owner.publish_session(date(2026, 12, 31), looked(signals=1, bought=1))
    owner.publish_session(date(2027, 1, 4), report)
    card = owner.get("/").partition("Zakupy w sesji 04.01.2027")[2].partition("</section>")[0]
    assert sentence in card
    assert card.count("<dt>") == rows


@pytest.mark.parametrize(
    "saved",
    [
        {**looked().model_dump(), "nowe_pole": 1},
        {**looked().model_dump(), "basket": "dużo"},
        {"basket": 200},
        ["lista"],
        "tekst",
    ],
)
def test_unreadable_reason_does_not_hide_the_panel(owner: Browser, saved: object) -> None:
    owner.publish_bot()
    with Ledger(owner.path / "view" / BOT_LEDGER, owner.clock) as ledger:
        BotLedger(ledger, BOT, owner.clock).record_session(date(2027, 1, 4), {"entries": saved})
    page = owner.get("/")
    assert "Zakupy w sesji 04.01.2027" in page
    assert "nie ma zapisanego powodu" in page
    assert "Ostatnie decyzje" in page


def test_position_without_a_full_stop_stands_out(owner: Browser) -> None:
    owner.publish_bot()  # stop jest, ale obejmuje 0 z 45 akcji
    assert "obejmuje tylko 0" in owner.get("/")


def test_old_data_and_silent_programs_are_marked(owner: Browser) -> None:
    guard = WatchdogView(
        at=f.NOW, message="bot działa", bot_works=True, silence_seconds=1, level="NONE"
    )
    publish(owner.path / "view", WATCHDOG_VIEW, guard)
    owner.publish_bot()
    page = owner.get("/")
    assert "pilnuje konta" in page
    assert "milczy" not in page
    owner.wait(minutes=5)
    page = owner.get("/")
    assert page.count("milczy od 5 min") == 2
    assert "dane są stare" in page


def test_strategies_page_has_ten_failures(owner: Browser) -> None:
    page = owner.get("/strategies")
    assert page.count("nie przeszła badania") == 10
    assert "Żadna strategia nie przeszła" in page


# --- badania ------------------------------------------------------------------------------------


def publish_lab(owner: Browser) -> None:
    studies = (
        StudyOption(name="stocks-2026-12", title="Akcje z USA", variants=27),
        StudyOption(name="basket-2026-12", title="Koszyk", variants=27, obstacle="brak danych"),
    )
    publish(owner.path / "lab", LAB_VIEW, LabView(at=f.NOW, studies=studies, trials=91))


def test_study_from_the_list_can_be_started(owner: Browser) -> None:
    owner.get("/studies/stocks-2026-12/run", 404)
    publish_lab(owner)
    assert "91 prób" in owner.get("/studies")
    owner.submit("/studies/stocks-2026-12/run")
    [request] = owner.sent
    assert (request.target, request.study) == ("lab", "stocks-2026-12")
    owner.get("/studies/basket-2026-12/run", 404)
    owner.get("/studies/inne/run", 404)


def test_report_is_shown_safely(owner: Browser) -> None:
    reports = owner.path / "lab" / "reports"
    reports.mkdir(parents=True)
    (reports / "stocks.md").write_text(
        "# Raport\n\n| A | B |\n| --- | ---: |\n| <script>x</script> | 1 |\n", encoding="utf-8"
    )
    (owner.path / "lab" / "secret.md").write_text("tajne", encoding="utf-8")
    page = owner.get("/reports/stocks.md")
    assert "<h2>Raport</h2>" in page
    assert "&lt;script&gt;x" in page
    for name in ("brak.md", "..%2Fsecret.md", ".md", "stocks.txt"):
        owner.get(f"/reports/{name}", 404)


@pytest.mark.parametrize("equity", [99_000, 1_000_000, 12_345_678])
def test_chart_labels_fit_on_a_phone(equity: int) -> None:
    points = [
        EquityPoint(f.NOW + timedelta(days=i), Decimal(equity) * (100 + i) / 100) for i in range(3)
    ]
    chart = equity_chart(points)
    assert chart is not None
    # Na telefonie podpis ma 20 px, a cyfra tej czcionki najwyżej 0,57 wysokości.
    assert all(len(text) * 0.57 * 20 <= chart.left - 8 for _, text in chart.ticks)
    assert chart.line.startswith(f"M{chart.left}")


def test_reason_explains_its_number() -> None:
    assert reason("wybicie 0.1559") == "wybicie na nowy szczyt o 0,16 zwykłego dziennego ruchu"
    assert reason("nowy dołek") == "nowy dołek"
    assert reason("wybicie bez liczby") == "wybicie bez liczby"
