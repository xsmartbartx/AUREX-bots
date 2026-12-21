"""Klient publicznego REST API Krakena: limit zapytań, ponowienia i parsowanie.

Tylko endpointy publiczne (bez kluczy). Kraken prosi, by publiczne endpointy wołać
nie częściej niż raz na sekundę; przy ``EAPI:Rate limit exceeded`` czekamy dłużej.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any, Self

import httpx

from aurex_bots.core import Clock, FeeSchedule, Quote, SystemClock
from aurex_bots.integration.kraken.errors import (
    KrakenApiError,
    KrakenParseError,
    KrakenTransportError,
)
from aurex_bots.integration.kraken.parsers import (
    KrakenPair,
    OhlcPage,
    TradesPage,
    decode_json,
    epoch_to_utc,
    parse_altnames,
    parse_asset_pairs,
    parse_ohlc,
    parse_ticker,
    parse_trades,
    unwrap,
)
from aurex_bots.platform.logging import get_logger

REST_URL = "https://api.kraken.com"
# Nazwa ogólna: nie zdradzamy giełdzie projektu ani właściciela.
_USER_AGENT = "market-data-client/0.1"
_RETRY_STATUS = {429, 500, 502, 503, 504, 520, 522, 524}

_log = get_logger("integration.kraken.rest")


class KrakenRestClient:
    """Synchroniczny klient REST. Instrumenty podaje się jako ``BTC/USD.KRAKEN``.

    Kraken przyjmuje w parametrze ``pair`` nazwy alternatywne (``XBTUSD``), więc klient
    trzyma mapę instrument → ``altname`` pobieraną z AssetPairs przy pierwszym użyciu.
    """

    def __init__(
        self,
        *,
        base_url: str = REST_URL,
        transport: httpx.BaseTransport | None = None,
        clock: Clock | None = None,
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
        self._clock = clock or SystemClock()
        self._min_interval = min_interval_s
        self._max_retries = max_retries
        self._backoff = backoff_s
        self._sleep = sleep
        self._monotonic = monotonic
        self._last_call: float | None = None
        self._altnames: dict[str, str] = {}

    # --- cykl życia -------------------------------------------------------------

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    # --- niski poziom -------------------------------------------------------------

    def _throttle(self) -> None:
        if self._last_call is not None:
            wait = self._min_interval - (self._monotonic() - self._last_call)
            if wait > 0:
                self._sleep(wait)
        self._last_call = self._monotonic()

    def public(self, endpoint: str, params: Mapping[str, str | int] | None = None) -> Any:
        """GET ``/0/public/<endpoint>`` z ponowieniami; zwraca pole ``result``."""
        attempt = 0
        while True:
            self._throttle()
            try:
                response = self._http.get(f"/0/public/{endpoint}", params=dict(params or {}))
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
                    msg = f"{endpoint}: brak odpowiedzi po {attempt + 1} próbach ({exc})"
                    raise KrakenTransportError(msg) from exc
                reason = type(exc).__name__ if isinstance(exc, httpx.TransportError) else str(exc)
            except httpx.HTTPStatusError as exc:
                msg = f"{endpoint}: HTTP {exc.response.status_code}"
                raise KrakenTransportError(msg) from exc
            except ValueError as exc:
                msg = f"{endpoint}: odpowiedź nie jest poprawnym JSON"
                raise KrakenParseError(msg) from exc
            attempt += 1
            delay = self._backoff * 2 ** (attempt - 1)
            _log.event("kraken.retry", endpoint=endpoint, attempt=attempt, reason=reason)
            self._sleep(delay)

    # --- endpointy ----------------------------------------------------------------

    def server_time(self) -> datetime:
        return epoch_to_utc(self.public("Time")["unixtime"])

    def asset_pairs(self, pairs: list[str] | None = None, *, fees: FeeSchedule) -> list[KrakenPair]:
        """Pary spot z regułami handlu. ``pairs`` to nazwy Krakena (``XBTUSD``)."""
        params = {"pair": ",".join(pairs)} if pairs else None
        result = self.public("AssetPairs", params)
        self._altnames.update(parse_altnames(result))
        return parse_asset_pairs(result, fees=fees)

    def register_pair(self, instrument_id: str, altname: str) -> None:
        """Ręczne mapowanie instrumentu na nazwę REST (np. z zapisanej migawki AssetPairs)."""
        self._altnames[instrument_id] = altname

    def _pair(self, instrument_id: str) -> str:
        if instrument_id not in self._altnames:
            self._altnames.update(parse_altnames(self.public("AssetPairs")))
        try:
            return self._altnames[instrument_id]
        except KeyError as exc:
            msg = f"Kraken nie zna instrumentu {instrument_id}"
            raise KrakenParseError(msg) from exc

    def ohlc(self, instrument_id: str, interval_minutes: int, since: int | None = None) -> OhlcPage:
        """Do 720 ostatnich świec (starszych danych ten endpoint nie zwraca)."""
        params: dict[str, str | int] = {
            "pair": self._pair(instrument_id),
            "interval": interval_minutes,
        }
        if since is not None:
            params["since"] = since
        return parse_ohlc(self.public("OHLC", params), instrument_id, interval_minutes)

    def trades(self, instrument_id: str, since: str | None = None, count: int = 1000) -> TradesPage:
        """Do 1000 transakcji od kursora ``since`` (nanosekundy jako tekst)."""
        params: dict[str, str | int] = {"pair": self._pair(instrument_id), "count": count}
        if since is not None:
            params["since"] = since
        return parse_trades(self.public("Trades", params), instrument_id)

    def ticker(self, instrument_id: str) -> Quote:
        result = self.public("Ticker", {"pair": self._pair(instrument_id)})
        return parse_ticker(result, instrument_id, received_at=self._clock.now())


__all__ = ["REST_URL", "KrakenRestClient"]
