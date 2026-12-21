"""Parsery odpowiedzi publicznego REST API Krakena na modele ``core``.

Funkcje są czyste: dostają już zdekodowany JSON (liczby jako ``Decimal``, patrz
:func:`decode_json`) i nie wykonują żadnego I/O, więc testuje się je na nagraniach.
Kształt odpowiedzi według https://docs.kraken.com/api/docs/rest-api/ (stan na 12.2026).
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from aurex_bots.core import (
    Candle,
    FeeSchedule,
    FeeTier,
    Instrument,
    InstrumentStatus,
    InstrumentType,
    OrderSide,
    PublicTrade,
    Quote,
    to_decimal,
)
from aurex_bots.core.money import ceil_to_step
from aurex_bots.integration.kraken.errors import KrakenApiError, KrakenParseError
from aurex_bots.integration.kraken.symbols import (
    VENUE,
    instrument_id_for,
    normalize_asset,
    ws_symbol_from_wsname,
)

_PERCENT = Decimal(100)
_MICROS = Decimal(1_000_000)
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)

#: Interwały świec obsługiwane przez Krakena (minuty).
OHLC_INTERVALS = (1, 5, 15, 30, 60, 240, 1440, 10080, 21600)


def decode_json(text: str | bytes) -> Any:
    """Dekoduje JSON z liczbami ułamkowymi jako ``Decimal`` (nigdy ``float``)."""
    return json.loads(text, parse_float=Decimal)


def unwrap(payload: Any) -> Any:
    """Zwraca ``result`` albo rzuca :class:`KrakenApiError`, gdy lista ``error`` nie jest pusta."""
    if not isinstance(payload, Mapping):
        msg = "Odpowiedź Krakena nie jest obiektem JSON"
        raise KrakenParseError(msg)
    errors = payload.get("error") or []
    if errors:
        raise KrakenApiError(list(errors))
    if "result" not in payload:
        msg = "Odpowiedź Krakena nie ma pola result"
        raise KrakenParseError(msg)
    return payload["result"]


def epoch_to_utc(value: Any) -> datetime:
    """Sekundy od epoki (int, Decimal albo tekst) → ``datetime`` w UTC, z mikrosekundami."""
    seconds = to_decimal(value)
    micros = int((seconds * _MICROS).to_integral_value(rounding="ROUND_FLOOR"))
    return _EPOCH + timedelta(microseconds=micros)


def _d(value: Any) -> Decimal:
    return to_decimal(str(value)) if isinstance(value, int) else to_decimal(value)


def _single_series(result: Mapping[str, Any]) -> tuple[str, list[Any]]:
    series = [(k, v) for k, v in result.items() if k != "last"]
    if len(series) != 1 or not isinstance(series[0][1], list):
        msg = f"Oczekiwano jednej serii danych, są klucze: {sorted(result)}"
        raise KrakenParseError(msg)
    return series[0][0], series[0][1]


# --- AssetPairs ----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class KrakenPair:
    """Para z AssetPairs: nasz ``Instrument`` plus nazwy i opłaty Krakena."""

    rest_name: str
    altname: str
    ws_symbol: str
    instrument: Instrument
    fees: FeeSchedule
    raw_status: str


_STATUS = {"online": InstrumentStatus.ACTIVE, "delisted": InstrumentStatus.DELISTED}


def _fee_schedule(info: Mapping[str, Any]) -> FeeSchedule:
    taker = [(_d(v), _d(r) / _PERCENT) for v, r in info.get("fees") or []]
    maker = [(_d(v), _d(r) / _PERCENT) for v, r in info.get("fees_maker") or []] or taker
    if not taker:
        msg = f"Para {info.get('altname')} nie ma harmonogramu opłat"
        raise KrakenParseError(msg)

    def rate_at(table: list[tuple[Decimal, Decimal]], volume: Decimal) -> Decimal:
        return [rate for vol, rate in table if vol <= volume][-1]

    volumes = sorted({v for v, _ in taker} | {v for v, _ in maker})
    tiers = tuple(
        FeeTier(min_volume=v, taker_rate=rate_at(taker, v), maker_rate=rate_at(maker, v))
        for v in volumes
    )
    currency = normalize_asset(str(info.get("fee_volume_currency", "USD")).removeprefix("Z"))
    return FeeSchedule(volume_currency=currency, tiers=tiers)


def parse_asset_pair(rest_name: str, info: Mapping[str, Any]) -> KrakenPair:
    """Jedna para z AssetPairs → :class:`KrakenPair`."""
    try:
        ws_symbol = ws_symbol_from_wsname(str(info["wsname"]))
        base, quote = ws_symbol.split("/")
        size_increment = Decimal(1).scaleb(-int(info["lot_decimals"]))
        tick = info.get("tick_size")
        price_increment = (
            _d(tick) if tick is not None else Decimal(1).scaleb(-int(info["pair_decimals"]))
        )
        fees = _fee_schedule(info)
        raw_status = str(info.get("status", "online"))
        instrument = Instrument(
            instrument_id=instrument_id_for(ws_symbol),
            venue=VENUE,
            symbol=ws_symbol,
            type=InstrumentType.SPOT,
            base_currency=base,
            quote_currency=quote,
            price_increment=price_increment,
            size_increment=size_increment,
            min_quantity=ceil_to_step(_d(info["ordermin"]), size_increment),
            min_notional=_d(info.get("costmin", 0)),
            taker_fee_rate=fees.tiers[0].taker_rate,
            status=_STATUS.get(raw_status, InstrumentStatus.HALTED),
        )
    except (KeyError, TypeError, ValueError) as exc:
        msg = f"Nie da się sparsować pary {rest_name}: {exc}"
        raise KrakenParseError(msg) from exc
    return KrakenPair(
        rest_name=rest_name,
        altname=str(info["altname"]),
        ws_symbol=ws_symbol,
        instrument=instrument,
        fees=fees,
        raw_status=raw_status,
    )


def parse_asset_pairs(result: Mapping[str, Any]) -> list[KrakenPair]:
    """Wszystkie pary z ``wsname`` (pary dark pool ``*.d`` nie mają go i są pomijane)."""
    return [
        parse_asset_pair(name, info)
        for name, info in sorted(result.items())
        if isinstance(info, Mapping) and info.get("wsname")
    ]


# --- OHLC ----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class OhlcPage:
    """Zamknięte świece, świeca w toku i kursor ``last`` do kolejnego zapytania."""

    candles: tuple[Candle, ...]
    partial: Candle | None
    last: int


def _ohlc_row(row: Sequence[Any], instrument_id: str, interval_s: int) -> Candle:
    if len(row) < 8:
        msg = f"Wiersz OHLC ma {len(row)} pól zamiast 8"
        raise KrakenParseError(msg)
    vwap = _d(row[5])
    return Candle(
        instrument_id=instrument_id,
        interval=interval_s,
        start=epoch_to_utc(row[0]),
        open=_d(row[1]),
        high=_d(row[2]),
        low=_d(row[3]),
        close=_d(row[4]),
        vwap=vwap if vwap > 0 else None,
        volume=_d(row[6]),
        trades=int(row[7]),
    )


def parse_ohlc(result: Mapping[str, Any], instrument_id: str, interval_minutes: int) -> OhlcPage:
    """Ostatni wiersz to świeca w toku (Kraken wysyła ją zawsze), więc trafia do ``partial``."""
    if interval_minutes not in OHLC_INTERVALS:
        msg = f"Kraken nie obsługuje interwału {interval_minutes} min"
        raise ValueError(msg)
    _, rows = _single_series(result)
    candles = [_ohlc_row(row, instrument_id, interval_minutes * 60) for row in rows]
    partial = candles.pop() if candles else None
    return OhlcPage(candles=tuple(candles), partial=partial, last=int(result.get("last", 0)))


# --- Trades --------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TradesPage:
    """Transakcje i kursor ``last`` (nanosekundy jako tekst) do kolejnej strony."""

    trades: tuple[PublicTrade, ...]
    last: str


_SIDES = {"b": OrderSide.BUY, "s": OrderSide.SELL}


def _trade_row(row: Sequence[Any], instrument_id: str) -> PublicTrade:
    if len(row) < 7:
        msg = f"Wiersz transakcji ma {len(row)} pól; brak trade_id (stary format?)"
        raise KrakenParseError(msg)
    try:
        side = _SIDES[str(row[3])]
    except KeyError as exc:
        msg = f"Nieznana strona transakcji {row[3]!r}"
        raise KrakenParseError(msg) from exc
    return PublicTrade(
        instrument_id=instrument_id,
        trade_id=int(row[6]),
        price=_d(row[0]),
        quantity=_d(row[1]),
        side=side,
        ts=epoch_to_utc(row[2]),
    )


def parse_trades(result: Mapping[str, Any], instrument_id: str) -> TradesPage:
    _, rows = _single_series(result)
    trades = tuple(_trade_row(row, instrument_id) for row in rows)
    return TradesPage(trades=trades, last=str(result.get("last", "")))


# --- Ticker --------------------------------------------------------------------


def parse_ticker(result: Mapping[str, Any], instrument_id: str, *, received_at: datetime) -> Quote:
    """Najlepsze kwotowanie z Ticker: ``a``/``b`` = [cena, wolumen całych lotów, wolumen lotu]."""
    _, info = next(iter(result.items()), (None, None))
    if not isinstance(info, Mapping) or len(result) != 1:
        msg = "Odpowiedź Ticker powinna zawierać dokładnie jedną parę"
        raise KrakenParseError(msg)
    try:
        ask, bid = info["a"], info["b"]
        return Quote(
            instrument_id=instrument_id,
            bid=_d(bid[0]),
            bid_size=_d(bid[2]),
            ask=_d(ask[0]),
            ask_size=_d(ask[2]),
            received_at=received_at,
        )
    except (KeyError, IndexError) as exc:
        msg = f"Niekompletna odpowiedź Ticker: {exc}"
        raise KrakenParseError(msg) from exc


__all__ = [
    "OHLC_INTERVALS",
    "KrakenPair",
    "OhlcPage",
    "TradesPage",
    "decode_json",
    "epoch_to_utc",
    "parse_asset_pair",
    "parse_asset_pairs",
    "parse_ohlc",
    "parse_ticker",
    "parse_trades",
    "unwrap",
]
