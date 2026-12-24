"""Raport z badania finansowania: werdykt, kryteria, źródła wyniku, lata i warianty."""

from __future__ import annotations

import csv
import itertools
from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime, timedelta
from decimal import Decimal
from typing import TextIO

from aurex_bots.quant_lab.carry import CarryInstrument, CarryTrade, ExitReason
from aurex_bots.quant_lab.carry_study import CarryStudy, CarryVariant
from aurex_bots.quant_lab.markdown import number, percent, table
from aurex_bots.quant_lab.metrics import DAYS_PER_YEAR
from aurex_bots.strategies.carry import HOURS_PER_YEAR

_REASONS = {
    ExitReason.SIGNAL: "stawka poniżej zera",
    ExitReason.LIQUIDATED: "likwidacja",
    ExitReason.DRAWDOWN: "limit obsunięcia",
    ExitReason.END: "koniec okresu",
}


def _yearly(total_return: float, days: int) -> float:
    return float((1 + total_return) ** (DAYS_PER_YEAR / days) - 1)


def _verdict(study: CarryStudy) -> str:
    if study.passed:
        return (
            "**Wariant bazowy spełnia kryteria na okresie badawczym.** Do dalszych kroków "
            "brakuje dodatniego wyniku na okresie zamrożonym i zgody właściciela na odstępstwa "
            "opisane w karcie."
        )
    return (
        "**Strategia nie spełnia wszystkich kryteriów, więc nie idzie dalej, a okres zamrożony "
        "zostaje nieotwarty.**"
    )


def _criteria(study: CarryStudy) -> list[str]:
    rows = []
    for check in study.checks:
        whole = "USD" in check.name or "liczba" in check.name
        value = "brak" if check.value is None else number(check.value, 0 if whole else 2)
        rows.append(
            [
                check.name.removesuffix(" (liczba)"),
                check.threshold.replace(".", ","),
                f"{value} {'✓' if check.passed else '✗'}",
            ]
        )
    return table(["Kryterium", "Próg", "Wynik"], rows)


def _funding_total(variant: CarryVariant) -> Decimal:
    return sum((p.funding for p in variant.result.points), start=Decimal(0))


def _cost_total(variant: CarryVariant) -> Decimal:
    return sum((p.costs for p in variant.result.points), start=Decimal(0))


def _row(variant: CarryVariant) -> list[str]:
    days = len(variant.result.points) - 1
    return [
        variant.label,
        str(len(variant.result.trades)),
        percent(variant.days_in_position / days, 0),
        f"{number(_funding_total(variant), 0)} USD",
        f"{number(_cost_total(variant), 0)} USD",
        percent(_yearly(variant.performance.total_return, days)),
        percent(float(variant.excess.mean()) * DAYS_PER_YEAR),
        number(variant.excess_sharpe),
        percent(variant.performance.max_drawdown),
    ]


_HEADER = [
    "Wariant",
    "Pozycje",
    "Dni w pozycji",
    "Finansowanie",
    "Koszty",
    "Zwrot rocznie",
    "Nadwyżka nad bony rocznie",
    "Sharpe nadwyżki",
    "Największe obsunięcie",
]


def _years(study: CarryStudy, instruments: Sequence[CarryInstrument]) -> list[str]:
    """Rok po roku: skąd wziął się wynik wariantu bazowego i jak wysokie były same stawki."""
    points = study.base.result.points
    totals: defaultdict[int, list[float]] = defaultdict(lambda: [0.0] * 5)
    for (before, after), excess in zip(
        itertools.pairwise(points), study.base.excess_amounts, strict=True
    ):
        values = totals[before.ts.year]
        change = float(after.equity - before.equity)
        funding, costs = float(after.funding), float(after.costs)
        for index, value in enumerate((change, funding, costs, change - funding + costs, excess)):
            values[index] += value
    rates = [_yearly_rates(study, item) for item in instruments]
    rows = [
        [
            str(year),
            *(f"{number(by_year[year], 1)}%" for by_year in rates),
            *(f"{number(v, 0)} USD" for v in values),
        ]
        for year, values in totals.items()
    ]
    names = [f"Średnia stawka {i.spot.partition('/')[0]} (rocznie)" for i in instruments]
    header = ["Rok", *names, "Wynik", "Finansowanie", "Koszty", "Rozjazd cen", "Ponad bony"]
    return table(header, rows)


def _yearly_rates(study: CarryStudy, item: CarryInstrument) -> dict[int, float]:
    period, history = study.config.research, item.history
    grouped: defaultdict[int, list[Decimal]] = defaultdict(list)
    for index, rate in enumerate(history.relative_funding):
        ts = history.first + timedelta(hours=index)
        if rate is not None and ts >= period.start_ts:
            grouped[ts.year].append(rate)
    return {
        year: float(sum(rates, start=Decimal(0)) / len(rates) * HOURS_PER_YEAR * 100)
        for year, rates in grouped.items()
    }


