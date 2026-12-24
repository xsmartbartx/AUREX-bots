"""Publiczne dane perpetuali Krakena: lista kontraktów, finansowanie i świece.

Tylko odczyt i bez kluczy. Kształt odpowiedzi według https://docs.kraken.com/api-reference
(stan na 12.2026).
"""

from __future__ import annotations

import csv
import io
import time
import zipfile
from collections.abc import Callable, Iterator, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal, Self

import httpx

from aurex_bots.core import Candle, FundingRate, Instrument, InstrumentType, to_decimal
from aurex_bots.core.types import make_instrument_id
from aurex_bots.integration.kraken.errors import KrakenApiError, KrakenParseError
from aurex_bots.integration.kraken.http import KrakenHttp
from aurex_bots.integration.kraken.symbols import VENUE, normalize_asset

FUTURES_URL = "https://futures.kraken.com"
_HOUR = timedelta(hours=1)
#: ``mark`` to cena rozliczeniowa (bez obrotu), ``trade`` to zawarte transakcje.
CandleKind = Literal["mark", "trade"]
_INTERVALS = {3_600: "1h", 86_400: "1d"}
#: Od tej chwili stawka zmienia się co godzinę; wcześniej co cztery godziny.
#: https://support.mtf.kraken.com/hc/en-us/articles/7009378818333
_HOURLY_FUNDING_SINCE = datetime(2022, 9, 29, 12, tzinfo=UTC)
_OLD_FUNDING_HOURS = 4
#: Tyle świec prosimy naraz. Kraken nie podaje limitu; `more_candles` mówi, że go przekroczyliśmy.
_PAGE = 2000


def _object(payload: Any) -> Mapping[str, Any]:
    if not isinstance(payload, Mapping):
        msg = "Odpowiedź Kraken Futures nie jest obiektem JSON"
        raise KrakenParseError(msg)
    if payload.get("error") or payload.get("result", "success") != "success":
        raise KrakenApiError([str(payload.get("error") or payload.get("errors") or "nieznany")])
    return payload


def _rows(payload: Any, key: str) -> Sequence[Mapping[str, Any]]:
    rows = _object(payload).get(key)
    if not isinstance(rows, list):
        msg = f"Odpowiedź Kraken Futures nie ma listy {key}"
        raise KrakenParseError(msg)
    return rows


def parse_funding(payload: Any, instrument_id: str) -> list[FundingRate]:
    """Stawki rosnąco po czasie; ``timestamp`` to początek okresu, którego dotyczą."""
    try:
        rates = [
            FundingRate(
                instrument_id=instrument_id,
                start=datetime.fromisoformat(str(row["timestamp"])),
                rate=to_decimal(row["fundingRate"]),
                relative_rate=to_decimal(row["relativeFundingRate"]),
            )
            for row in _rows(payload, "rates")
        ]
    except (KeyError, TypeError, ValueError) as exc:
        msg = f"Nie da się odczytać stawek finansowania {instrument_id}: {exc}"
        raise KrakenParseError(msg) from exc
    return sorted(rates, key=lambda r: r.start)


def parse_funding_csv(text: str, instrument_id: str) -> list[FundingRate]:
    """Plik z archiwum Krakena: ``timestamp,tradeable,absolute_rate,relative_rate``, czas UTC.

    Stawka jest zawsze godzinowa, ale do 29.09.2022 obowiązywała przez cztery godziny, a archiwum
    ma dla nich jeden wiersz. Zwracamy po jednej stawce na godzinę. Brakujących później godzin nie
    uzupełniamy.
    """
    reader = csv.DictReader(io.StringIO(text))
    rates = []
    try:
        for row in reader:
            start = datetime.fromisoformat(row["timestamp"]).replace(tzinfo=UTC)
            hours = 1 if start >= _HOURLY_FUNDING_SINCE else _OLD_FUNDING_HOURS
            rates += [
                FundingRate(
                    instrument_id=instrument_id,
                    start=start + n * _HOUR,
                    rate=to_decimal(row["absolute_rate"]),
                    relative_rate=to_decimal(row["relative_rate"]),
                )
                for n in range(hours)
            ]
    except (KeyError, TypeError, ValueError) as exc:
        msg = f"Nie da się odczytać archiwum finansowania {instrument_id}: {exc}"
        raise KrakenParseError(msg) from exc
    return sorted(rates, key=lambda r: r.start)


def perpetual_id(symbol: str) -> str:
    """``PF_XBTUSD`` → ``BTC/USD-PERP.KRAKEN``."""
    base = symbol.removeprefix("PF_").removesuffix("USD")
    if symbol != f"PF_{base}USD" or not base:
        msg = f"{symbol} nie jest kontraktem perpetual do dolara"
        raise KrakenParseError(msg)
    return make_instrument_id(f"{normalize_asset(base)}/USD-PERP", VENUE)


def funding_archive_symbols(path: Path) -> list[str]:
    """Kontrakty ``PF_`` z archiwum. Są tam także wycofane, których nie ma już na liście giełdy."""
    try:
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
    except (OSError, zipfile.BadZipFile) as exc:
        msg = f"{path}: nie da się odczytać archiwum finansowania ({exc})"
        raise KrakenParseError(msg) from exc
    stems = (n.removeprefix("exports/").removesuffix(".csv") for n in names)
    return sorted(s for s in stems if s.startswith("PF_"))


