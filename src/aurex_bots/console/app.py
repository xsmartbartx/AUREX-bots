"""Panel i konsola w przeglądarce (ADR-B13).

Konsola nie zna kluczy Alpaki i niczego nie wykonuje: czyta stan, który publikują programy, i
zostawia im prośby. Prośby zwiększające ryzyko podpisuje kluczem z hasła, które właściciel podaje
za każdym razem.
"""

from __future__ import annotations

import re
import secrets
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from http import HTTPStatus
from pathlib import Path
from threading import Lock
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.requests import ClientDisconnect, Request
from starlette.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from aurex_bots.console.audit import ACTOR, AuditEntry, AuditLog
from aurex_bots.console.catalog import load_catalog
from aurex_bots.console.reading import History
from aurex_bots.console.render import STATIC, equity_chart, markdown, templates
from aurex_bots.console.security import Lockout, Session, Sessions, Shield
from aurex_bots.control import (
    BOT_LEDGER,
    BOT_VIEW,
    LAB_TARGET,
    LAB_VIEW,
    SIGNED_ACTIONS,
    WATCHDOG_LEDGER,
    WATCHDOG_VIEW,
    BotView,
    ControlAction,
    ControlRequest,
    LabView,
    PasswordFile,
    RequestBox,
    RequestResult,
    ResultBox,
    RunState,
    StudyOption,
    WatchdogView,
    read_password_file,
    read_small,
    read_view,
    sign,
    valid_for,
)
from aurex_bots.core import Clock, ConfigurationError
from aurex_bots.core.types import new_id

#: Program, który dłużej się nie odzywa, panel pokazuje jako milczący.
SILENT_AFTER = timedelta(seconds=90)
_OLD_ACCOUNT = timedelta(seconds=120)
#: Po tym czasie bez odpowiedzi panel podpowiada wyłącznik z terminala.
_LATE_ANSWER = timedelta(minutes=2)
_MAX_FORM = 4096
_MAX_REPORT = 512 * 1024
_REPORT_NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,80}\.md")

type Form = Mapping[str, str]
type Endpoint = Callable[[Request], Awaitable[Response]]


@dataclass(frozen=True, slots=True)
class ConsoleSettings:
    bot_id: str
    #: Adres, pod którym właściciel otwiera konsolę. Inne nazwy hosta są odrzucane.
    public_url: str
    #: Skrót hasła; konsola tylko go czyta.
    login: Path
    #: Dziennik audytu i licznik błędnych haseł; zapisuje je tylko konsola.
    home: Path
    requests: Path
    view: Path
    lab: Path
    catalog: Path
    #: Wyłącznik do wpisania w terminalu, gdy konsola nie działa albo logowanie jest zablokowane.
    kill_command: str
    password_command: str
    #: Napis na każdej stronie, że dane są przykładowe.
    sample: bool = False


@dataclass(frozen=True, slots=True)
class ActionPage:
    title: str
    button: str
    #: Co się stanie; właściciel czyta to przed potwierdzeniem.
    effect: str
    tone: str


ACTIONS = {
    ControlAction.PAUSE: ActionPage(
        "Pauza bota",
        "Wstrzymaj bota",
        "Bot przestanie kupować. Otwarte pozycje i ich stop-lossy zostają, a bot dalej je zamyka "
        "według reguł. Pauzę zdejmiesz hasłem.",
        "warning",
    ),
    ControlAction.KILL: ActionPage(
        "Wyłącznik",
        "Zamknij wszystko i zablokuj konto",
        "Anuluje zlecenia, sprzeda wszystkie pozycje na koncie, także otwarte ręcznie, i zablokuje "
        "nowe zlecenia. Przy zamkniętej giełdzie sprzedaż poczeka na otwarcie.",
        "critical",
    ),
    ControlAction.STOP: ActionPage(
        "Zatrzymanie bota",
        "Zatrzymaj bota",
        "Program bota przestanie podejmować decyzje, także o sprzedaży. Pozycje i ich stop-lossy "
        "zostają w Alpace, a strażnik pilnuje konta dalej.",
        "warning",
    ),
    ControlAction.START: ActionPage(
        "Start bota",
        "Uruchom bota",
        "Bot zacznie prowadzić konto paper. Jeśli trzyma go blokada, nie będzie kupował, "
        "dopóki jej nie zdejmiesz.",
        "neutral",
    ),
    ControlAction.RELEASE: ActionPage(
        "Zdjęcie blokady",
        "Zdejmij blokadę",
        "Bot znowu będzie mógł kupować. Strażnik przerwie pracę na czas zmiany, najwyżej na 90 "
        "sekund.",
        "neutral",
    ),
}


