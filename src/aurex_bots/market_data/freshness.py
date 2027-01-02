"""Monitor świeżości danych: z ostatniego kwotowania robi ``MarketSnapshot`` dla risk.

Migawka jest „zdrowa” tylko wtedy, gdy strumień jest połączony, a ostatnie kwotowanie
nie jest starsze niż ``max_age``. Silnik ryzyka odrzuca zlecenia na niezdrowych danych.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from aurex_bots.core import Clock, MarketSnapshot, Quote


class FreshnessMonitor:
    def __init__(self, clock: Clock, *, max_age: timedelta = timedelta(seconds=5)) -> None:
        if max_age <= timedelta(0):
            msg = "max_age musi być dodatnie"
            raise ValueError(msg)
        self._clock = clock
        self._max_age = max_age
        self._quotes: dict[str, Quote] = {}
        self._connected = False
        self._last_message_at: datetime | None = None

    @property
    def connected(self) -> bool:
        return self._connected

    def on_connected(self) -> None:
        self._connected = True

    def on_disconnected(self) -> None:
        self._connected = False

    def on_message(self, received_at: datetime) -> None:
        """Każda wiadomość (także heartbeat) potwierdza, że połączenie żyje."""
        self._last_message_at = received_at

    def on_quote(self, quote: Quote) -> None:
        current = self._quotes.get(quote.instrument_id)
        if current is None or quote.received_at >= current.received_at:
            self._quotes[quote.instrument_id] = quote
        self.on_message(quote.received_at)

    def age(self, instrument_id: str) -> timedelta | None:
        quote = self._quotes.get(instrument_id)
        return None if quote is None else self._clock.now() - quote.received_at

    def is_fresh(self, instrument_id: str) -> bool:
        age = self.age(instrument_id)
        return self._connected and age is not None and age <= self._max_age

    def snapshot(self, instrument_id: str) -> MarketSnapshot | None:
        """Migawka dla silnika ryzyka albo ``None``, gdy nie było jeszcze kwotowania."""
        quote = self._quotes.get(instrument_id)
        if quote is None:
            return None
        return MarketSnapshot(
            instrument_id=instrument_id,
            bid=quote.bid,
            ask=quote.ask,
            ts=quote.received_at,
            stream_healthy=self.is_fresh(instrument_id),
        )

    def stale_instruments(self) -> list[str]:
        return sorted(i for i in self._quotes if not self.is_fresh(i))


__all__ = ["FreshnessMonitor"]
