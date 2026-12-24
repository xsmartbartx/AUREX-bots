"""Strona, która wykonuje prośby: sprawdza ważność i podpis, zapisuje je i odpowiada."""

from __future__ import annotations

import contextlib
import sqlite3

from aurex_bots.control.box import RequestBox, RequestResult, ResultBox, ResultStatus
from aurex_bots.control.password import Verifier
from aurex_bots.control.request import SIGNED_ACTIONS, ControlAction, ControlRequest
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
    ) -> None:
        """``actions``: prośby, na które ten program reaguje; reszta należy do innych."""
        self._source = source
        self._target = target
        self._actions = actions
        self._requests = requests
        self._results = results
        self._journal = journal
        self._verifier = verifier
        self._clock = clock
        self._seen: set[str] = set()

    def take(self) -> list[ControlRequest]:
        """Nowe prośby do wykonania. Każda trafia do dziennika, zanim ktokolwiek zacznie działać."""
        accepted = []
        for request in self._requests.pending(self._target, self._clock.now()):
            if request.action not in self._actions or request.request_id in self._seen:
                continue
            self._seen.add(request.request_id)
            if self._admit(request):
                accepted.append(request)
        return accepted

    def _admit(self, request: ControlRequest) -> bool:
        signed = request.action in SIGNED_ACTIONS
        if signed and not self._verifier.accepts(request):
            self.refuse(request, "podpis hasłem się nie zgadza; ustaw hasło konsoli jeszcze raz")
            return False
        key = f"request-{self._source}-{request.request_id}"
        try:
            if self._journal.has_command(key):
                return False
            body = request.model_dump(mode="json", exclude={"signature"})
            self._journal.record_command(key, request.issued_at, body)
        except (AurexBotsError, sqlite3.Error, OSError):
            # Bez śladu w dzienniku wolno tylko zmniejszać ryzyko.
            if signed or request.action is ControlAction.BACKTEST:
                self.refuse(request, "nie udało się zapisać prośby w dzienniku")
                return False
        return True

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