class Console:
    def __init__(self, settings: ConsoleSettings, clock: Clock) -> None:
        address = urlsplit(settings.public_url)
        plain = address.path in {"", "/"} and not (address.query or address.username)
        if address.scheme not in {"http", "https"} or not address.netloc or not plain:
            msg = f"Adres konsoli ma wyglądać jak http://127.0.0.1:8090: {settings.public_url}"
            raise ConfigurationError(msg)
        self._settings = settings
        self._clock = clock
        self._origin = f"{address.scheme}://{address.netloc}"
        self._host = address.netloc
        self._secure = address.scheme == "https"
        self._cookie = "__Host-aurex" if self._secure else "aurex_console"
        self._sessions = Sessions(clock)
        self._lockout = Lockout(settings.home / "lockout.json", clock)
        self._password_check = Lock()
        self._audit = AuditLog(settings.home / "audit.sqlite", settings.bot_id, clock)
        self._catalog = load_catalog(settings.catalog)
        self._requests = RequestBox(settings.requests)
        self._results = (ResultBox(settings.view / "results"), ResultBox(settings.lab / "results"))
        self._history = History(settings.view / BOT_LEDGER, settings.bot_id, clock)
        self._guard_history = History(settings.view / WATCHDOG_LEDGER, settings.bot_id, clock)
        self._templates = templates()

    def app(self) -> Shield:
        routes = [
            Route("/health", _health),
            Route("/login", self._show_login, methods=["GET"]),
            Route("/login", self._form(self._login), methods=["POST"]),
            Route("/logout", self._action(self._logout), methods=["POST"]),
            Route("/", self._page(self._panel)),
            Route("/history", self._page(self._history_page)),
            Route("/strategies", self._page(self._strategies)),
            Route("/studies", self._page(self._studies)),
            Route("/studies/{name}/run", self._page(self._confirm_study), methods=["GET"]),
            Route("/studies/{name}/run", self._action(self._run_study), methods=["POST"]),
            Route("/reports/{name}", self._page(self._report)),
            Route("/control", self._page(self._control)),
            Route("/control/{action}", self._page(self._confirm), methods=["GET"]),
            Route("/control/{action}", self._action(self._submit), methods=["POST"]),
            Route("/audit", self._page(self._audit_page)),
            Mount("/static", StaticFiles(directory=STATIC)),
        ]
        inner = Starlette(
            routes=routes,
            exception_handlers={HTTPException: self._refusal, Exception: self._crash},
        )
        return Shield(inner, host=self._host, secure=self._secure)

    # --- wejście ---------------------------------------------------------------------------

    def _session(self, request: Request) -> Session | None:
        token, saved = request.cookies.get(self._cookie), self._password()
        if token is None or saved is None:
            return None
        active = request.headers.get("x-auto-refresh") is None
        return self._sessions.find(token, saved.fingerprint, active=active)

    def _password(self) -> PasswordFile | None:
        """Uszkodzony plik działa jak brak hasła: nikt nie wejdzie, dopóki nie powstanie nowe."""
        try:
            return read_password_file(self._settings.login)
        except ConfigurationError:
            return None

    def _page(self, view: Callable[[Request, Session], Response]) -> Endpoint:
        async def endpoint(request: Request) -> Response:
            session = await run_in_threadpool(self._session, request)
            if session is None:
                if request.headers.get("x-auto-refresh") is not None:
                    return PlainTextResponse("Sesja wygasła", HTTPStatus.UNAUTHORIZED)
                return RedirectResponse("/login", HTTPStatus.SEE_OTHER)
            return await run_in_threadpool(view, request, session)

        return endpoint

    def _form(self, view: Callable[[Request, Form], Response]) -> Endpoint:
        """Formularz tylko z naszej strony: przeglądarka sama dopisuje jej adres w Origin."""

        async def endpoint(request: Request) -> Response:
            if request.headers.get("origin") != self._origin:
                raise HTTPException(HTTPStatus.FORBIDDEN, "Formularz nie pochodzi z tej konsoli.")
            return await run_in_threadpool(view, request, await _read_form(request))

        return endpoint

    def _action(self, view: Callable[[Request, Session, Form], Response]) -> Endpoint:
        def checked(request: Request, form: Form) -> Response:
            session = self._session(request)
            if session is None:
                return RedirectResponse("/login", HTTPStatus.SEE_OTHER)
            if not secrets.compare_digest(form.get("csrf", "").encode(), session.csrf.encode()):
                raise HTTPException(HTTPStatus.FORBIDDEN, "Strona jest nieaktualna, odśwież ją.")
            return view(request, session, form)

        return self._form(checked)

    async def _show_login(self, request: Request) -> Response:
        if await run_in_threadpool(self._session, request) is not None:
            return RedirectResponse("/", HTTPStatus.SEE_OTHER)
        return await run_in_threadpool(self._login_page, "")

    def _login_page(self, error: str, status: HTTPStatus = HTTPStatus.OK) -> Response:
        return self._html(
            "login.html",
            None,
            status=status,
            error=error,
            locked_until=self._lockout.until(),
            has_password=self._password() is not None,
        )

    def _login(self, _request: Request, form: Form) -> Response:
        saved, problem = self._check_password(form.get("password", ""), "logowanie")
        if saved is None:
            return self._login_page(problem, HTTPStatus.UNAUTHORIZED)
        self._audit.record("logowanie", "udane")
        response = RedirectResponse("/", HTTPStatus.SEE_OTHER)
        response.set_cookie(
            self._cookie,
            self._sessions.open(saved.fingerprint),
            path="/",
            httponly=True,
            samesite="strict",
            secure=self._secure,
        )
        return response

    def _logout(self, request: Request, _session: Session, _form: Form) -> Response:
        self._sessions.close(request.cookies.get(self._cookie, ""))
        self._audit.record("wylogowanie")
        response = RedirectResponse("/login", HTTPStatus.SEE_OTHER)
        response.delete_cookie(
            self._cookie, path="/", httponly=True, samesite="strict", secure=self._secure
        )
        return response

    def _check_password(self, password: str, purpose: str) -> tuple[PasswordFile | None, str]:
        """Plik z hasłem, gdy hasło się zgadza, a inaczej powód odmowy."""
        # Sprawdzenie zajmuje dużo pamięci, więc trwa najwyżej jedno naraz.
        if not self._password_check.acquire(blocking=False):
            return None, "Trwa sprawdzanie innego hasła. Spróbuj za chwilę."
        try:
            if self._lockout.until() is not None:
                return None, "Za dużo błędnych haseł. Poczekaj do końca blokady."
            saved = self._password()
            if saved is None:
                return None, "Hasło nie jest ustawione."
            if saved.matches(password):
                self._lockout.clear()
                return saved, ""
            self._lockout.fail()
        finally:
            self._password_check.release()
        self._audit.record("błędne hasło", purpose, actor="nieznany")
        return None, "Hasło się nie zgadza."

    # --- widoki ----------------------------------------------------------------------------

    def _bot_view(self) -> BotView | None:
        return read_view(self._settings.view, BOT_VIEW, BotView)

    def _panel(self, _request: Request, session: Session) -> Response:
        now, bot = self._clock.now(), self._bot_view()
        guard = read_view(self._settings.view, WATCHDOG_VIEW, WatchdogView)
        account = None if bot is None else bot.account
        points = self._history.equity()
        return self._html(
            "panel.html",
            session,
            bot=bot,
            guard=guard,
            bot_silent=bot is None or now - bot.at > SILENT_AFTER,
            guard_silent=guard is None or now - guard.at > SILENT_AFTER,
            account_old=account is not None and now - account.read_at > _OLD_ACCOUNT,
            strategy=None if bot is None else self._catalog.find(bot.strategy),
            none_passed=self._catalog.none_passed,
            chart=equity_chart(points),
            last_session=self._history.last_session(),
            decisions=self._history.decisions(5),
            RunState=RunState,
        )

    def _history_page(self, _request: Request, session: Session) -> Response:
        return self._html(
            "history.html",
            session,
            trades=self._history.trades(200),
            decisions=self._history.decisions(200),
            alarms=self._guard_history.alarms(50),
        )

    def _strategies(self, _request: Request, session: Session) -> Response:
        bot = self._bot_view()
        used = None if bot is None else bot.strategy
        return self._html("strategies.html", session, catalog=self._catalog, used=used)

    def _studies(self, _request: Request, session: Session) -> Response:
        return self._html("studies.html", session, lab=self._lab(), silent=self._lab_silent())

    def _lab(self) -> LabView | None:
        return read_view(self._settings.lab, LAB_VIEW, LabView)

    def _lab_silent(self) -> bool:
        lab = self._lab()
        return lab is None or self._clock.now() - lab.at > SILENT_AFTER

    def _report(self, request: Request, session: Session) -> Response:
        name = request.path_params["name"]
        content = None
        if _REPORT_NAME.fullmatch(name):
            content = read_small(self._settings.lab / "reports" / name, _MAX_REPORT)
        if content is None:
            raise HTTPException(HTTPStatus.NOT_FOUND, "Nie ma takiego raportu.")
        text = markdown(content.decode("utf-8", errors="replace"))
        return self._html("report.html", session, report=text)

    def _audit_page(self, _request: Request, session: Session) -> Response:
        entries, problem = self._audit.entries(300), self._audit.problem() or self._audit.trouble
        return self._html("audit.html", session, entries=entries, problem=problem)

    # --- prośby ----------------------------------------------------------------------------

    def _control(self, _request: Request, session: Session) -> Response:
        # Od każdego programu ostatnia odpowiedź: „w toku" znika, gdy prośba jest wykonana.
        answers: dict[str, dict[str, RequestResult]] = {}
        for box in self._results:
            for result in box.results():
                answers.setdefault(result.request_id, {})[result.source] = result
        return self._html(
            "control.html",
            session,
            bot=self._bot_view(),
            actions=ACTIONS,
            sent=self._sent()[:10],
            answers=answers,
            audit_trouble=self._audit.trouble,
            late_before=self._clock.now() - _LATE_ANSWER,
            RunState=RunState,
        )

    def _sent(self) -> list[AuditEntry]:
        """Prośby od najnowszej. Lista nie zależy od audytu, bo wyłącznik działa także bez niego.

        Audyt dodaje tylko te starsze, które zniknęły ze skrzynki po restarcie serwera.
        """
        found = {e.request_id: e for e in self._audit.entries(100) if e.request_id is not None}
        for target in (self._settings.bot_id, LAB_TARGET):
            for request in self._requests.waiting(target):
                found[request.request_id] = AuditEntry(
                    request.issued_at, request.actor, *_described(request), request.request_id
                )
        return sorted(found.values(), key=lambda e: e.at, reverse=True)

    def _confirm(self, request: Request, session: Session) -> Response:
        return self._confirm_page(_asked(request), session, "")

    def _confirm_page(
        self,
        action: ControlAction,
        session: Session,
        error: str,
        status: HTTPStatus = HTTPStatus.OK,
    ) -> Response:
        bot = self._bot_view()
        consent = None
        if action is ControlAction.RELEASE and bot is not None and bot.needs_consent:
            consent = f"{bot.drawdown_pct:.1f}"
        return self._html(
            "confirm.html",
            session,
            status=status,
            action=action,
            page=ACTIONS[action],
            signed=action in SIGNED_ACTIONS,
            consent=consent,
            blocks=() if bot is None else bot.blocks,
            error=error,
            locked_until=self._lockout.until(),
        )

    def _submit(self, request: Request, session: Session, form: Form) -> Response:
        action = _asked(request)
        if action not in SIGNED_ACTIONS:
            self._send(self._request(action))
            return RedirectResponse("/control", HTTPStatus.SEE_OTHER)
        consent = None
        if form.get("consent"):
            if form.get("agreed") != "yes":
                error = "Zaznacz zgodę na spadek kapitału."
                return self._confirm_page(action, session, error, HTTPStatus.BAD_REQUEST)
            consent = _percent(form["consent"])
        password = form.get("password", "")
        saved, problem = self._check_password(password, ACTIONS[action].title)
        key = None if saved is None else saved.unlock(password)
        if key is None:
            return self._confirm_page(action, session, problem, HTTPStatus.UNAUTHORIZED)
        signed = sign(self._request(action, drawdown_consent=consent), key)
        if not self._send(signed, needs_audit=True):
            error = "Nie udało się zapisać wpisu w dzienniku audytu, więc niczego nie wysłałem."
            return self._confirm_page(action, session, error, HTTPStatus.SERVICE_UNAVAILABLE)
        return RedirectResponse("/control", HTTPStatus.SEE_OTHER)

    def _request(self, action: ControlAction, **extra: Any) -> ControlRequest:
        now = self._clock.now()
        target = LAB_TARGET if action is ControlAction.BACKTEST else self._settings.bot_id
        return ControlRequest(
            request_id=new_id("req"),
            target=target,
            action=action,
            actor=ACTOR,
            issued_at=now,
            expires_at=now + valid_for(action),
            **extra,
        )

    def _send(self, request: ControlRequest, *, needs_audit: bool = False) -> bool:
        """Bez wpisu w audycie przechodzi tylko to, co zmniejsza ryzyko."""
        title, detail = _described(request)
        saved = self._audit.record(title, detail, request_id=request.request_id)
        if not saved and needs_audit:
            return False
        self._requests.send(request)
        return True

    def _confirm_study(self, request: Request, session: Session) -> Response:
        return self._html("run.html", session, study=self._study(request), lab=self._lab())

    def _run_study(self, request: Request, _session: Session, _form: Form) -> Response:
        study = self._study(request)
        prepared = self._request(ControlAction.BACKTEST, study=study.name)
        if not self._send(prepared, needs_audit=True):
            raise HTTPException(HTTPStatus.SERVICE_UNAVAILABLE, "Dziennik audytu nie działa.")
        return RedirectResponse("/studies", HTTPStatus.SEE_OTHER)

    def _study(self, request: Request) -> StudyOption:
        lab = self._lab()
        options = () if lab is None else lab.studies
        for option in options:
            if option.name == request.path_params["name"] and option.obstacle is None:
                return option
        raise HTTPException(HTTPStatus.NOT_FOUND, "Tego badania nie da się tu uruchomić.")

    # --- odpowiedzi ------------------------------------------------------------------------

    def _html(
        self,
        name: str,
        session: Session | None,
        *,
        status: HTTPStatus = HTTPStatus.OK,
        **context: Any,
    ) -> Response:
        text = self._templates.get_template(name).render(
            session=session,
            settings=self._settings,
            now=self._clock.now(),
            page_name=name.removesuffix(".html"),
            **context,
        )
        return HTMLResponse(text, status)

    async def _refusal(self, _request: Request, exc: Exception) -> Response:
        status = exc.status_code if isinstance(exc, HTTPException) else 500
        detail = exc.detail if isinstance(exc, HTTPException) else ""
        if status == HTTPStatus.NOT_FOUND and detail == HTTPStatus.NOT_FOUND.phrase:
            detail = "Nie ma takiej strony."
        return self._html("error.html", None, status=HTTPStatus(status), message=detail)

    async def _crash(self, _request: Request, _exc: Exception) -> Response:
        message = "Konsola ma błąd. Bot i strażnik działają niezależnie od niej."
        status = HTTPStatus.INTERNAL_SERVER_ERROR
        return self._html("error.html", None, status=status, message=message)


