"""Liczby i tabele w raportach: polski zapis, wyrównanie do prawej."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from decimal import Decimal


def number(value: float | Decimal, digits: int = 2) -> str:
    text = f"{value:,.{digits}f}".replace(",", " ").replace(".", ",")
    # „-0,00” i „-0” to zero, a nie strata.
    return text.removeprefix("-") if not text.strip("-0, ") else text


def percent(value: float | Decimal, digits: int = 1) -> str:
    return f"{number(value * 100, digits)}%"


def table(header: Sequence[str], rows: Iterable[Sequence[str]]) -> list[str]:
    align = ["---", *["---:"] * (len(header) - 1)]
    lines = [header, align, *rows]
    return [f"| {' | '.join(cells)} |" for cells in lines]


__all__ = ["number", "percent", "table"]