def parse_futures_instruments(payload: Any, taker_fee_rate: Decimal) -> dict[str, Instrument]:
    """Reguły handlu notowanych dziś kontraktów ``PF_`` według naszej nazwy."""
    found = {}
    try:
        for row in _rows(payload, "instruments"):
            symbol = str(row["symbol"])
            if not symbol.startswith("PF_"):
                continue
            instrument_id = perpetual_id(symbol)
            step = Decimal(1).scaleb(-int(row["contractValueTradePrecision"]))
            name = instrument_id.removesuffix(f".{VENUE}")
            found[instrument_id] = Instrument(
                instrument_id=instrument_id,
                venue=VENUE,
                symbol=name,
                type=InstrumentType.PERPETUAL,
                base_currency=name.partition("/")[0],
                quote_currency="USD",
                price_increment=to_decimal(row["tickSize"]),
                size_increment=step,
                min_quantity=step,
                multiplier=to_decimal(row["contractSize"]),
                taker_fee_rate=taker_fee_rate,
            )
    except (KeyError, TypeError, ValueError) as exc:
        msg = f"Nie da się odczytać listy kontraktów: {exc}"
        raise KrakenParseError(msg) from exc
    return found


def read_funding_archive(path: Path, symbol: str, instrument_id: str) -> list[FundingRate]:
    """Stawki jednego kontraktu z ZIP-a ze strony Krakena, bez rozpakowywania na dysk."""
    try:
        with zipfile.ZipFile(path) as archive:
            text = archive.read(f"exports/{symbol}.csv").decode("utf-8")
    except (OSError, KeyError, UnicodeDecodeError, zipfile.BadZipFile) as exc:
        msg = f"{path}: brak czytelnego pliku exports/{symbol}.csv ({exc})"
        raise KrakenParseError(msg) from exc
    return parse_funding_csv(text, instrument_id)


def parse_futures_candles(payload: Any, instrument_id: str, interval_s: int) -> list[Candle]:
    try:
        return [
            Candle(
                instrument_id=instrument_id,
                interval=interval_s,
                start=datetime.fromtimestamp(int(row["time"]) // 1000, tz=UTC),
                open=row["open"],
                high=row["high"],
                low=row["low"],
                close=row["close"],
                volume=to_decimal(row.get("volume") or 0),
            )
            for row in _rows(payload, "candles")
        ]
    except (KeyError, TypeError, ValueError) as exc:
        msg = f"Nie da się odczytać świec {instrument_id}: {exc}"
        raise KrakenParseError(msg) from exc


class KrakenFuturesClient:
    """Symbole jak u Krakena (``PF_XBTUSD``), wynik z naszą nazwą instrumentu."""

    def __init__(
        self,
        *,
        base_url: str = FUTURES_URL,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        max_retries: int = 5,
    ) -> None:
        self._http = KrakenHttp(
            base_url=base_url,
            transport=transport,
            timeout_s=60.0,  # cała historia finansowania przychodzi w jednej odpowiedzi
            sleep=sleep,
            monotonic=monotonic,
            max_retries=max_retries,
        )

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def funding(self, symbol: str, instrument_id: str) -> list[FundingRate]:
        """Stawki z API: tylko ostatni rok. Starsze są w archiwum (`read_funding_archive`)."""
        return self._http.get(
            "/derivatives/api/v3/historical-funding-rates",
            {"symbol": symbol},
            name=f"finansowanie {symbol}",
            unwrap=lambda payload: parse_funding(payload, instrument_id),
        )

    def instruments(self) -> dict[str, Any]:
        """Dzisiejsza lista kontraktów, dokładnie jak u Krakena (do zapisania w pliku)."""
        return self._http.get(
            "/derivatives/api/v3/instruments",
            {},
            name="lista kontraktów",
            unwrap=lambda payload: dict(_object(payload)),
        )

    def candles(
        self,
        kind: CandleKind,
        symbol: str,
        instrument_id: str,
        interval_s: int,
        *,
        start: datetime,
        end: datetime,
    ) -> Iterator[list[Candle]]:
        """Świece z ``[start, end)``, strona po stronie. Kontrakty wycofane też są dostępne."""
        path = f"/api/charts/v1/{kind}/{symbol}/{_INTERVALS[interval_s]}"
        step = timedelta(seconds=interval_s)
        cursor = start
        while cursor < end:
            until = min(cursor + _PAGE * step, end)
            more, candles = self._page(path, instrument_id, step, cursor, until)
            page = [c for c in candles if cursor <= c.start < until]
            yield page
            if more and not page:
                msg = f"Świece {symbol}: Kraken zapowiada dalsze dane, ale strona jest pusta"
                raise KrakenParseError(msg)
            cursor = page[-1].end if more else until

    def _page(
        self, path: str, instrument_id: str, step: timedelta, start: datetime, end: datetime
    ) -> tuple[bool, list[Candle]]:
        def unwrap(payload: Any) -> tuple[bool, list[Candle]]:
            candles = parse_futures_candles(payload, instrument_id, int(step.total_seconds()))
            return bool(payload.get("more_candles")), candles

        return self._http.get(
            path,
            {"from": int(start.timestamp()), "to": int((end - step).timestamp())},
            name=f"świece {instrument_id}",
            unwrap=unwrap,
        )


__all__ = [
    "FUTURES_URL",
    "CandleKind",
    "KrakenFuturesClient",
    "funding_archive_symbols",
    "parse_funding",
    "parse_funding_csv",
    "parse_futures_candles",
    "parse_futures_instruments",
    "perpetual_id",
    "read_funding_archive",
]
