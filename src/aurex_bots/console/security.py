"""Zabezpieczenia konsoli: sesje, blokada po błędnych hasłach i nagłówki odpowiedzi."""

from __future__ import annotations

import contextlib
import hashlib
import json
import secrets
from collections.abc import Awaitable, Callable, MutableMapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path
from threading import Lock
from typing import Any

from aurex_bots.control import read_small, write_atomic
from aurex_bots.core import Clock

IDLE = timedelta(minutes=30)
LONGEST = timedelta(hours=12)
_MAX_SESSIONS = 20
#: Tyle błędnych haseł z rzędu przechodzi bez kary; potem blokada rośnie dwukrotnie, do godziny.
FREE_ATTEMPTS = 5
_FIRST_LOCK = timedelta(minutes=1)
_LONGEST_LOCK = timedelta(hours=1)

_HEADERS = {
    "content-security-policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
        "connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
    ),
    "x-content-type-options": "nosniff",
    "x-frame-options": "DENY",
    # `no-referrer` kasowałby też nagłówek Origin, po którym poznajemy własne formularze.
    "referrer-policy": "same-origin",
    "cross-origin-opener-policy": "same-origin",
    "cross-origin-resource-policy": "same-origin",
    "permissions-policy": "camera=(), geolocation=(), microphone=()",
    "cache-control": "no-store",
}


@dataclass(frozen=True, slots=True)
class Session:
    csrf: str
    opened_at: datetime
    used_at: datetime
    #: Skrót pliku z hasłem; nowe hasło kończy wszystkie stare sesje.
    fingerprint: str


class Sessions:
    """Sesje w pamięci: restart konsoli wylogowuje. Pamiętamy tylko skrót ciasteczka."""

    def __init__(self, clock: Clock) -> None:
        self._clock = clock
        self._sessions: dict[str, Session] = {}
        self._lock = Lock()

    def open(self, fingerprint: str) -> str:
        now, token = self._clock.now(), secrets.token_urlsafe(32)
        with self._lock:
            alive = {k: s for k, s in self._sessions.items() if _is_alive(s, now)}
            newest = sorted(alive, key=lambda k: alive[k].used_at)[-(_MAX_SESSIONS - 1) :]
            self._sessions = {k: alive[k] for k in newest}
            session = Session(secrets.token_urlsafe(32), now, now, fingerprint)
            self._sessions[_digest(token)] = session
        return token

    def find(self, token: str, fingerprint: str, *, active: bool) -> Session | None:
        """``active``: ruch człowieka, który przedłuża sesję; samo odświeżanie strony nie."""
        key, now = _digest(token), self._clock.now()
        with self._lock:
            session = self._sessions.get(key)
            if session is None:
                return None
            if not _is_alive(session, now) or session.fingerprint != fingerprint:
                del self._sessions[key]
                return None
            if active:
                self._sessions[key] = replace(session, used_at=now)
            return session

    def close(self, token: str) -> None:
        with self._lock:
            self._sessions.pop(_digest(token), None)


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _is_alive(session: Session, now: datetime) -> bool:
    return now - session.used_at < IDLE and now - session.opened_at < LONGEST


class Lockout:
    """Wspólny licznik błędnych haseł dla logowania i akcji z hasłem; przeżywa restart."""

    def __init__(self, path: Path, clock: Clock) -> None:
        self._path = path
        self._clock = clock
        self._failures = 0
        self._until: datetime | None = None
        content = read_small(path, 1024)
        if content is None:
            return
        with contextlib.suppress(ValueError, TypeError, KeyError):
            saved = json.loads(content)
            self._failures = int(saved["failures"])
            self._until = datetime.fromisoformat(saved["until"]) if saved["until"] else None

    def until(self) -> datetime | None:
        """Koniec blokady; ``None``, gdy hasło wolno teraz podać."""
        if self._until is None or self._clock.now() >= self._until:
            return None
        return self._until

    def fail(self) -> None:
        self._failures += 1
        extra = self._failures - FREE_ATTEMPTS
        if extra >= 0:
            # Wykładnik z limitem: przy tysiącach prób potęga przekroczyłaby zakres dat.
            self._until = self._clock.now() + min(_FIRST_LOCK * 2 ** min(extra, 10), _LONGEST_LOCK)
        self._save()

    def clear(self) -> None:
        if self._failures or self._until is not None:
            self._failures, self._until = 0, None
            self._save()

    def _save(self) -> None:
        until = None if self._until is None else self._until.isoformat()
        body = json.dumps({"failures": self._failures, "until": until})
        # Bez miejsca na dysku licznik działa dalej w pamięci.
        with contextlib.suppress(OSError):
            write_atomic(self._path, body.encode())


type Scope = MutableMapping[str, Any]
type Message = MutableMapping[str, Any]
type Receive = Callable[[], Awaitable[Message]]
type Send = Callable[[Message], Awaitable[None]]
type AsgiApp = Callable[[Scope, Receive, Send], Awaitable[None]]


class Shield:
    """Odrzuca obce nazwy hosta (ochrona przed DNS rebinding) i dokłada nagłówki do odpowiedzi."""

    def __init__(self, app: AsgiApp, *, host: str, secure: bool) -> None:
        self._app = app
        self._host = host.encode()
        headers = _HEADERS | ({"strict-transport-security": "max-age=31536000"} if secure else {})
        self._headers = [(k.encode(), v.encode()) for k, v in headers.items()]

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            if scope["type"] == "lifespan":
                await self._app(scope, receive, send)
            return

        async def shielded(message: Message) -> None:
            if message["type"] == "http.response.start":
                ours = {name for name, _ in self._headers}
                kept = [(k, v) for k, v in message.get("headers", ()) if k.lower() not in ours]
                message["headers"] = [*kept, *self._headers]
            await send(message)

        hosts = [v for k, v in scope["headers"] if k == b"host"]
        if hosts != [self._host]:
            await shielded({"type": "http.response.start", "status": 421, "headers": []})
            await shielded({"type": "http.response.body", "body": b"Nieznany adres konsoli\n"})
            return
        await self._app(scope, receive, shielded)


__all__ = ["FREE_ATTEMPTS", "IDLE", "LONGEST", "Lockout", "Session", "Sessions", "Shield"]
