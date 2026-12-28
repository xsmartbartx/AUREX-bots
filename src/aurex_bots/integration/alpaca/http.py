"""Transport Alpaki: tylko adres paper i adres danych, limit zapytań, ponowienia.

Adresu konta na prawdziwe pieniądze ten kod nie zna i nie przyjmie go z konfiguracji. Przejście
na prawdziwe pieniądze wymaga zmiany kodu, przeglądu i zgody właściciela (ADR-B12).
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

import httpx
from pydantic import SecretStr

from aurex_bots.core import ConfigurationError
from aurex_bots.integration.alpaca.errors import (
    AlpacaApiError,
    AlpacaParseError,
    AlpacaTransportError,
)
from aurex_bots.platform.logging import get_logger
from aurex_bots.platform.secrets import read_secret, write_secrets

PAPER_URL = "https://paper-api.alpaca.markets"
DATA_URL = "https://data.alpaca.markets"
_ALLOWED_URLS = frozenset({PAPER_URL, DATA_URL})

# Nazwa ogólna: nie zdradzamy brokerowi projektu ani właściciela.
_USER_AGENT = "market-data-client/0.1"
_RATE_LIMITED = 429
_RETRY_STATUS = frozenset({500, 502, 503, 504})

Method = Literal["GET", "POST", "PATCH", "DELETE"]
Params = Mapping[str, str | int]

_log = get_logger("integration.alpaca.http")


@dataclass(frozen=True, slots=True)
class AlpacaKeys:
    """Klucze konta paper. ``SecretStr`` nie pokazuje wartości w logach ani w błędach."""

    key_id: SecretStr
    secret_key: SecretStr


_KEY_ID_FILE = "alpaca_key_id"
_SECRET_KEY_FILE = "alpaca_secret_key"  # noqa: S105 - nazwa pliku, nie klucz


def is_paper_key(key_id: SecretStr) -> bool:
    """Alpaca zaczyna klucze konta paper od PK, a konta na prawdziwe pieniądze od AK."""
    return key_id.get_secret_value().startswith("PK")


def save_keys(directory: Path, keys: AlpacaKeys) -> None:
    write_secrets(
        {directory / _KEY_ID_FILE: keys.key_id, directory / _SECRET_KEY_FILE: keys.secret_key}
    )


def read_keys(directory: Path) -> AlpacaKeys | None:
    """Klucze z plików ``alpaca_key_id`` i ``alpaca_secret_key``.

    ``None``, gdy nie ma żadnego z nich: wtedy nagłówki może dodawać serwer pośredniczący.
    """
    key_id = read_secret(directory, _KEY_ID_FILE)
    secret_key = read_secret(directory, _SECRET_KEY_FILE)
    if key_id is None and secret_key is None:
        return None
    if key_id is None or secret_key is None:
        msg = f"W katalogu {directory} jest tylko jeden z plików {_KEY_ID_FILE}, {_SECRET_KEY_FILE}"
        raise ConfigurationError(msg)
    if not is_paper_key(key_id):
        msg = f"Klucz w katalogu {directory} nie jest kluczem konta paper: nie zaczyna się od PK"
        raise ConfigurationError(msg)
    return AlpacaKeys(key_id, secret_key)


class AlpacaHttp:
    """Zapytania z odstępem i ponowieniami.

    Po błędzie sieci ponawiane są tylko odczyty. Zapytanie zmieniające stan mogło już zostać
    wykonane, więc o tym, co dalej, decyduje wywołujący na podstawie stanu konta. Odpowiedź
    429 oznacza, że Alpaca zapytania nie wykonała, dlatego ponawiane jest każde.
    """

    def __init__(
        self,
        *,
        base_url: str,
        keys: AlpacaKeys | None = None,
        transport: httpx.BaseTransport | None = None,
        min_interval_s: float = 0.32,
        max_retries: int = 5,
        backoff_s: float = 2.0,
        timeout_s: float = 30.0,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        if base_url not in _ALLOWED_URLS:
            msg = f"Adres {base_url} jest niedozwolony: bot działa tylko na koncie paper"
            raise ConfigurationError(msg)
        headers = {"User-Agent": _USER_AGENT}
        if keys is not None:
            headers["APCA-API-KEY-ID"] = keys.key_id.get_secret_value()
            headers["APCA-API-SECRET-KEY"] = keys.secret_key.get_secret_value()
        self.base_url = base_url
        self._http = httpx.Client(
            base_url=base_url, transport=transport, timeout=timeout_s, headers=headers
        )
        self._min_interval = min_interval_s
        self._max_retries = max_retries
        self._backoff = backoff_s
        self._sleep = sleep
        self._monotonic = monotonic
        self._last_call: float | None = None

    def hurry(self, *, timeout_s: float, max_retries: int) -> None:
        """Krótsze czekanie na odpowiedź, gdy wywołujący i tak wróci za chwilę."""
        self._http.timeout = httpx.Timeout(timeout_s)
        self._max_retries = min(self._max_retries, max_retries)

    def close(self) -> None:
        self._http.close()

    def _throttle(self) -> None:
        if self._last_call is not None:
            wait = self._min_interval - (self._monotonic() - self._last_call)
            if wait > 0:
                self._sleep(wait)
        self._last_call = self._monotonic()

    def request(
        self,
        method: Method,
        path: str,
        *,
        name: str,
        params: Params | None = None,
        body: Mapping[str, Any] | None = None,
        exact: bool = True,
    ) -> Any:
        """Zdekodowana odpowiedź albo ``None``, gdy jest pusta. ``name`` trafia do komunikatów.

        ``exact`` zamienia ułamki na ``Decimal``; hurtowe pobieranie świec go wyłącza.
        """
        attempt = 0
        while True:
            self._throttle()
            try:
                response = self._http.request(
                    method,
                    path,
                    params=dict(params or {}),
                    json=dict(body) if body is not None else None,
                )
            except httpx.TransportError as exc:
                reason = type(exc).__name__
                retryable = method == "GET"
            else:
                if response.is_success:
                    return _decode(response, name, exact=exact)
                status = response.status_code
                reason = f"HTTP {status}"
                retryable = status == _RATE_LIMITED or (method == "GET" and status in _RETRY_STATUS)
                if not retryable and status < 500:
                    raise _api_error(response, name)
            if not retryable or attempt >= self._max_retries:
                msg = f"{name}: brak pewnej odpowiedzi po {attempt + 1} próbach ({reason})"
                raise AlpacaTransportError(msg)
            attempt += 1
            _log.event("alpaca.retry", endpoint=name, attempt=attempt, reason=reason)
            self._sleep(self._backoff * 2 ** (attempt - 1))


def _decode(response: httpx.Response, name: str, *, exact: bool) -> Any:
    if not response.content:
        return None
    try:
        return json.loads(response.content, parse_float=Decimal if exact else None)
    except ValueError as exc:
        msg = f"{name}: odpowiedź nie jest poprawnym JSON"
        raise AlpacaParseError(msg) from exc


def _api_error(response: httpx.Response, name: str) -> AlpacaApiError:
    try:
        payload = response.json()
    except ValueError:
        payload = None
    if not isinstance(payload, Mapping):
        return AlpacaApiError(name, response.status_code, None, "")
    code = payload.get("code")
    return AlpacaApiError(
        name,
        response.status_code,
        code if isinstance(code, int) else None,
        str(payload.get("message", ""))[:500],
    )


__all__ = ["DATA_URL", "PAPER_URL", "AlpacaHttp", "AlpacaKeys", "read_keys", "save_keys"]
