"""Dzienne zwroty z biblioteki danych Kennetha Frencha (pliki CSV w zip).

Plik sięga dnia, w którym go pobrano, a badaniu wolno znać tylko przeszłość. Dlatego czytamy go
wiersz po wierszu i kończymy na pierwszym dniu po ``last``: dalszych liczb program nie poznaje.
"""

from __future__ import annotations

import io
import itertools
import zipfile
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

import numpy as np
from numpy.typing import NDArray

from aurex_bots.core import ConfigurationError

#: Brak danych to w plikach -99.99 albo -999, a zwykły zwrot nie spada poniżej -99%.
_MISSING = -99.0
#: Pliki dzienne mają po kilkanaście MB; więcej to nie ten plik.
_MAX_BYTES = 100_000_000
_DATE_DIGITS = 8


@dataclass(frozen=True, slots=True)
class DailyReturns:
    """Zwroty jako ułamki: dni w wierszach, szeregi w kolumnach, ``NaN`` przy braku danych."""

    days: tuple[date, ...]
    names: tuple[str, ...]
    values: NDArray[np.float64]

    def column(self, name: str) -> NDArray[np.float64]:
        if name not in self.names:
            msg = f"Brak kolumny {name}; są: {', '.join(self.names)}"
            raise ConfigurationError(msg)
        return np.asarray(self.values[:, self.names.index(name)], dtype=np.float64)


def _day(text: str) -> date | None:
    text = text.strip()
    if len(text) != _DATE_DIGITS or not text.isdigit():
        return None
    return datetime.strptime(text, "%Y%m%d").date()  # noqa: DTZ007 - sama data, bez strefy


def _parse(lines: Iterator[str], *, title: str, last: date) -> DailyReturns:
    """Pierwsza tabela po wierszu z ``title``, do dnia ``last`` włącznie."""
    lines = itertools.dropwhile(lambda line: title not in line, lines)
    header = next((line for line in lines if line.lstrip().startswith(",")), None)
    if header is None:
        msg = f"W pliku nie ma tabeli „{title}”"
        raise ConfigurationError(msg)
    names = tuple(name.strip() for name in header.split(",")[1:])
    days: list[date] = []
    rows: list[list[float]] = []
    for line in lines:
        first, _, rest = line.partition(",")
        day = _day(first)
        if day is None or day > last:
            break
        values = [float(v) for v in rest.split(",")]
        if len(values) != len(names) or (days and day <= days[-1]):
            msg = f"Niepoprawny wiersz z {day}: liczba kolumn albo kolejność dni"
            raise ConfigurationError(msg)
        days.append(day)
        rows.append(values)
    if not days or days[-1] != last:
        msg = f"Tabela „{title}” kończy się {days[-1] if days else 'od razu'}, a ma sięgać {last}"
        raise ConfigurationError(msg)
    table = np.array(rows, dtype=np.float64)
    return DailyReturns(tuple(days), names, np.where(table <= _MISSING, np.nan, table / 100))


def read_daily_returns(path: Path, *, title: str, last: date) -> DailyReturns:
    """Tabela dzienna z pliku zip. ``title`` to fragment jej tytułu albo nagłówka kolumn."""
    with zipfile.ZipFile(path) as archive:
        members: Sequence[zipfile.ZipInfo] = archive.infolist()
        if len(members) != 1 or members[0].file_size > _MAX_BYTES:
            msg = f"{path}: oczekiwano jednego pliku do {_MAX_BYTES} bajtów"
            raise ConfigurationError(msg)
        with archive.open(members[0]) as raw:
            return _parse(io.TextIOWrapper(raw, encoding="latin-1"), title=title, last=last)


__all__ = ["DailyReturns", "read_daily_returns"]
