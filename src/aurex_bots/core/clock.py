"""Czas w systemie: wyłącznie UTC i wyłącznie przez wstrzykiwany zegar.

Kod domeny nigdy nie woła ``datetime.now()`` bezpośrednio. Dzięki temu ten sam kod
działa w backteście (zegar symulowany), w paper tradingu i na żywo.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Protocol

from aurex_bots.core.errors import TimezoneError


def ensure_utc(value: datetime) -> datetime:
    """Zwraca ten sam moment w UTC; odrzuca czas bez strefy."""
    if value.tzinfo is None or value.utcoffset() is None:
        msg = f"Znacznik czasu bez strefy czasowej: {value!r}"
        raise TimezoneError(msg)
    return value.astimezone(UTC)


class Clock(Protocol):
    """Źródło bieżącego czasu."""

    def now(self) -> datetime:
        """Bieżący czas w UTC."""
        ...


class SystemClock:
    """Zegar systemowy (paper, live). Synchronizację zapewnia chrony na serwerze."""

    def now(self) -> datetime:
        return datetime.now(UTC)


class FixedClock:
    """Zegar ręczny do testów i backtestu."""

    def __init__(self, start: datetime) -> None:
        self._now = ensure_utc(start)

    def now(self) -> datetime:
        return self._now

    def advance(self, delta: timedelta) -> datetime:
        if delta < timedelta(0):
            msg = "Zegar nie może cofać się w czasie"
            raise ValueError(msg)
        self._now = self._now + delta
        return self._now

    def set(self, value: datetime) -> None:
        value = ensure_utc(value)
        if value < self._now:
            msg = "Zegar nie może cofać się w czasie"
            raise ValueError(msg)
        self._now = value
