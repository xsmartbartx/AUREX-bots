"""Klient WebSocket v2 Krakena z automatycznym ponownym łączeniem.

Strumień zdarzeń zawiera też :class:`Connected` i :class:`Disconnected`, żeby monitor
świeżości danych wiedział, kiedy strumień jest zdrowy. Kraken wysyła ``heartbeat`` co
sekundę, więc brak jakiejkolwiek wiadomości przez ``idle_timeout_s`` traktujemy jak
zerwane połączenie.
"""

from __future__ import annotations

import asyncio
import random
from collections.abc import AsyncGenerator, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidURI

from aurex_bots.core import Clock, SystemClock
from aurex_bots.integration.kraken.errors import KrakenParseError, KrakenTransportError
from aurex_bots.integration.kraken.ws_messages import (
    WS_URL,
    Subscription,
    WsEvent,
    parse_ws_message,
)
from aurex_bots.platform.logging import get_logger

_log = get_logger("integration.kraken.ws")

#: Powyżej tego wykładnika opóźnienie i tak przekracza każdy rozsądny limit, a bardzo
#: długa przerwa w sieci skończyłaby się ``OverflowError``.
_MAX_BACKOFF_EXPONENT = 30


@dataclass(frozen=True, slots=True)
class Connected:
    url: str
    at: datetime


@dataclass(frozen=True, slots=True)
class Disconnected:
    reason: str
    at: datetime
    attempt: int


StreamEvent = WsEvent | Connected | Disconnected


class KrakenWsClient:
    """``async for event in client.events(): ...``; przerwanie pętli zamyka połączenie."""

    def __init__(
        self,
        subscriptions: Sequence[Subscription],
        *,
        url: str = WS_URL,
        clock: Clock | None = None,
        idle_timeout_s: float = 10.0,
        open_timeout_s: float = 10.0,
        max_backoff_s: float = 30.0,
        max_reconnects: int | None = None,
        connect_fn: Callable[..., Any] = connect,
    ) -> None:
        if not subscriptions:
            msg = "Podaj co najmniej jedną subskrypcję"
            raise ValueError(msg)
        self._subscriptions = tuple(subscriptions)
        self._url = url
        self._clock = clock or SystemClock()
        self._idle_timeout = idle_timeout_s
        self._open_timeout = open_timeout_s
        self._max_backoff = max_backoff_s
        self._max_reconnects = max_reconnects
        self._connect = connect_fn
        self.parse_errors = 0

    def _backoff(self, attempt: int) -> float:
        base: float = min(self._max_backoff, 0.5 * 2 ** min(attempt - 1, _MAX_BACKOFF_EXPONENT))
        return base * (0.5 + random.random() / 2)  # noqa: S311 - jitter, nie kryptografia

    async def events(self) -> AsyncGenerator[StreamEvent]:
        attempt = 0
        while True:
            try:
                async with self._connect(
                    self._url, open_timeout=self._open_timeout, ping_interval=20
                ) as ws:
                    for req_id, sub in enumerate(self._subscriptions, start=1):
                        await ws.send(sub.message(req_id))
                    yield Connected(url=self._url, at=self._clock.now())
                    while True:
                        raw = await asyncio.wait_for(ws.recv(), timeout=self._idle_timeout)
                        try:
                            event = parse_ws_message(raw, received_at=self._clock.now())
                        except KrakenParseError as exc:
                            self.parse_errors += 1
                            _log.event("kraken.ws.parse_error", error=exc)
                            continue
                        # Licznik prób zerujemy dopiero po pierwszej poprawnej wiadomości,
                        # żeby serwer, który przyjmuje połączenie i milczy, nie dał pętli bez końca.
                        attempt = 0
                        yield event
            except (OSError, TimeoutError, ConnectionClosed, InvalidHandshake) as exc:
                attempt += 1
                reason = f"{type(exc).__name__}: {exc}"[:200]
                yield Disconnected(reason=reason, at=self._clock.now(), attempt=attempt)
                if self._max_reconnects is not None and attempt > self._max_reconnects:
                    msg = f"WebSocket: przekroczono {self._max_reconnects} prób połączenia"
                    raise KrakenTransportError(msg) from exc
                await asyncio.sleep(self._backoff(attempt))
            except InvalidURI as exc:
                msg = f"Niepoprawny adres WebSocket: {self._url}"
                raise KrakenTransportError(msg) from exc


__all__ = ["Connected", "Disconnected", "KrakenWsClient", "StreamEvent"]
