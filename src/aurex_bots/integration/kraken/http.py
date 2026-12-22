"""Wspólny transport publicznych API Krakena: limit zapytań, ponowienia, JSON."""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from typing import Any

import httpx

from aurex_bots.integration.kraken.errors import (
    KrakenApiError,
    KrakenParseError,
    KrakenTransportError,
)
from aurex_bots.integration.kraken.parsers import decode_json
from aurex_bots.platform.logging import get_logger

# Nazwa ogólna: nie zdradzamy giełdzie projektu ani właściciela.
_USER_AGENT = "market-data-client/0.1"
_RETRY_STATUS = {429, 500, 502, 503, 504, 520, 522, 524}

_log = get_logger("integration.kraken.http")


class KrakenHttp:
    """GET z odstępem między zapytaniami i ponowieniami z rosnącym odczekaniem."""

    def __init__(
        self,
        *,
        base_url: str,
        transport: httpx.BaseTransport | None = None,
        min_interval_s: float = 1.0,
        max_retries: int = 5,
        backoff_s: float = 2.0,
        timeout_s: float = 15.0,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._http = httpx.Client(
            base_url=base_url,
            transport=transport,
            timeout=timeout_s,
            headers={"User-Agent": _USER_AGENT},
        )
        self._min_interval = min_interval_s
        self._max_retries = max_retries
        self._backoff = backoff_s
        self._sleep = sleep
        self._monotonic = monotonic
        self._last_call: float | None = None

    def close(self) -> None:
        self._http.close()

    def _throttle(self) -> None:
        if self._last_call is not None:
            wait = self._min_interval - (self._monotonic() - self._last_call)
            if wait > 0:
                self._sleep(wait)
        self._last_call = self._monotonic()

    def get[T](
        self,
        path: str,
        params: Mapping[str, str | int] | None,
        *,
        name: str,
        unwrap: Callable[[Any], T],
    ) -> T:
        """Zwraca wynik ``unwrap`` na zdekodowanej odpowiedzi. ``name`` trafia do komunikatów."""
        attempt = 0
        while True:
            self._throttle()
            try:
                response = self._http.get(path, params=dict(params or {}))
                if response.status_code in _RETRY_STATUS:
                    raise KrakenTransportError(f"HTTP {response.status_code}")
                response.raise_for_status()
                return unwrap(decode_json(response.content))
            except KrakenApiError as exc:
                if not exc.retryable or attempt >= self._max_retries:
                    raise
                reason = str(exc)
            except (httpx.TransportError, KrakenTransportError) as exc:
                if attempt >= self._max_retries:
                    msg = f"{name}: brak odpowiedzi po {attempt + 1} próbach ({exc})"
                    raise KrakenTransportError(msg) from exc
                reason = type(exc).__name__ if isinstance(exc, httpx.TransportError) else str(exc)
            except httpx.HTTPStatusError as exc:
                msg = f"{name}: HTTP {exc.response.status_code}"
                raise KrakenTransportError(msg) from exc
            except ValueError as exc:
                msg = f"{name}: odpowiedź nie jest poprawnym JSON"
                raise KrakenParseError(msg) from exc
            attempt += 1
            delay = self._backoff * 2 ** (attempt - 1)
            _log.event("kraken.retry", endpoint=name, attempt=attempt, reason=reason)
            self._sleep(delay)


__all__ = ["KrakenHttp"]
