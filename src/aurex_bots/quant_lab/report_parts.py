"""Fragmenty raportów wspólne dla badań na różnych rynkach."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from datetime import datetime, timedelta
from decimal import Decimal

from aurex_bots.quant_lab.evaluation import BacktestOutcome, PlanStudy, StudyVariant
from aurex_bots.quant_lab.markdown import number, percent, table
from aurex_bots.quant_lab.trades import Trade
from aurex_bots.risk import EXPIRY_REASON

#: Tyle najlepszych transakcji pokazujemy, żeby było widać, czy wynik nie wisi na kilku.
TOP = 5


def halted[R: BacktestOutcome](variant: StudyVariant[R]) -> str:
    return f"{variant.halt.occurred_at:%d.%m.%Y}" if variant.halt else "nie"


def halts[R: BacktestOutcome](
    studies: Sequence[PlanStudy[R]], days: Sequence[datetime]
) -> list[str]:
    """Kiedy zatrzymany bot przestał handlować, bo bez tego łatwo źle odczytać tabele."""
    lines = []
    for item in studies:
        halt = item.base.halt
        if halt is not None:
            idle = (days[-1] - halt.occurred_at) / (days[-1] - days[0])
            lines.append(
                f"- `{item.plan.name}`: limit „{halt.trigger}” zatrzymał bota "
                f"{halt.occurred_at:%d.%m.%Y}, więc przez {percent(idle, 0)} okresu nie otwierał "
                "już pozycji."
            )
    return [*lines, ""] if lines else []


def criteria[R: BacktestOutcome](studies: Sequence[PlanStudy[R]]) -> list[str]:
    rows = []
    for index, check in enumerate(studies[0].checks):
        cells = [check.name, check.threshold.replace(".", ",")]
        for item in studies:
            result = item.checks[index]
            whole = "Liczba" in result.name or "USD" in result.name
            shown = "brak" if result.value is None else number(result.value, 0 if whole else 2)
            cells.append(f"{shown} {'✓' if result.passed else '✗'}")
        rows.append(cells)
    return table(["Kryterium", "Próg", *(f"`{s.plan.name}`" for s in studies)], rows)


def mean(values: Sequence[float]) -> str:
    return number(sum(values) / len(values)) if values else "brak"


def holding(trades: Iterable[Trade]) -> str:
    days = [(t.closed_at - t.opened_at).days for t in trades if t.closed_at]
    return mean(days) if days else "brak"


def top_share[R: BacktestOutcome](study: PlanStudy[R]) -> str:
    ordered = sorted(study.base.r_values, reverse=True)
    return f"{number(sum(ordered[:TOP]), 1)} R z {number(sum(ordered), 1)} R"


def interval[R: BacktestOutcome](study: PlanStudy[R]) -> str:
    if study.r_interval is None:
        return "brak"
    return f"od {number(study.r_interval[0])} do {number(study.r_interval[1])}"


def trades_of[R: BacktestOutcome](study: PlanStudy[R]) -> list[Trade]:
    return [t.trade for t in study.base.result.trades]


def share[R: BacktestOutcome](study: PlanStudy[R], wanted: Callable[[Trade], bool]) -> str:
    trades = trades_of(study)
    return percent(sum(map(wanted, trades)) / len(trades), 0) if trades else "brak"


def still_open[R: BacktestOutcome](study: PlanStudy[R], capital: Decimal) -> str:
    """Tych pozycji nie ma w statystykach transakcji, a są w kapitale na końcu."""
    result = study.base.result
    if not result.open_trades:
        return "0"
    closed = sum((t.net_pnl for t in trades_of(study)), start=capital)
    return f"{len(result.open_trades)} ({number(result.equity[-1].equity - closed, 0)} USD)"


def gross(trade: Trade) -> Decimal:
    """Wynik samej zmiany ceny, przed kosztami, finansowaniem i dywidendami."""
    return trade.net_pnl + trade.costs + trade.funding


def by_year(days: Sequence[datetime], equity: Sequence[float]) -> dict[int, float]:
    """Zwrot w każdym roku; wartość z północy należy do dnia, który się właśnie skończył."""
    edges: dict[int, tuple[float, float]] = {}
    before = equity[0]
    for day, after in zip(days[1:], equity[1:], strict=True):
        year = (day - timedelta(microseconds=1)).year
        first = edges[year][0] if year in edges else before
        edges[year] = (first, after)
        before = after
    return {year: last / first - 1 for year, (first, last) in edges.items()}


def variants[R: BacktestOutcome](study: PlanStudy[R]) -> list[str]:
    rows = []
    for variant in study.variants:
        name = variant.label.replace(".", ",").replace("=", " = ")
        rows.append(
            [
                f"**{name} (bazowy)**" if variant is study.base else name,
                str(len(variant.result.trades)),
                number(variant.performance.sharpe),
                mean(variant.r_values),
                percent(variant.performance.total_return),
                percent(variant.performance.max_drawdown),
                halted(variant),
            ]
        )
    return table(
        ["Wariant", "Transakcje", "Sharpe", "Średnie R", "Zysk", "Obsunięcie", "Zatrzymany"], rows
    )


def events[R: BacktestOutcome](study: PlanStudy[R]) -> list[str]:
    result = study.base.result
    rejected = [d for d in result.decisions if not d.approved]
    shown = [e for e in result.kill_switch_events if e.trigger != EXPIRY_REASON]
    lines = [
        f"- `{study.plan.name}`: decyzji `risk` {len(result.decisions)}, w tym odrzuconych "
        f"{len(rejected)}; zdarzeń kill switch {len(shown)}."
    ]
    lines += [f"  - {e.occurred_at:%Y-%m-%d %H:%M}: {e.level.name}, {e.trigger}" for e in shown]
    return lines


__all__ = [
    "TOP",
    "by_year",
    "criteria",
    "events",
    "gross",
    "halted",
    "halts",
    "holding",
    "interval",
    "mean",
    "share",
    "still_open",
    "top_share",
    "trades_of",
    "variants",
]
