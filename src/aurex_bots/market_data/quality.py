"""Raport jakości historii świec: pokrycie, luki, błędne OHLC i wartości odstające.

Bramka danych z planu (krok 6): co najmniej 730 dni historii i pokrycie co najmniej
99% interwałów 1 h w tym oknie. Wartości odstające to ostrzeżenie, nie błąd: gwałtowne
ruchy bywają prawdziwe, ale każdy taki punkt warto obejrzeć przed backtestem.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import ROUND_DOWN, Decimal
from typing import Any

from aurex_bots.core import ensure_utc
from aurex_bots.market_data.candles import Gap, align, find_gaps
from aurex_bots.market_data.store import MarketStore

_MAD_TO_SIGMA = 1.4826
#: To samo przeliczenie dla średniego odchylenia bezwzględnego (sqrt(pi/2)).
_MEAN_AD_TO_SIGMA = 1.2533


@dataclass(frozen=True, slots=True)
class QualityThresholds:
    min_coverage_pct: Decimal = Decimal(99)
    min_days: int = 730
    outlier_mad_k: float = 12.0
    max_listed: int = 20


@dataclass(frozen=True, slots=True)
class Outlier:
    start: datetime
    log_return: float


@dataclass(frozen=True, slots=True)
class QualityReport:
    instrument_id: str
    interval_s: int
    window_start: datetime
    window_end: datetime
    first_candle: datetime | None
    last_candle: datetime | None
    history_days: int
    expected: int
    present: int
    coverage_pct: Decimal
    gap_count: int
    missing_total: int
    largest_gaps: tuple[Gap, ...]
    zero_volume: int
    invalid_ohlc: int
    rejected_on_import: int
    outliers: tuple[Outlier, ...]
    sources: dict[str, int]
    failures: tuple[str, ...] = field(default_factory=tuple)
    warnings: tuple[str, ...] = field(default_factory=tuple)

    @property
    def passed(self) -> bool:
        return not self.failures

    def to_dict(self) -> dict[str, Any]:
        def iso(ts: datetime | None) -> str | None:
            return None if ts is None else ts.isoformat()

        return {
            "instrument_id": self.instrument_id,
            "interval_s": self.interval_s,
            "window": {"start": iso(self.window_start), "end": iso(self.window_end)},
            "first_candle": iso(self.first_candle),
            "last_candle": iso(self.last_candle),
            "history_days": self.history_days,
            "expected": self.expected,
            "present": self.present,
            "coverage_pct": str(self.coverage_pct),
            "gap_count": self.gap_count,
            "missing_total": self.missing_total,
            "largest_gaps": [
                {"start": iso(g.start), "end": iso(g.end), "missing": g.missing}
                for g in self.largest_gaps
            ],
            "zero_volume": self.zero_volume,
            "invalid_ohlc": self.invalid_ohlc,
            "rejected_on_import": self.rejected_on_import,
            "outliers": [
                {"start": iso(o.start), "log_return": round(o.log_return, 6)} for o in self.outliers
            ],
            "sources": self.sources,
            "passed": self.passed,
            "failures": list(self.failures),
            "warnings": list(self.warnings),
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=2)

    def to_markdown(self) -> str:
        status = "ZALICZONY" if self.passed else "NIEZALICZONY"
        hours = self.interval_s / 3600
        window = f"{self.window_start:%Y-%m-%d %H:%M} do {self.window_end:%Y-%m-%d %H:%M}"
        lines = [
            f"# Raport jakości danych: {self.instrument_id}, interwał {hours:g} h",
            "",
            f"**Wynik: {status}**",
            "",
            "| Miara | Wartość |",
            "|---|---|",
            f"| Okno (UTC) | {window} |",
            f"| Historia w bazie | {self.history_days} dni |",
            f"| Świece w oknie | {self.present} z {self.expected} |",
            f"| Pokrycie | {self.coverage_pct}% |",
            f"| Luki | {self.gap_count} (brakuje {self.missing_total} świec) |",
            f"| Świece z zerowym wolumenem | {self.zero_volume} |",
            f"| Błędne OHLC w bazie | {self.invalid_ohlc} |",
            f"| Wiersze odrzucone przy imporcie | {self.rejected_on_import} |",
            f"| Wartości odstające | {len(self.outliers)} |",
            "| Źródła | "
            + (", ".join(f"{k}: {v}" for k, v in self.sources.items()) or "brak")
            + " |",
        ]
        if self.failures:
            lines += ["", "## Do poprawy", "", *[f"- {f}" for f in self.failures]]
        if self.warnings:
            lines += ["", "## Ostrzeżenia", "", *[f"- {w}" for w in self.warnings]]
        if self.largest_gaps:
            lines += ["", "## Największe luki", "", "| Od | Do | Brakuje |", "|---|---|---|"]
            lines += [
                f"| {g.start:%Y-%m-%d %H:%M} | {g.end:%Y-%m-%d %H:%M} | {g.missing} |"
                for g in self.largest_gaps
            ]
        if self.outliers:
            lines += ["", "## Wartości odstające", "", "| Świeca | Log-zwrot |", "|---|---|"]
            lines += [f"| {o.start:%Y-%m-%d %H:%M} | {o.log_return:+.4f} |" for o in self.outliers]
        return "\n".join(lines) + "\n"


def _scalar(store: MarketStore, sql: str, params: list[Any]) -> int:
    row = store.connection.execute(sql, params).fetchone()
    return int(row[0]) if row and row[0] is not None else 0


def _outliers(
    store: MarketStore,
    instrument_id: str,
    interval_s: int,
    *,
    start: datetime,
    end: datetime,
    k: float,
) -> list[Outlier]:
    """Zwroty dalsze od mediany niż ``k`` odchyleń.

    Gdy ponad połowa zwrotów jest równa medianie (rynek stoi), MAD wynosi zero i niczego nie
    mierzy; skalę daje wtedy średnie odchylenie bezwzględne.
    """
    rows = store.connection.execute(
        """WITH r AS (
            SELECT start, ln(close::DOUBLE / lag(close::DOUBLE) OVER (ORDER BY start)) AS lr
            FROM candles
            WHERE instrument_id = $1 AND interval_s = $2 AND start >= $3 AND start < $4
        ), m AS (SELECT median(lr) AS med FROM r WHERE lr IS NOT NULL),
        d AS (SELECT median(abs(lr - m.med)) AS mad, avg(abs(lr - m.med)) AS mean_ad
            FROM r, m WHERE lr IS NOT NULL),
        s AS (SELECT CASE WHEN mad > 0 THEN mad * $6 ELSE mean_ad * $7 END AS sigma FROM d)
        SELECT r.start, r.lr FROM r, m, s
        WHERE r.lr IS NOT NULL AND s.sigma > 0 AND abs(r.lr - m.med) > $5 * s.sigma
        ORDER BY abs(r.lr) DESC""",
        [instrument_id, interval_s, start, end, k, _MAD_TO_SIGMA, _MEAN_AD_TO_SIGMA],
    ).fetchall()
    return [Outlier(start=ensure_utc(r[0]), log_return=float(r[1])) for r in rows]


def build_report(
    store: MarketStore,
    instrument_id: str,
    interval_s: int,
    *,
    now: datetime,
    thresholds: QualityThresholds | None = None,
) -> QualityReport:
    """Ocena okna ``min_days`` dni kończącego się na ostatnim zamkniętym interwale."""
    t = thresholds or QualityThresholds()
    window_end = align(now, interval_s)
    window_start = window_end - timedelta(days=t.min_days)
    starts = store.candle_starts(instrument_id, interval_s, start=window_start, end=window_end)
    expected = int((window_end - window_start).total_seconds()) // interval_s
    gaps = find_gaps(starts, interval_s, start=window_start, end=window_end)
    # W dół, żeby pokazana wartość nie wyglądała na spełniony próg, gdy brakuje do niego świecy.
    coverage = (Decimal(len(starts)) * 100 / expected).quantize(Decimal("0.01"), ROUND_DOWN)
    span = store.candle_range(instrument_id, interval_s)
    first, last = span if span else (None, None)
    history_days = (
        (min(last + timedelta(seconds=interval_s), window_end) - first).days
        if first and last
        else 0
    )
    base = [instrument_id, interval_s, window_start, window_end]
    where = "instrument_id = $1 AND interval_s = $2 AND start >= $3 AND start < $4"
    zero_volume = _scalar(store, f"SELECT count(*) FROM candles WHERE {where} AND volume = 0", base)
    invalid = _scalar(
        store,
        f"""SELECT count(*) FROM candles WHERE {where} AND (low > least(open, close)
            OR high < greatest(open, close) OR low <= 0 OR volume < 0)""",
        base,
    )
    outliers = _outliers(
        store, instrument_id, interval_s, start=window_start, end=window_end, k=t.outlier_mad_k
    )

    failures: list[str] = []
    warnings: list[str] = []
    if history_days < t.min_days:
        failures.append(f"Historia {history_days} dni, wymagane co najmniej {t.min_days}.")
    if len(starts) * 100 < expected * t.min_coverage_pct:
        failures.append(f"Pokrycie {coverage}% poniżej progu {t.min_coverage_pct}%.")
    if invalid:
        failures.append(f"{invalid} świec z niespójnym OHLC w bazie.")
    if outliers:
        warnings.append(
            f"{len(outliers)} świec z ruchem ponad {t.outlier_mad_k:g} odchyleń (MAD); sprawdź je."
        )
    if gaps and gaps[-1].end >= window_end and gaps[-1].missing > 0:
        warnings.append("Brak najnowszych świec: uzupełnij historię do dziś.")
    largest = tuple(sorted(gaps, key=lambda g: g.missing, reverse=True)[: t.max_listed])
    return QualityReport(
        instrument_id=instrument_id,
        interval_s=interval_s,
        window_start=window_start,
        window_end=window_end,
        first_candle=first,
        last_candle=last,
        history_days=history_days,
        expected=expected,
        present=len(starts),
        coverage_pct=coverage,
        gap_count=len(gaps),
        missing_total=sum(g.missing for g in gaps),
        largest_gaps=largest,
        zero_volume=zero_volume,
        invalid_ohlc=invalid,
        rejected_on_import=store.rejected_rows(instrument_id, interval_s),
        outliers=tuple(outliers[: t.max_listed]),
        sources=store.sources(instrument_id, interval_s),
        failures=tuple(failures),
        warnings=tuple(warnings),
    )


__all__ = ["Outlier", "QualityReport", "QualityThresholds", "build_report"]