def _trades(trades: Sequence[CarryTrade]) -> list[str]:
    rows = [
        [
            f"{t.spot.partition('/')[0]}, {t.opened_at:%d.%m.%Y} do {t.closed_at:%d.%m.%Y}",
            str((t.closed_at - t.opened_at).days),
            number(t.funding, 0),
            number(t.costs, 0),
            number(t.basis, 0),
            number(t.profit, 0),
            str(t.reductions),
            _REASONS[t.reason],
        ]
        for t in trades
    ]
    header = [
        "Pozycja",
        "Dni",
        "Finansowanie (USD)",
        "Koszty (USD)",
        "Rozjazd cen (USD)",
        "Wynik (USD)",
        "Dosypania depozytu",
        "Powód zamknięcia",
    ]
    return table(header, rows)


def _policy_note(study: CarryStudy, limit_pct: Decimal) -> str:
    share = float(limit_pct) / float(study.config.margin.spot_share_pct)
    yearly = float(study.base.excess.mean()) * DAYS_PER_YEAR
    return (
        f"Polityka ryzyka pozwala dziś na {number(limit_pct, 0)}% kapitału w jednej grupie monet. "
        f"Przy tym limicie na strategię poszłoby ok. {percent(share, 0)} konta, a jej nadwyżka "
        f"nad bony wyniosłaby ok. {percent(yearly * share)} całego konta rocznie."
    )


def render_carry_report(
    study: CarryStudy,
    instruments: Sequence[CarryInstrument],
    *,
    exposure_limit_pct: Decimal,
    generated_at: datetime,
) -> str:
    config = study.config
    low, high = study.monthly_interval
    lines = [
        "# Raport: zarobek na finansowaniu perpetuali",
        "",
        f"Wygenerowany {generated_at:%d.%m.%Y %H:%M} UTC z karty `{config.card}`. "
        f"Okres: {config.research.start:%d.%m.%Y} do północy {config.research.end:%d.%m.%Y}. "
        f"Kapitał startowy {number(config.capital, 0)} USD. To wynik na historii, a nie obietnica "
        "zysku.",
        "",
        _verdict(study),
        "",
        "## Kryteria",
        "",
        *_criteria(study),
        "",
        f"Deflated Sharpe Ratio na zwrotach dziennych: {number(study.dsr_daily)}, na "
        f"{config.block_days}-dniowych: {number(study.dsr_blocks)}. Liczy się niższy. Prób: "
        f"{config.earlier_trials + len(study.variants) + 1}.",
        f"Średnia miesięczna nadwyżka, przedział 95%: od {percent(low, 2)} do {percent(high, 2)}.",
        "",
        "## Rok po roku, wariant bazowy",
        "",
        *_years(study, instruments),
        "",
        "„Rozjazd cen” to zmiana różnicy między ceną spot a ceną perpetuala.",
        "",
        "## Wszystkie warianty",
        "",
        *table(_HEADER, [_row(v) for v in (*study.variants, study.always)]),
        "",
        "„Nadwyżka nad bony” odejmuje oprocentowanie bonów skarbowych USA od kapitału zajętego "
        "pozycją. „Zwrot” zakłada, że kapitał bez pozycji nie zarabia nic.",
        "",
        "## Czułość wariantu bazowego na koszty (nie wpływa na ocenę)",
        "",
        *table(_HEADER, [_row(v) for v in (study.base, *study.sensitivities)]),
        "",
        "## Pozycje wariantu bazowego",
        "",
        *_trades(study.base.result.trades),
        "",
        "## Limit ekspozycji",
        "",
        _policy_note(study, exposure_limit_pct),
        "",
        "## Dane",
        "",
        *(
            f"- {i.spot} i {i.perpetual}: historia od {i.history.first:%d.%m.%Y %H:%M} UTC, godzin "
            f"bez stawki finansowania: {sum(r is None for r in i.history.funding)}, bez ceny "
            f"spot: {sum(p is None for p in i.history.spot_close)}, bez ceny perpetuala: "
            f"{sum(p is None for p in i.history.perpetual_close)}."
            for i in instruments
        ),
        f"- Skrót danych: `{study.data_fingerprint}`.",
        "",
    ]
    return "\n".join(lines)


def write_carry_fills(study: CarryStudy, out: TextIO) -> int:
    """Zlecenia wariantu bazowego do niezależnego sprawdzenia."""
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(["czas", "instrument", "strona", "ilosc", "cena", "oplata", "koszt", "cel"])
    fills = study.base.result.fills
    for f in fills:
        writer.writerow(
            [
                f.ts.isoformat(),
                f.instrument_id,
                f.side.value,
                f.quantity,
                f.reference_price,
                f.cost.fee,
                f.cost.total,
                f.purpose,
            ]
        )
    return len(fills)


__all__ = ["render_carry_report", "write_carry_fills"]
