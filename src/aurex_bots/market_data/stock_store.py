"""Historia dzienna akcji w DuckDB: lista spółek i świece surowe oraz skorygowane.

Osobny plik i osobna klasa, bo to inne dane niż świece krypto: dziesiątki milionów wierszy, ceny
``float`` do badań i trzy wersje tej samej świecy. Zapis idzie partiami spółek. Partia jest
zapisana w całości albo wcale, więc przerwane pobieranie wznawia się od następnej.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Literal, Protocol, Self

import duckdb
import numpy as np
from numpy.typing import NDArray

#: Wersja ceny: z giełdy, po splitach, po splitach i dywidendach.
BarVersion = Literal["raw", "split", "all"]
FloatArray = NDArray[np.float64]
_COLUMNS = ("open", "high", "low", "close", "volume")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS stock_assets (
    symbol VARCHAR PRIMARY KEY,
    name VARCHAR NOT NULL,
    exchange VARCHAR NOT NULL,
    active BOOLEAN NOT NULL
);
CREATE TABLE IF NOT EXISTS stock_bars (
    symbol VARCHAR NOT NULL,
    version VARCHAR NOT NULL,
    day DATE NOT NULL,
    open DOUBLE NOT NULL,
    high DOUBLE NOT NULL,
    low DOUBLE NOT NULL,
    close DOUBLE NOT NULL,
    volume DOUBLE NOT NULL
);
CREATE TABLE IF NOT EXISTS stock_coverage (
    symbol VARCHAR NOT NULL,
    version VARCHAR NOT NULL,
    first DATE NOT NULL,
    last DATE NOT NULL,
    PRIMARY KEY (symbol, version)
);
"""


class DailyBar(Protocol):
    @property
    def symbol(self) -> str: ...
    @property
    def day(self) -> date: ...
    @property
    def open(self) -> float: ...
    @property
    def high(self) -> float: ...
    @property
    def low(self) -> float: ...
    @property
    def close(self) -> float: ...
    @property
    def volume(self) -> float: ...


@dataclass(frozen=True, slots=True)
class StockAsset:
    symbol: str
    name: str
    exchange: str
    #: Czy spółka jest dziś notowana.
    active: bool


@dataclass(frozen=True, slots=True)
class LiquidityRule:
    """Najpłynniejsze spółki dnia; te same warunki co w koszyku badania."""

    size: int
    min_price: float
    turnover_days: int
    min_history_days: int


