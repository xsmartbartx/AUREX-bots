"""Strona, która wykonuje prośby: sprawdza ważność i podpis, zapisuje je i odpowiada."""

from __future__ import annotations

import contextlib
import sqlite3
from collections.abc import Callable, Collection
from datetime import datetime, timedelta

from aurex_bots.control.box import RequestBox, RequestResult, ResultBox, ResultStatus
from aurex_bots.control.password import Verifier
from aurex_bots.control.request import (
    SAFE_ACTIONS,
    SIGNED_ACTIONS,
    ControlAction,
    ControlRequest,
)
from aurex_bots.core import AurexBotsError, Clock
from aurex_bots.ledger import BotLedger


class Desk:
    """Prośby do jednego programu. Żadna metoda nie zgłasza błędu skrzynki ani dziennika."""

    def __init__(
        self,
        *,
        source: str,
        target: str,
        actions: frozenset[ControlAction],
        requests: RequestBox,
        results: ResultBox,
        journal: BotLedger,
        verifier: Verifier,
        clock: Clock,
        released_at: Callable[[], datetime | None] = lambda: None,
    ) -> None:
        """``actions``: prośby, na które ten program reaguje; reszta należy do innych.

        ``released_at``: ostatnie zdjęcie blokady. Starsza pauza nie może go cofnąć.
        """
        self._source = source
        self._target = target
        self._actions = actions
        self._requests = requests
        self._results = results
        self._journal = journal
        self._verifier = verifier
        self._clock = clock
        self._released_at = released_at
        self._seen: set[str] = set()
        #: Prośby, które się nie udały: kiedy spróbować znowu i co już widzi właściciel.
        self._again: dict[str, tuple[datetime, str]] = {}

    def take(self, only: Collection[ControlAction] = tuple(ControlAction)) -> list[ControlRequest]:
        """Nowe prośby do wykonania. ``only`` zostawia resztę na później.

        Prośba zwiększająca ryzyko trafia do dziennika przed wykonaniem, więc po awarii się nie
        powtórzy. Zmniejszająca ryzyko trafia tam dopiero z ostateczną odpowiedzią, więc awaria jej
        nie zgubi. Prośby nieważne dostają odmowę, każda raz.
        """
        accepted = []
        waiting = self._requests.waiting(self._target)
        known = {r.request_id for r in waiting}
        self._seen &= known
        self._again = {k: v for k, v in self._again.items() if k in known}
        for request in waiting:
            if request.action not in self._actions or request.action not in only:
                continue
            if request.request_id in self._seen and not self._is_due(request):
                continue
            self._seen.add(request.request_id)
            if self._admit(request):
                accepted.append(request)
        return accepted

    def newer_block(self, request: ControlRequest) -> ControlRequest | None:
        """Pauza, zatrzymanie albo wyłącznik, które właściciel wysłał po ``request``."""
        for other in self._requests.waiting(self._target):
            if other.action in SAFE_ACTIONS and other.issued_at > request.issued_at:
                return other
        return None

    def _is_due(self, request: ControlRequest) -> bool:
        again = self._again.get(request.request_id)
        return again is not None and self._clock.now() >= again[0]

    def _key(self, request: ControlRequest) -> str:
        return f"request-{self._source}-{request.request_id}"

    def _record(self, request: ControlRequest) -> None:
        body = request.model_dump(mode="json", exclude={"signature"})
        self._journal.record_command(self._key(request), request.issued_at, body)

    def _admit(self, request: ControlRequest) -> bool:
        safe = request.action in SAFE_ACTIONS
        try:
            if self._journal.has_command(self._key(request)):
                return False
            problem = self._problem(request)
            if problem is None and not safe:
                self._record(request)
        except (AurexBotsError, sqlite3.Error, OSError):
            # Bez śladu w dzienniku wolno tylko zmniejszać ryzyko.
            problem = None if safe else "nie udało się zapisać prośby w dzienniku"
        if problem is None:
            return True
        if not self._results.has_final(self._source, request.request_id):
            self.refuse(request, problem)
        return False

    def _problem(self, request: ControlRequest) -> str | None:
        now = self._clock.now()
        if request.expired(now):
            return "odrzucona, bo program odebrał ją po terminie; wyślij ją jeszcze raz"
        if request.action in SAFE_ACTIONS:
            released = self._released_at()
            if released is not None and request.issued_at < released:
                return "odrzucona, blokadę zdjęto później"
            return None
        if request.is_early(now):
            return "odrzucona, bo zegar konsoli się spieszy"
        if request.action in SIGNED_ACTIONS and not self._verifier.accepts(request):
            return "podpis hasłem się nie zgadza; ustaw hasło konsoli jeszcze raz"
        return None

    def accept(self, request: ControlRequest, message: str) -> None:
        if request.request_id not in self._again:
            self._answer(request, ResultStatus.ACCEPTED, message)

    def retry(self, request: ControlRequest, message: str, *, after_s: float) -> None:
        """Prośba zmniejszająca ryzyko wróci z ``take``, aż się uda albo straci ważność."""
        _, shown = self._again.get(request.request_id, (None, ""))
        if message != shown:
            self._answer(request, ResultStatus.ACCEPTED, message)
        due = self._clock.now() + timedelta(seconds=after_s)
        self._again[request.request_id] = (due, message)

    def done(self, request: ControlRequest, message: str) -> None:
        self._finish(request, ResultStatus.DONE, message)

    def refuse(self, request: ControlRequest, message: str) -> None:
        self._finish(request, ResultStatus.REFUSED, message)

    def _finish(self, request: ControlRequest, status: ResultStatus, message: str) -> None:
        self._again.pop(request.request_id, None)
        self._answer(request, status, message)
        if request.action in SAFE_ACTIONS:
            # Bez tego wpisu program po restarcie zablokuje bota drugi raz, a to nie szkodzi.
            with contextlib.suppress(AurexBotsError, sqlite3.Error, OSError):
                self._record(request)

    def _answer(self, request: ControlRequest, status: ResultStatus, message: str) -> None:
        result = RequestResult(
            request_id=request.request_id,
            source=self._source,
            status=status,
            message=message[:1000],
            at=self._clock.now(),
        )
        # Odpowiedź jest tylko dla oka właściciela; jej brak niczego nie zatrzymuje.
        with contextlib.suppress(OSError):
            self._results.answer(result)


__all__ = ["Desk"]
