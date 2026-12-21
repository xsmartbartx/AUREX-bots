"""Wznawialne uzupełnianie historii z publicznych transakcji giełdy.

Pliki OHLCVT kończą się na ostatnim pełnym kwartale. Okres od tego dnia do dziś
uzupełniamy transakcjami (Kraken: do 1000 na zapytanie) i składamy z nich świece.
Kursor jest zapisywany razem z każdą stroną, więc przerwane zadanie rusza od miejsca,
w którym stanęło.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol

from aurex_bots.core import Clock, PublicTrade, ensure_utc
from aurex_bots.market_data.store import MarketStore

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


class TradePage(Protocol):
    @property
    def trades(self) -> Sequence[PublicTrade]: ...

    @property
    def last(self) -> str: ...


class TradeSource(Protocol):
    """Źródło stron transakcji, np. ``KrakenRestClient.trades``."""

    def trades(
        self, instrument_id: str, since: str | None = None, count: int = 1000
    ) -> TradePage: ...


def to_nanos(ts: datetime) -> str:
    delta = ensure_utc(ts) - _EPOCH
    micros = (delta.days * 86_400 + delta.seconds) * 1_000_000 + delta.microseconds
    return str(micros * 1000)


@dataclass(frozen=True, slots=True)
class BackfillResult:
    pages: int
    trades_saved: int
    last_trade_at: datetime | None
    cursor: str
    finished: bool
    #: Do tej chwili transakcje są kompletne, więc tylko do niej wolno budować świece.
    complete_until: datetime


def backfill_trades(
    source: TradeSource,
    store: MarketStore,
    instrument_id: str,
    *,
    since: datetime,
    until: datetime,
    clock: Clock,
    max_pages: int | None = None,
    on_page: Callable[[int, datetime | None], None] | None = None,
) -> BackfillResult:
    """Pobiera transakcje od ``since`` (albo od zapisanego kursora) do ``until``."""
    job = f"trades:{instrument_id}"
    cursor = store.get_checkpoint(job) or to_nanos(since)
    pages = saved = 0
    last_at: datetime | None = None
    finished = False
    while max_pages is None or pages < max_pages:
        page = source.trades(instrument_id, since=cursor)
        trades = list(page.trades)
        saved += store.save_trades_page(trades, job=job, cursor=page.last, at=clock.now())
        pages += 1
        if trades:
            last_at = trades[-1].ts
        if on_page is not None:
            on_page(pages, last_at)
        caught_up = not trades or page.last == cursor
        cursor = page.last
        if caught_up or (last_at is not None and last_at >= until):
            finished = True
            break
    complete_until = until if finished else (last_at or since)
    return BackfillResult(pages, saved, last_at, cursor, finished, complete_until)


__all__ = ["BackfillResult", "TradePage", "TradeSource", "backfill_trades", "to_nanos"]