async def _health(_request: Request) -> Response:
    return PlainTextResponse("ok\n")


async def _read_form(request: Request) -> Form:
    kind = request.headers.get("content-type", "").partition(";")[0].strip()
    if kind != "application/x-www-form-urlencoded":
        raise HTTPException(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "Nieznany rodzaj formularza.")
    body = b""
    try:
        async for part in request.stream():
            body += part
            if len(body) > _MAX_FORM:
                raise HTTPException(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "Formularz za duży.")
        return dict(parse_qsl(body.decode(), keep_blank_values=True, max_num_fields=10))
    except (ValueError, ClientDisconnect) as exc:
        raise HTTPException(HTTPStatus.BAD_REQUEST, "Nieczytelny formularz.") from exc


def _described(request: ControlRequest) -> tuple[str, str]:
    """Nazwa i szczegóły prośby, takie same na liście próśb i w audycie."""
    if request.study:
        return "Badanie", request.study
    consent = request.drawdown_consent
    detail = "" if consent is None else f"zgoda na spadek {consent}%"
    return ACTIONS[request.action].title, detail


def _asked(request: Request) -> ControlAction:
    for action in ACTIONS:
        if action.value == request.path_params["action"]:
            return action
    raise HTTPException(HTTPStatus.NOT_FOUND, "Nie ma takiej akcji.")


def _percent(text: str) -> Decimal:
    try:
        value = Decimal(text)
    except InvalidOperation:
        value = Decimal("NaN")
    if not value.is_finite() or not 0 <= value <= 100:
        raise HTTPException(HTTPStatus.BAD_REQUEST, "Niepoprawny procent spadku.")
    return value


__all__ = ["ACTIONS", "SILENT_AFTER", "Console", "ConsoleSettings"]