class StockStore:
    """Dostęp do bazy. ``path=":memory:"`` daje bazę tymczasową (testy)."""

    def __init__(self, path: str | Path = ":memory:", *, read_only: bool = False) -> None:
        """``read_only``: badanie na serwerze ma historię na dysku, na którym nie wolno pisać."""
        if read_only:
            self._con = duckdb.connect(str(path), read_only=True)
            # Domyślnie baza bierze 80% pamięci serwera, a nie kontenera z badaniem.
            self._con.execute("SET memory_limit = '1GB'")
            return
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._con = duckdb.connect(str(path))
        self._con.execute(_SCHEMA)

    def close(self) -> None:
        self._con.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    # --- spółki ------------------------------------------------------------------------

    def replace_assets(self, assets: Iterable[StockAsset]) -> int:
        """Nowa lista spółek. Symbol używany dziś ma pierwszeństwo przed dawnym."""
        chosen: dict[str, StockAsset] = {}
        for asset in assets:
            if asset.symbol not in chosen or asset.active:
                chosen[asset.symbol] = asset
        rows = sorted(chosen.values(), key=lambda a: a.symbol)
        self._con.execute("BEGIN TRANSACTION")
        try:
            self._con.execute("DELETE FROM stock_assets")
            self._con.execute(
                "INSERT INTO stock_assets SELECT unnest($1), unnest($2), unnest($3), unnest($4)",
                [
                    [a.symbol for a in rows],
                    [a.name for a in rows],
                    [a.exchange for a in rows],
                    [a.active for a in rows],
                ],
            )
        except BaseException:
            self._con.execute("ROLLBACK")
            raise
        self._con.execute("COMMIT")
        return len(rows)

    def assets(self) -> tuple[StockAsset, ...]:
        rows = self._con.execute(
            "SELECT symbol, name, exchange, active FROM stock_assets ORDER BY symbol"
        ).fetchall()
        return tuple(StockAsset(*r) for r in rows)

    # --- świece ------------------------------------------------------------------------

    def save_batch(
        self,
        symbols: Sequence[str],
        version: BarVersion,
        pages: Iterable[Sequence[DailyBar]],
        *,
        first: date,
        last: date,
        empty_is_final: bool = True,
    ) -> int:
        """Zapisuje całą partię spółek i zaznacza, że zakres ``first``-``last`` jest pobrany.

        Bez ``empty_is_final`` spółka, która nie dostała żadnej świecy, zostaje do pobrania.

        Świeca spoza zakresu jest błędem: tędy nie może wejść okres zamrożony.
        """
        wanted, count = set(symbols), 0
        covered = wanted if empty_is_final else set[str]()
        self._con.execute("BEGIN TRANSACTION")
        try:
            self._con.execute(
                "DELETE FROM stock_bars WHERE version = $1 AND symbol IN (SELECT unnest($2))",
                [version, list(symbols)],
            )
            for page in pages:
                for bar in page:
                    if not first <= bar.day <= last or bar.symbol not in wanted:
                        msg = f"Świeca {bar.symbol} z {bar.day} jest spoza zamówionego zakresu"
                        raise ValueError(msg)
                if page:
                    self._con.execute(
                        """INSERT INTO stock_bars SELECT unnest($1), $2, unnest($3)::DATE,
                        unnest($4), unnest($5), unnest($6), unnest($7), unnest($8)""",
                        [
                            [b.symbol for b in page],
                            version,
                            [b.day for b in page],
                            *([float(getattr(b, c)) for b in page] for c in _COLUMNS),
                        ],
                    )
                    count += len(page)
                    covered |= {b.symbol for b in page}
            self._con.execute(
                """INSERT INTO stock_coverage SELECT unnest($1), $2, $3, $4
                ON CONFLICT (symbol, version) DO UPDATE SET first = excluded.first,
                    last = excluded.last""",
                [sorted(covered), version, first, last],
            )
        except BaseException:
            self._con.execute("ROLLBACK")
            raise
        self._con.execute("COMMIT")
        return count

    def missing(
        self, symbols: Iterable[str], version: BarVersion, *, first: date, last: date
    ) -> list[str]:
        """Spółki, dla których tego zakresu jeszcze nie pobrano. Brak świec to też odpowiedź."""
        rows = self._con.execute(
            "SELECT symbol FROM stock_coverage WHERE version = $1 AND first = $2 AND last = $3",
            [version, first, last],
        ).fetchall()
        done = {str(r[0]) for r in rows}
        return [s for s in symbols if s not in done]

    def unadjusted(self, symbols: Iterable[str]) -> list[str]:
        """Spółki, które w jakiejś sesji miały obrót, a nie mają z niej ceny skorygowanej."""
        rows = self._con.execute(
            """SELECT DISTINCT r.symbol FROM stock_bars r
            WHERE r.version = 'raw' AND r.volume > 0 AND r.symbol IN (SELECT unnest($1))
                AND (SELECT count(DISTINCT a.version) FROM stock_bars a
                    WHERE a.symbol = r.symbol AND a.day = r.day AND a.version <> 'raw') < 2
            ORDER BY r.symbol""",
            [list(symbols)],
        ).fetchall()
        return [str(r[0]) for r in rows]

    def sessions(self, symbol: str) -> tuple[date, ...]:
        """Dni, w których handlowano ``symbol``; dla indeksu to kalendarz giełdy."""
        rows = self._con.execute(
            "SELECT day FROM stock_bars WHERE symbol = $1 AND version = 'raw' ORDER BY day",
            [symbol],
        ).fetchall()
        return tuple(r[0] for r in rows)

    def liquid(
        self, companies: Sequence[str], rule: LiquidityRule, *, calendar: str
    ) -> tuple[str, ...]:
        """Spółki, które choć raz były wśród ``rule.size`` o najwyższym średnim obrocie.

        Średnia i staż liczą się tylko z sesji bez przerwy w notowaniach.
        """
        rows = self._con.execute(
            """WITH sessions AS (
                SELECT day, row_number() OVER (ORDER BY day) AS session
                FROM stock_bars WHERE symbol = $1 AND version = 'raw'
            ), bars AS (
                SELECT b.symbol, b.close, b.close * b.volume AS turnover, s.session
                FROM stock_bars b JOIN sessions s USING (day)
                WHERE b.version = 'raw' AND b.symbol IN (SELECT unnest($2))
            ), measured AS (
                SELECT symbol, close, session,
                    avg(turnover) OVER (PARTITION BY symbol ORDER BY session
                        RANGE BETWEEN $3 PRECEDING AND CURRENT ROW) AS turnover,
                    count(*) OVER (PARTITION BY symbol ORDER BY session
                        RANGE BETWEEN $3 PRECEDING AND CURRENT ROW) AS recent,
                    count(*) OVER (PARTITION BY symbol ORDER BY session
                        RANGE BETWEEN $4 PRECEDING AND CURRENT ROW) AS seasoned
                FROM bars
            ), ranked AS (
                SELECT symbol,
                    row_number() OVER (PARTITION BY session ORDER BY turnover DESC, symbol) AS place
                FROM measured
                WHERE recent = $3 + 1 AND seasoned = $4 + 1 AND close >= $5
            )
            SELECT DISTINCT symbol FROM ranked WHERE place <= $6 ORDER BY symbol""",
            [
                calendar,
                list(companies),
                rule.turnover_days - 1,
                rule.min_history_days - 1,
                rule.min_price,
                rule.size,
            ],
        ).fetchall()
        return tuple(str(r[0]) for r in rows)

    def repeated(self, symbols: Sequence[str], *, share: float = 0.9) -> dict[str, str]:
        """Symbole, których historia powtarza się pod dłuższym: ``{"FB": "META"}``.

        Po zmianie symbolu Alpaca dokleja starą historię do nowego, a pod starym też ją podaje.
        Te same dni, ceny i obroty co do sztuki nie zdarzają się dwóm różnym spółkom.
        """
        rows = self._con.execute(
            """WITH bars AS (
                SELECT symbol, day, close, volume FROM stock_bars
                WHERE version = 'raw' AND volume > 0 AND symbol IN (SELECT unnest($1))
            ), sizes AS (SELECT symbol, count(*) AS size FROM bars GROUP BY symbol),
            pairs AS (
                SELECT a.symbol AS one, b.symbol AS other, count(*) AS same
                FROM bars a JOIN bars b
                    ON a.day = b.day AND a.close = b.close AND a.volume = b.volume
                    AND a.symbol <> b.symbol
                GROUP BY ALL
            )
            SELECT p.one, p.other FROM pairs p
            JOIN sizes s ON s.symbol = p.one JOIN sizes l ON l.symbol = p.other
            LEFT JOIN stock_assets sa ON sa.symbol = p.one
            LEFT JOIN stock_assets la ON la.symbol = p.other
            WHERE p.same >= $2 * s.size
                AND (l.size, coalesce(la.active, false), p.one)
                    > (s.size, coalesce(sa.active, false), p.other)
            ORDER BY p.one, l.size DESC, p.other""",
            [list(symbols), share],
        ).fetchall()
        found: dict[str, str] = {}
        for shorter, longer in rows:
            found.setdefault(str(shorter), str(longer))
        return found

    def matrices(
        self, symbols: Sequence[str], days: Sequence[date], version: BarVersion
    ) -> Mapping[str, FloatArray]:
        """Świece jako tablice: dni w wierszach, spółki w kolumnach, ``NaN`` przy braku handlu."""
        data: dict[str, NDArray[Any]] = self._con.execute(
            """WITH d AS (SELECT unnest($1)::DATE AS day, unnest($2) AS row_no),
                s AS (SELECT unnest($3) AS symbol, unnest($4) AS col_no)
            SELECT d.row_no, s.col_no, b.open, b.high, b.low, b.close, b.volume
            FROM stock_bars b JOIN d USING (day) JOIN s USING (symbol) WHERE b.version = $5""",
            [list(days), list(range(len(days))), list(symbols), list(range(len(symbols))), version],
        ).fetchnumpy()
        found = {}
        for column in _COLUMNS:
            values = np.full((len(days), len(symbols)), np.nan)
            values[data["row_no"], data["col_no"]] = data[column]
            found[column] = values
        return found


__all__ = ["BarVersion", "DailyBar", "LiquidityRule", "StockAsset", "StockStore"]
