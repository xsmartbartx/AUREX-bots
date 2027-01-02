"""Magazyn danych rynkowych w DuckDB: świece, transakcje, finansowanie i punkty kontrolne.

Jeden plik ``.duckdb`` na stację badawczą (ADR-B03). Kwoty jako ``DECIMAL(38,18)``,
czas jako ``TIMESTAMPTZ`` w sesji ustawionej na UTC. Zapisy hurtowo przez ``unnest``
list parametrów (``executemany`` w DuckDB jest o rzędy wielkości wolniejsze).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal, Self

import duckdb
from numpy.typing import NDArray

from aurex_bots.core import Candle, FundingRate, OrderSide, PublicTrade, ensure_utc
from aurex_bots.market_data.candles import align

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_NUM = "DECIMAL(38,18)"
# Iloczyn cena x ilość liczymy w mniejszej skali, żeby nie przekroczyć 38 cyfr.
_NUM_PRODUCT = "DECIMAL(38,12)"

Source = Literal[
    "kraken_ohlcvt",
    "kraken_rest",
    "kraken_ws",
    "kraken_futures_mark",
    "kraken_futures_trade",
    # ceny ze świec `mark`, obrót ze świec `trade`
    "kraken_futures",
    "trades",
    "resampled",
]

_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS candles (
    instrument_id VARCHAR NOT NULL,
    interval_s INTEGER NOT NULL,
    start TIMESTAMPTZ NOT NULL,
    open {_NUM} NOT NULL,
    high {_NUM} NOT NULL,
    low {_NUM} NOT NULL,
    close {_NUM} NOT NULL,
    volume {_NUM} NOT NULL,
    vwap {_NUM},
    trades BIGINT NOT NULL,
    source VARCHAR NOT NULL,
    PRIMARY KEY (instrument_id, interval_s, start)
);
CREATE TABLE IF NOT EXISTS trades (
    instrument_id VARCHAR NOT NULL,
    trade_id BIGINT NOT NULL,
    ts TIMESTAMPTZ NOT NULL,
    price {_NUM} NOT NULL,
    quantity {_NUM} NOT NULL,
    side VARCHAR NOT NULL,
    PRIMARY KEY (instrument_id, trade_id)
);
CREATE TABLE IF NOT EXISTS funding_rates (
    instrument_id VARCHAR NOT NULL,
    start TIMESTAMPTZ NOT NULL,
    rate {_NUM} NOT NULL,
    relative_rate {_NUM} NOT NULL,
    PRIMARY KEY (instrument_id, start)
);
CREATE TABLE IF NOT EXISTS checkpoints (
    job VARCHAR PRIMARY KEY,
    cursor VARCHAR NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL
);
ALTER TABLE checkpoints ADD COLUMN IF NOT EXISTS covered_from TIMESTAMPTZ;
CREATE TABLE IF NOT EXISTS import_log (
    imported_at TIMESTAMPTZ NOT NULL,
    source VARCHAR NOT NULL,
    file VARCHAR NOT NULL,
    instrument_id VARCHAR NOT NULL,
    interval_s INTEGER NOT NULL,
    rows_read BIGINT NOT NULL,
    rows_written BIGINT NOT NULL,
    rows_rejected BIGINT NOT NULL
);
"""

_CANDLE_COLUMNS = "instrument_id, interval_s, start, open, high, low, close, volume, vwap, trades"
_UPDATE_CANDLE = """DO UPDATE SET open = excluded.open, high = excluded.high, low = excluded.low,
    close = excluded.close, volume = excluded.volume, vwap = excluded.vwap,
    trades = excluded.trades, source = excluded.source"""

#: Wiersz CSV z błędnymi danymi: puste pole, niespójne OHLC, cena <= 0, ujemny wolumen, zły czas.
#: Puste pola sprawdzamy jawnie, bo porównanie z NULL nie jest ani prawdą, ani fałszem.
_INVALID_ROW = """(open IS NULL OR high IS NULL OR low IS NULL OR close IS NULL
    OR volume IS NULL OR trades IS NULL OR ts IS NULL
    OR low > least(open, close) OR high < greatest(open, close) OR low <= 0
    OR volume < 0 OR trades < 0 OR ts % {interval} <> 0)"""


