"""Pliki z biblioteki Kennetha Frencha: odcięcie daty, właściwa tabela i braki danych."""

from __future__ import annotations

import zipfile
from datetime import date
from pathlib import Path

import numpy as np
import pytest

from aurex_bots.core import ConfigurationError
from aurex_bots.market_data import french
from aurex_bots.market_data.french import read_daily_returns

TITLE = "Average Value Weighted Returns -- Daily"
LAST = date(2016, 12, 30)
INDUSTRIES = """This file was created by CMPT_IND_RETS_DAILY using the 202611 CRSP database.
Missing data are indicated by -99.99 or -999.

  Average Value Weighted Returns -- Daily
,Agric,Food ,Soda
20161228,   0.56,  -0.07, -99.99
20161229,  -1.50,   0.25,   -999
20161230,   2.00, -35.00,   1.00
20170103,   7.77,   7.77,   7.77
20261221,   8.88,   8.88,   8.88


  Average Equal Weighted Returns -- Daily
,Agric,Food ,Soda
20161228,   9.99,   9.99,   9.99
"""
FACTORS = """This file was created using the 202611 CRSP database.

,Mkt-RF,SMB,HML,RF
20161229,  -0.02,   0.11,  -0.31,   0.002
20161230,  -0.52,  -0.06,   0.22,   0.002
20170103,   7.77,   7.77,   7.77,   7.77

Copyright 2026
"""


def archive(folder: Path, text: str, *, name: str = "dane.zip") -> Path:
    path = folder / name
    with zipfile.ZipFile(path, "w") as out:
        out.writestr("dane.csv", text.replace("\n", "\r\n"))
    return path


def test_reads_the_first_table_up_to_the_last_day(tmp_path: Path) -> None:
    table = read_daily_returns(archive(tmp_path, INDUSTRIES), title=TITLE, last=LAST)

    assert table.days == (date(2016, 12, 28), date(2016, 12, 29), LAST)
    assert table.names == ("Agric", "Food", "Soda")
    assert table.column("Agric").tolist() == pytest.approx([0.0056, -0.015, 0.02])


def test_missing_marks_are_gaps_and_not_losses(tmp_path: Path) -> None:
    table = read_daily_returns(archive(tmp_path, INDUSTRIES), title=TITLE, last=LAST)

    assert np.isnan(table.column("Soda")).tolist() == [True, True, False]
    # Duża, ale prawdziwa strata zostaje.
    assert table.column("Food")[-1] == pytest.approx(-0.35)


def test_nothing_after_the_last_day_is_parsed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[date] = []
    original = french._day

    def spy(text: str) -> date | None:
        day = original(text)
        if day is not None:
            seen.append(day)
        return day

    monkeypatch.setattr(french, "_day", spy)
    # Zepsute liczby po ostatnim dniu nie przeszkadzają, bo nikt ich nie zamienia na liczby.
    broken = INDUSTRIES.replace("7.77", "abc").replace("8.88", "abc")
    table = read_daily_returns(archive(tmp_path, broken), title=TITLE, last=LAST)

    assert table.days[-1] == LAST
    assert max(seen) == date(2017, 1, 3)  # po tej dacie czytanie się kończy
    assert not (np.abs(table.values[~np.isnan(table.values)]) > 0.5).any()


def test_reads_the_factors(tmp_path: Path) -> None:
    table = read_daily_returns(archive(tmp_path, FACTORS), title="Mkt-RF", last=LAST)

    assert table.names == ("Mkt-RF", "SMB", "HML", "RF")
    assert table.column("RF").tolist() == pytest.approx([0.00002, 0.00002])
    with pytest.raises(ConfigurationError, match="Brak kolumny Mom"):
        table.column("Mom")


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        (TITLE, "Inny tytuł", "nie ma tabeli"),
        ("20161230,", "20161231,", "ma sięgać 2016-12-30"),
        ("20161229,  -1.50,   0.25,   -999", "20161229,  -1.50,   0.25", "Niepoprawny wiersz"),
        ("20161229,  -1.50", "20161228,  -1.50", "Niepoprawny wiersz"),
    ],
)
def test_unexpected_file_is_refused(tmp_path: Path, old: str, new: str, message: str) -> None:
    text = INDUSTRIES.replace(old, new, 1)

    with pytest.raises(ConfigurationError, match=message):
        read_daily_returns(archive(tmp_path, text), title=TITLE, last=LAST)


def test_archive_must_hold_one_file(tmp_path: Path) -> None:
    path = archive(tmp_path, INDUSTRIES)
    with zipfile.ZipFile(path, "a") as out:
        out.writestr("drugi.csv", "x")

    with pytest.raises(ConfigurationError, match="jednego pliku"):
        read_daily_returns(path, title=TITLE, last=LAST)
