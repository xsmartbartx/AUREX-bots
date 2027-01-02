"""Świece: domykanie z WebSocket, agregacja transakcji, zmiana interwału i luki.

Konwencja Krakena: interwał bez transakcji nie ma świecy (pliki OHLCVT go pomijają).
Brak świecy nie zawsze oznacza więc brak danych; raport jakości rozróżnia to po
długości luki.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from aurex_bots.core import Candle, PublicTrade

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


def align(ts: datetime, interval_s: int) -> datetime:
    """Początek interwału zawierającego ``ts`` (wyrównanie od epoki UNIX)."""
    seconds = int((ts - _EPOCH).total_seconds() // interval_s) * interval_s
    return _EPOCH + timedelta(seconds=seconds)


# --- domykanie świec z kanału ohlc ----------------------------------------------------


class CandleCloser:
    """Z wielokrotnych aktualizacji świecy w toku robi świece zamknięte.

    Świeca jest zamknięta, gdy przyjdzie aktualizacja z późniejszym ``start`` albo gdy
    minie ``end + grace`` (:meth:`flush_due`). Aktualizacje już zamkniętej świecy są
    liczone w ``late_updates`` i pomijane; świece z REST uzupełnią ewentualną różnicę.
    """

    def __init__(self, grace: timedelta = timedelta(seconds=5)) -> None:
        self._grace = grace
        self._open: dict[tuple[str, int], Candle] = {}
        self._closed_until: dict[tuple[str, int], datetime] = {}
        self.late_updates = 0

    def update(self, candle: Candle) -> list[Candle]:
        key = (candle.instrument_id, candle.interval)
        closed_until = self._closed_until.get(key)
        if closed_until is not None and candle.start < closed_until:
            self.late_updates += 1
            return []
        current = self._open.get(key)
        if current is None or candle.start == current.start:
            self._open[key] = candle
            return []
        if candle.start < current.start:
            self.late_updates += 1
            return []
        self._open[key] = candle
        self._closed_until[key] = candle.start
        return [current]

    def flush_due(self, now: datetime) -> list[Candle]:
        due = [c for c in self._open.values() if now >= c.end + self._grace]
        for candle in due:
            key = (candle.instrument_id, candle.interval)
            del self._open[key]
            self._closed_until[key] = candle.end
        return due


# --- transakcje → świece --------------------------------------------------------------


@dataclass(slots=True)
class _Bucket:
    start: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal
    notional: Decimal
    trades: int


class TradeAggregator:
    """Buduje świece z uporządkowanych transakcji jednego instrumentu."""

    def __init__(self, instrument_id: str, interval_s: int) -> None:
        if interval_s <= 0:
            msg = "Interwał musi być dodatni"
            raise ValueError(msg)
        self._instrument_id = instrument_id
        self._interval = interval_s
        self._bucket: _Bucket | None = None
        self._last_key: tuple[datetime, int] | None = None

    def add(self, trade: PublicTrade) -> list[Candle]:
        if trade.instrument_id != self._instrument_id:
            msg = f"Transakcja {trade.instrument_id} w agregatorze {self._instrument_id}"
            raise ValueError(msg)
        key = (trade.ts, trade.trade_id)
        if self._last_key is not None and key <= self._last_key:
            msg = f"Transakcje poza kolejnością: {trade.trade_id} po {self._last_key[1]}"
            raise ValueError(msg)
        self._last_key = key
        start = align(trade.ts, self._interval)
        closed: list[Candle] = []
        bucket = self._bucket
        if bucket is not None and bucket.start != start:
            closed.append(self._emit(bucket))
            bucket = None
        notional = trade.price * trade.quantity
        if bucket is None:
            self._bucket = _Bucket(
                start, trade.price, trade.price, trade.price, trade.price,
                trade.quantity, notional, 1,
            )  # fmt: skip
        else:
            bucket.high = max(bucket.high, trade.price)
            bucket.low = min(bucket.low, trade.price)
            bucket.close = trade.price
            bucket.volume += trade.quantity
            bucket.notional += notional
            bucket.trades += 1
        return closed

    def add_many(self, trades: Iterable[PublicTrade]) -> list[Candle]:
        return [candle for trade in trades for candle in self.add(trade)]

    def flush(self) -> Candle | None:
        """Bieżąca (być może niepełna) świeca; agregator zaczyna od nowa."""
        bucket, self._bucket = self._bucket, None
        return None if bucket is None else self._emit(bucket)

    def _emit(self, bucket: _Bucket) -> Candle:
        return Candle(
            instrument_id=self._instrument_id,
            interval=self._interval,
            start=bucket.start,
            open=bucket.open,
            high=bucket.high,
            low=bucket.low,
            close=bucket.close,
            volume=bucket.volume,
            vwap=bucket.notional / bucket.volume,
            trades=bucket.trades,
        )


# --- zmiana interwału -------------------------------------------------------------------


def resample(candles: Sequence[Candle], interval_s: int) -> list[Candle]:
    """Łączy świece w dłuższy interwał (np. 1 min → 1 h). Wejście posortowane po czasie."""
    if not candles:
        return []
    source = candles[0].interval
    instrument_id = candles[0].instrument_id
    if interval_s % source != 0:
        msg = f"Interwał {interval_s}s nie jest wielokrotnością {source}s"
        raise ValueError(msg)
    groups: dict[datetime, list[Candle]] = {}
    previous: datetime | None = None
    for candle in candles:
        if candle.interval != source or candle.instrument_id != instrument_id:
            msg = "resample wymaga świec jednego instrumentu i jednego interwału"
            raise ValueError(msg)
        if previous is not None and candle.start <= previous:
            msg = "Świece muszą być posortowane rosnąco i bez duplikatów"
            raise ValueError(msg)
        previous = candle.start
        groups.setdefault(align(candle.start, interval_s), []).append(candle)
    return [_merge(instrument_id, interval_s, start, group) for start, group in groups.items()]


def _merge(instrument_id: str, interval_s: int, start: datetime, group: list[Candle]) -> Candle:
    volume = sum((c.volume for c in group), Decimal(0))
    vwap: Decimal | None = None
    if volume > 0 and all(c.vwap is not None or c.volume == 0 for c in group):
        vwap = sum((c.vwap * c.volume for c in group if c.vwap is not None), Decimal(0)) / volume
    return Candle(
        instrument_id=instrument_id,
        interval=interval_s,
        start=start,
        open=group[0].open,
        high=max(c.high for c in group),
        low=min(c.low for c in group),
        close=group[-1].close,
        volume=volume,
        vwap=vwap,
        trades=sum(c.trades for c in group),
    )


# --- luki -----------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Gap:
    """Brakujące świece od ``start`` (włącznie) do ``end`` (wyłącznie)."""

    start: datetime
    end: datetime
    missing: int


def find_gaps(
    starts: Iterable[datetime], interval_s: int, *, start: datetime, end: datetime
) -> list[Gap]:
    """Luki w zakresie ``[start, end)``; ``starts`` to posortowane początki świec."""
    step = timedelta(seconds=interval_s)
    expected = align(start, interval_s)
    if expected < start:
        expected += step
    gaps: list[Gap] = []
    for ts in starts:
        if ts < expected:
            continue
        if ts >= end:
            break
        if ts > expected:
            gaps.append(Gap(expected, ts, int((ts - expected) / step)))
        expected = ts + step
    if expected < end:
        missing = -(-int((end - expected).total_seconds()) // interval_s)
        gaps.append(Gap(expected, expected + missing * step, missing))
    return gaps


__all__ = [
    "CandleCloser",
    "Gap",
    "TradeAggregator",
    "align",
    "find_gaps",
    "resample",
]