@dataclass(frozen=True, slots=True)
class Checkpoint:
    """Miejsce wznowienia zadania i chwila, od której dane są kompletne."""

    cursor: str
    #: ``None`` w bazach sprzed zapisywania początku zakresu.
    covered_from: datetime | None


def _micros(ts: datetime) -> int:
    delta = ensure_utc(ts) - _EPOCH
    return (delta.days * 86_400 + delta.seconds) * 1_000_000 + delta.microseconds


def _sql_literal(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


@dataclass(frozen=True, slots=True)
class ImportResult:
    file: str
    instrument_id: str
    interval_s: int
    rows_read: int
    rows_written: int
    rows_rejected: int


class MarketStore:
    """Dostęp do bazy. ``path=":memory:"`` daje bazę tymczasową (testy)."""

    def __init__(self, path: str | Path = ":memory:") -> None:
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._con = duckdb.connect(str(path))
        self._con.execute("SET TimeZone = 'UTC'")
        self._con.execute(_SCHEMA)

    def close(self) -> None:
        self._con.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    @property
    def connection(self) -> duckdb.DuckDBPyConnection:
        """Surowe połączenie do analiz ad hoc (tylko odczyt w kodzie produkcyjnym)."""
        return self._con

    # --- świece -----------------------------------------------------------------

    def upsert_candles(
        self, candles: Sequence[Candle], *, source: Source, overwrite: bool = True
    ) -> int:
        """Zapisuje świece; przy ``overwrite=False`` istniejące świece zostają bez zmian."""
        if not candles:
            return 0
        columns: list[list[Any]] = [[] for _ in range(10)]
        for c in candles:
            values = (
                c.instrument_id,
                c.interval,
                _micros(c.start),
                str(c.open),
                str(c.high),
                str(c.low),
                str(c.close),
                str(c.volume),
                None if c.vwap is None else str(c.vwap),
                c.trades,
            )
            for column, value in zip(columns, values, strict=True):
                column.append(value)
        conflict = _UPDATE_CANDLE if overwrite else "DO NOTHING"
        before = self.count_candles()
        self._con.execute(
            f"""INSERT INTO candles
            SELECT unnest($1), unnest($2), make_timestamp(unnest($3))::TIMESTAMPTZ,
                unnest($4)::{_NUM}, unnest($5)::{_NUM}, unnest($6)::{_NUM}, unnest($7)::{_NUM},
                unnest($8)::{_NUM}, unnest($9)::{_NUM}, unnest($10), $11
            ON CONFLICT (instrument_id, interval_s, start) {conflict}""",
            [*columns, source],
        )
        return len(candles) if overwrite else self.count_candles() - before

    def count_candles(self, instrument_id: str | None = None, interval_s: int | None = None) -> int:
        row = self._con.execute(
            """SELECT count(*) FROM candles
            WHERE ($1::VARCHAR IS NULL OR instrument_id = $1)
              AND ($2::INTEGER IS NULL OR interval_s = $2)""",
            [instrument_id, interval_s],
        ).fetchone()
        return int(row[0]) if row else 0

    def candles(
        self,
        instrument_id: str,
        interval_s: int,
        *,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> list[Candle]:
        rows = self._con.execute(
            f"""SELECT {_CANDLE_COLUMNS} FROM candles
            WHERE instrument_id = $1 AND interval_s = $2
              AND ($3::TIMESTAMPTZ IS NULL OR start >= $3)
              AND ($4::TIMESTAMPTZ IS NULL OR start < $4)
            ORDER BY start""",
            [instrument_id, interval_s, start, end],
        ).fetchall()
        return [
            Candle(
                instrument_id=r[0],
                interval=r[1],
                start=r[2],
                open=r[3],
                high=r[4],
                low=r[5],
                close=r[6],
                volume=r[7],
                vwap=r[8],
                trades=r[9],
            )
            for r in rows
        ]

    def instruments(self, interval_s: int) -> list[str]:
        """Instrumenty, które mają jakiekolwiek świece o tym interwale."""
        rows = self._con.execute(
            "SELECT DISTINCT instrument_id FROM candles WHERE interval_s = $1 ORDER BY 1",
            [interval_s],
        ).fetchall()
        return [str(r[0]) for r in rows]

    def ohlc_columns(
        self, instrument_id: str, interval_s: int, *, end: datetime
    ) -> dict[str, NDArray[Any]]:
        """Kolumny ``start`` (sekundy od epoki) i OHLC jako tablice, do obliczeń na milionach świec.

        Ceny są tu typu ``float``; do księgowania służy :meth:`candles`.
        """
        columns: dict[str, NDArray[Any]] = self._con.execute(
            """SELECT epoch(start)::BIGINT AS start, open::DOUBLE AS open, high::DOUBLE AS high,
                low::DOUBLE AS low, close::DOUBLE AS close
            FROM candles WHERE instrument_id = $1 AND interval_s = $2 AND candles.start < $3
            ORDER BY candles.start""",
            [instrument_id, interval_s, end],
        ).fetchnumpy()
        return columns

    def candle_starts(
        self, instrument_id: str, interval_s: int, *, start: datetime, end: datetime
    ) -> list[datetime]:
        rows = self._con.execute(
            """SELECT start FROM candles
            WHERE instrument_id = $1 AND interval_s = $2 AND start >= $3 AND start < $4
            ORDER BY start""",
            [instrument_id, interval_s, start, end],
        ).fetchall()
        return [ensure_utc(r[0]) for r in rows]

    def candle_range(self, instrument_id: str, interval_s: int) -> tuple[datetime, datetime] | None:
        row = self._con.execute(
            """SELECT min(start), max(start) FROM candles
            WHERE instrument_id = $1 AND interval_s = $2""",
            [instrument_id, interval_s],
        ).fetchone()
        if not row or row[0] is None:
            return None
        return ensure_utc(row[0]), ensure_utc(row[1])

    # --- finansowanie perpetuali -----------------------------------------------------------

    def upsert_funding(self, rates: Sequence[FundingRate]) -> int:
        if not rates:
            return 0
        self._con.execute(
            f"""INSERT INTO funding_rates
            SELECT unnest($1), make_timestamp(unnest($2))::TIMESTAMPTZ,
                unnest($3)::{_NUM}, unnest($4)::{_NUM}
            ON CONFLICT (instrument_id, start) DO UPDATE SET rate = excluded.rate,
                relative_rate = excluded.relative_rate""",
            [
                [r.instrument_id for r in rates],
                [_micros(r.start) for r in rates],
                [f"{r.rate:f}" for r in rates],
                [f"{r.relative_rate:f}" for r in rates],
            ],
        )
        return len(rates)

    def funding_rates(self, instrument_id: str, *, end: datetime) -> list[FundingRate]:
        rows = self._con.execute(
            """SELECT start, rate, relative_rate FROM funding_rates
            WHERE instrument_id = $1 AND funding_rates.start < $2 ORDER BY funding_rates.start""",
            [instrument_id, end],
        ).fetchall()
        return [
            FundingRate(instrument_id=instrument_id, start=r[0], rate=r[1], relative_rate=r[2])
            for r in rows
        ]

    # --- import plików Kraken OHLCVT ------------------------------------------------

    def import_ohlcvt_csv(
        self,
        path: Path,
        instrument_id: str,
        interval_s: int,
        *,
        imported_at: datetime,
        label: str | None = None,
    ) -> ImportResult:
        """CSV Krakena bez nagłówka: timestamp, open, high, low, close, volume, trades.

        Błędne wiersze są odrzucane i liczone. Istniejące świece są nadpisywane, bo plik
        Krakena jest źródłem referencyjnym dla zamkniętych interwałów.
        """
        columns = (
            f"{{'ts': 'BIGINT', 'open': '{_NUM}', 'high': '{_NUM}', 'low': '{_NUM}', "
            f"'close': '{_NUM}', 'volume': '{_NUM}', 'trades': 'BIGINT'}}"
        )
        invalid = _INVALID_ROW.format(interval=int(interval_s))
        con = self._con
        con.execute("BEGIN TRANSACTION")
        try:
            con.execute(
                f"""CREATE OR REPLACE TEMP TABLE staging AS
                SELECT * FROM read_csv({_sql_literal(str(path))}, header = false,
                    columns = {columns}, auto_detect = false)"""
            )
            counts = con.execute(
                f"SELECT count(*), count(*) FILTER ({invalid}) FROM staging"
            ).fetchone()
            read, rejected = (int(counts[0]), int(counts[1])) if counts else (0, 0)
            con.execute(
                f"""INSERT INTO candles
                SELECT $1, $2, to_timestamp(ts), open, high, low, close, volume, NULL, trades,
                    'kraken_ohlcvt'
                FROM staging WHERE NOT {invalid}
                ON CONFLICT (instrument_id, interval_s, start) {_UPDATE_CANDLE}""",
                [instrument_id, interval_s],
            )
            con.execute(
                "INSERT INTO import_log VALUES ($1, 'kraken_ohlcvt', $2, $3, $4, $5, $6, $7)",
                [
                    imported_at,
                    label or path.name,
                    instrument_id,
                    interval_s,
                    read,
                    read - rejected,
                    rejected,
                ],
            )
            con.execute("DROP TABLE staging")
            con.execute("COMMIT")
        except Exception:
            con.execute("ROLLBACK")
            raise
        return ImportResult(
            label or path.name, instrument_id, interval_s, read, read - rejected, rejected
        )

    def rejected_rows(self, instrument_id: str, interval_s: int) -> int:
        row = self._con.execute(
            """SELECT coalesce(sum(rows_rejected), 0) FROM import_log
            WHERE instrument_id = $1 AND interval_s = $2""",
            [instrument_id, interval_s],
        ).fetchone()
        return int(row[0]) if row else 0

    # --- transakcje i punkty kontrolne -------------------------------------------------

    def save_trades_page(
        self,
        trades: Sequence[PublicTrade],
        *,
        job: str,
        cursor: str,
        at: datetime,
        covered_from: datetime,
    ) -> int:
        """Transakcje i nowy kursor w jednej transakcji bazy (wznawianie bez dziur).

        ``covered_from`` zapisuje się tylko przy pierwszej stronie zadania.
        """
        con = self._con
        con.execute("BEGIN TRANSACTION")
        try:
            inserted = self._insert_trades(trades)
            con.execute(
                """INSERT INTO checkpoints (job, cursor, updated_at, covered_from)
                VALUES ($1, $2, $3, $4)
                ON CONFLICT (job) DO UPDATE SET cursor = excluded.cursor,
                    updated_at = excluded.updated_at""",
                [job, cursor, at, covered_from],
            )
            con.execute("COMMIT")
        except Exception:
            con.execute("ROLLBACK")
            raise
        return inserted

    def _insert_trades(self, trades: Sequence[PublicTrade]) -> int:
        if not trades:
            return 0
        before = self.count_trades()
        self._con.execute(
            f"""INSERT INTO trades
            SELECT unnest($1), unnest($2), make_timestamp(unnest($3))::TIMESTAMPTZ,
                unnest($4)::{_NUM}, unnest($5)::{_NUM}, unnest($6)
            ON CONFLICT (instrument_id, trade_id) DO NOTHING""",
            [
                [t.instrument_id for t in trades],
                [t.trade_id for t in trades],
                [_micros(t.ts) for t in trades],
                [str(t.price) for t in trades],
                [str(t.quantity) for t in trades],
                [t.side.value for t in trades],
            ],
        )
        return self.count_trades() - before

    def count_trades(self, instrument_id: str | None = None) -> int:
        row = self._con.execute(
            "SELECT count(*) FROM trades WHERE ($1::VARCHAR IS NULL OR instrument_id = $1)",
            [instrument_id],
        ).fetchone()
        return int(row[0]) if row else 0

    def trades(self, instrument_id: str, *, start: datetime, end: datetime) -> list[PublicTrade]:
        rows = self._con.execute(
            """SELECT trade_id, ts, price, quantity, side FROM trades
            WHERE instrument_id = $1 AND ts >= $2 AND ts < $3 ORDER BY trade_id""",
            [instrument_id, start, end],
        ).fetchall()
        return [
            PublicTrade(
                instrument_id=instrument_id,
                trade_id=r[0],
                ts=r[1],
                price=r[2],
                quantity=r[3],
                side=OrderSide(r[4]),
            )
            for r in rows
        ]

    def get_checkpoint(self, job: str) -> Checkpoint | None:
        row = self._con.execute(
            "SELECT cursor, covered_from FROM checkpoints WHERE job = $1", [job]
        ).fetchone()
        if row is None:
            return None
        return Checkpoint(str(row[0]), None if row[1] is None else ensure_utc(row[1]))

    def clear_checkpoint(self, job: str) -> None:
        self._con.execute("DELETE FROM checkpoints WHERE job = $1", [job])

    def build_candles_from_trades(
        self, instrument_id: str, interval_s: int, *, start: datetime, end: datetime
    ) -> int:
        """Świece z transakcji dla pełnych interwałów w ``[start, end)``.

        Niepełne interwały na brzegach są pomijane, żeby urwane pobieranie nie zostawiło
        uciętej świecy. Świec z plików i REST nie nadpisuje. Kolejność wewnątrz interwału
        wyznacza ``trade_id`` (u Krakena rośnie z czasem).
        """
        first = align(start, interval_s)
        if first < start:
            first += timedelta(seconds=interval_s)
        last = align(end, interval_s)
        before = self.count_candles(instrument_id, interval_s)
        self._con.execute(
            f"""INSERT INTO candles
            SELECT instrument_id, $2,
                to_timestamp(CAST(floor(epoch(ts) / $2) AS BIGINT) * $2) AS bucket,
                arg_min(price, trade_id), max(price), min(price), arg_max(price, trade_id),
                sum(quantity),
                round(sum(price::{_NUM_PRODUCT} * quantity::{_NUM_PRODUCT})
                    / sum(quantity), 10)::{_NUM},
                count(*), 'trades'
            FROM trades
            WHERE instrument_id = $1 AND ts >= $3 AND ts < $4
            GROUP BY instrument_id, bucket
            HAVING sum(quantity) > 0
            ON CONFLICT (instrument_id, interval_s, start)
                {_UPDATE_CANDLE} WHERE candles.source = 'trades'""",
            [instrument_id, interval_s, first, last],
        )
        return self.count_candles(instrument_id, interval_s) - before

    # --- eksport ---------------------------------------------------------------------

    def export_parquet(self, instrument_id: str, interval_s: int, path: Path) -> int:
        path.parent.mkdir(parents=True, exist_ok=True)
        count = self.count_candles(instrument_id, interval_s)
        self._con.execute(
            f"""COPY (
                SELECT {_CANDLE_COLUMNS}, source FROM candles
                WHERE instrument_id = {_sql_literal(instrument_id)}
                  AND interval_s = {int(interval_s)}
                ORDER BY start
            ) TO {_sql_literal(str(path))} (FORMAT parquet)"""
        )
        return count

    def sources(self, instrument_id: str, interval_s: int) -> dict[str, int]:
        rows = self._con.execute(
            """SELECT source, count(*) FROM candles
            WHERE instrument_id = $1 AND interval_s = $2 GROUP BY source ORDER BY source""",
            [instrument_id, interval_s],
        ).fetchall()
        return {str(r[0]): int(r[1]) for r in rows}


__all__ = ["ImportResult", "MarketStore", "Source"]
