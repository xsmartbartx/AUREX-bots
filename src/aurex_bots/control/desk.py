"""Strona, która wykonuje prośby: sprawdza ważność i podpis, zapisuje je i odpowiada."""

from __future__ import annotations

import contextlib
import sqlite3
from collections.abc import Callable, Collection
from datetime import datetime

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

    def take(self, only: Collection[ControlAction] = tuple(ControlAction)) -> list[ControlRequest]:
        """Nowe prośby do wykonania. Każda trafia do dziennika, zanim ktokolwiek zacznie działać.

        ``only`` zostawia resztę na później. Prośby nieważne dostają odmowę, każda raz.
        """
        accepted = []
        waiting = self._requests.waiting(self._target)
        self._seen &= {r.request_id for r in waiting}
        for request in waiting:
            if request.action not in self._actions or request.action not in only:
                continue
            if request.request_id in self._seen:
                continue
            self._seen.add(request.request_id)
            if self._admit(request):
                accepted.append(request)
        return accepted

    def _admit(self, request: ControlRequest) -> bool:
        key = f"request-{self._source}-{request.request_id}"
        safe = request.action in SAFE_ACTIONS
        try:
            if self._journal.has_command(key):
                return False
            problem = self._problem(request)
            if problem is None:
                body = request.model_dump(mode="json", exclude={"signature"})
                self._journal.record_command(key, request.issued_at, body)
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
        self._answer(request, ResultStatus.ACCEPTED, message)

    def done(self, request: ControlRequest, message: str) -> None:
        self._answer(request, ResultStatus.DONE, message)

    def refuse(self, request: ControlRequest, message: str) -> None:
        self._answer(request, ResultStatus.REFUSED, message)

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
