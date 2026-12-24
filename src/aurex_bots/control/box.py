"""Skrzynki między konsolą a programami: małe pliki JSON, zapisywane przez zmianę nazwy.

Każdy katalog ma jedną stronę, która w nim pisze. Czytający nie zakłada niczego o treści: plik za
duży, nieczytelny albo dowiązanie pomija, a awaria katalogu wygląda dla niego jak brak próśb.
Dzięki temu zepsuta albo przejęta konsola nie zatrzyma kroku bota ani strażnika.
"""

from __future__ import annotations

import contextlib
import os
import re
import stat
from datetime import datetime, timedelta
from enum import StrEnum
from pathlib import Path

from pydantic import Field, ValidationError

from aurex_bots.control.request import ControlRequest
from aurex_bots.core.models import DomainModel
from aurex_bots.core.types import Identifier, UtcDatetime

_MAX_BYTES = 4096
_MAX_FILES = 200
_KEEP_FOR = timedelta(days=30)
_NAME = re.compile(r"[0-9]{20}-[a-z0-9][a-z0-9_.\-]{0,90}\.json")


class ResultStatus(StrEnum):
    #: Program ją widzi i pracuje.
    ACCEPTED = "accepted"
    DONE = "done"
    REFUSED = "refused"


class RequestResult(DomainModel):
    request_id: Identifier
    #: Kto odpowiada: ``bot``, ``watchdog`` albo ``lab``.
    source: Identifier
    status: ResultStatus
    message: str = Field(min_length=1, max_length=1000)
    at: UtcDatetime

    @property
    def is_final(self) -> bool:
        return self.status is not ResultStatus.ACCEPTED


def write_atomic(path: Path, content: bytes) -> None:
    """Czytający widzi albo stary plik, albo cały nowy."""
    path.parent.mkdir(parents=True, exist_ok=True)
    draft = path.with_name(f".{path.name}.{os.getpid()}")
    try:
        with draft.open("wb") as out:
            out.write(content)
            out.flush()
            os.fsync(out.fileno())
        draft.replace(path)
    except BaseException:
        with contextlib.suppress(OSError):
            draft.unlink()
        raise


def read_small(path: Path, limit: int) -> bytes | None:
    """``None``, gdy pliku nie ma, nie jest zwykłym plikiem, jest za duży albo nieczytelny."""
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            return None
        content = b""
        while len(content) <= limit and (part := os.read(descriptor, limit + 1 - len(content))):
            content += part
    except OSError:
        return None
    finally:
        os.close(descriptor)
    return content if len(content) <= limit else None


class _Box:
    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def _write(self, at: datetime, name: str, model: DomainModel) -> None:
        self._prune(at)
        content = model.model_dump_json().encode()
        write_atomic(self.directory / f"{at:%Y%m%d%H%M%S%f}-{name}.json", content)

    def _names(self) -> list[str]:
        """Najnowsze pliki, od najstarszego z nich."""
        try:
            with os.scandir(self.directory) as entries:
                names = [e.name for e in entries if _NAME.fullmatch(e.name)]
        except OSError:
            return []
        return sorted(names)[-_MAX_FILES:]

    def _prune(self, now: datetime) -> None:
        """Robi miejsce na następny wpis, więc wyłącznik nigdy nie odbije się od limitu."""
        names = self._names()
        oldest = f"{now - _KEEP_FOR:%Y%m%d%H%M%S%f}"
        surplus = names[: max(0, len(names) - _MAX_FILES + 1)]
        for name in {*surplus, *(n for n in names if n < oldest)}:
            with contextlib.suppress(OSError):
                (self.directory / name).unlink()


class RequestBox(_Box):
    """Pisze konsola, czytają bot, strażnik i program badań."""

    def send(self, request: ControlRequest) -> None:
        self._write(request.issued_at, request.request_id, request)

    def waiting(self, target: str) -> list[ControlRequest]:
        """Wszystkie czytelne prośby do ``target``, od najstarszej, także przeterminowane."""
        found = []
        for name in self._names():
            content = read_small(self.directory / name, _MAX_BYTES)
            if content is None:
                continue
            try:
                request = ControlRequest.model_validate_json(content)
            except ValidationError:
                continue
            if request.target == target:
                found.append(request)
        return found


class ResultBox(_Box):
    """Piszą programy, czyta konsola."""

    def answer(self, result: RequestResult) -> None:
        self._write(result.at, f"{result.source}-{result.request_id}", result)

    def has_final(self, source: str, request_id: str) -> bool:
        """Czy program odpowiedział już ostatecznie, także przed swoim restartem."""
        return any(
            r.is_final and (r.source, r.request_id) == (source, request_id) for r in self.results()
        )

    def results(self) -> list[RequestResult]:
        found = []
        for name in self._names():
            content = read_small(self.directory / name, _MAX_BYTES)
            if content is None:
                continue
            with contextlib.suppress(ValidationError):
                found.append(RequestResult.model_validate_json(content))
        return found


__all__ = [
    "RequestBox",
    "RequestResult",
    "ResultBox",
    "ResultStatus",
    "read_small",
    "write_atomic",
]
