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
from aurex_bots.integration.kraken.errors import KrakenParseError
from aurex_bots.integration.kraken.http import KrakenHttp
from aurex_bots.integration.kraken.parsers import (
    KrakenPair,
    OhlcPage,
    TradesPage,
    epoch_to_utc,
    parse_altnames,
    parse_asset_pairs,
    parse_ohlc,
    parse_ticker,
    parse_trades,
    unwrap,
)

REST_URL = "https://api.kraken.com"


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
        self._http = KrakenHttp(
            base_url=base_url,
            transport=transport,
            min_interval_s=min_interval_s,
            max_retries=max_retries,
            backoff_s=backoff_s,
            timeout_s=timeout_s,
            sleep=sleep,
            monotonic=monotonic,
        )
        self._clock = clock or SystemClock()
        self._altnames: dict[str, str] = {}

    # --- cykl życia -------------------------------------------------------------

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def public(self, endpoint: str, params: Mapping[str, str | int] | None = None) -> Any:
        """GET ``/0/public/<endpoint>`` z ponowieniami; zwraca pole ``result``."""
        return self._http.get(f"/0/public/{endpoint}", params, name=endpoint, unwrap=unwrap)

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
