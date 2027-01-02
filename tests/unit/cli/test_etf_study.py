"""Komendy etapu 1 od plików zip do raportu, na zmyślonych zwrotach."""

from __future__ import annotations

import io
import zipfile
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest
import yaml

from aurex_bots.cli.context import Context
from aurex_bots.cli.main import main
from aurex_bots.core import FixedClock
from tests.unit.stock_panels import sessions

ROOT = Path(__file__).resolve().parents[3]
START = date(1926, 7, 1)
SESSIONS = 1300
DAYS = sessions(SESSIONS, START)
#: Po okresie oceny pliki mają jeszcze 50 sesji, których nikt nie może zobaczyć.
LAST = DAYS[1249]


def write_zip(path: Path, text: str) -> None:
    with zipfile.ZipFile(path, "w") as out:
        out.writestr(path.stem + ".csv", text)


def rows(values: np.ndarray, days: tuple[date, ...] = DAYS) -> str:
    return "\n".join(
        f"{day:%Y%m%d}," + ",".join(f"{v:7.2f}" for v in row)
        for day, row in zip(days, values, strict=True)
    )


@pytest.fixture
def study(tmp_path: Path) -> Path:
    raw = yaml.safe_load((ROOT / "config/research/etf-2027-01.yaml").read_text(encoding="utf-8"))
    raw["cscv_blocks"], raw["bootstrap_samples"] = 4, 1000
    raw["strategies"][0]["grid"] = {"entry_days": [20], "exit_days": [20, 40]}
    raw["stage1"] |= {
        "background": {"start": DAYS[300], "end": DAYS[700]},
        "research": {"start": DAYS[700], "end": LAST + timedelta(days=1)},
        "second_half_from": DAYS[1000],
    }
    path = tmp_path / "etf.yaml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")

    random = np.random.default_rng(1)
    industries = random.normal(0.05, 1, size=(SESSIONS, 3))
    industries[:400, 2] = -99.99
    industries[1250:] = 55.55
    factors = np.column_stack([random.normal(0.03, 1, size=(SESSIONS, 3)), np.full(SESSIONS, 0.01)])
    factors[1250:] = 66.66
    table = "Opis.\n\n  Average {} Weighted Returns -- Daily\n,Agric,Food ,Soda\n{}\n\n"
    write_zip(
        tmp_path / raw["stage1"]["industries_file"],
        table.format("Value", rows(industries)) + table.format("Equal", rows(industries * 0)),
    )
    write_zip(
        tmp_path / raw["stage1"]["factors_file"],
        f"Opis.\n\n,Mkt-RF,SMB,HML,RF\n{rows(factors)}\n\nCopyright\n",
    )
    return path


def run(study: Path, *args: str) -> tuple[int, str]:
    out = io.StringIO()
    ctx = Context(clock=FixedClock(datetime(2027, 1, 2, tzinfo=UTC)), out=out)
    options = ["--study", str(study), "--data", str(study.parent)]
    return main(["stocks", *args, *options], ctx), out.getvalue()


def test_check_shows_dates_and_gaps_but_no_returns(study: Path) -> None:
    code, text = run(study, "industries")

    assert code == 0
    assert f"Sesji: 1250, od {START} do {LAST}" in text
    assert "Branż: 3: Agric, Food, Soda" in text
    assert f"Soda: od {DAYS[400]} do {LAST}, braków w środku 0" in text
    assert "Agric: od" not in text
    assert DAYS[1250].isoformat() not in text


def test_check_says_nothing_about_returns(study: Path) -> None:
    _, before = run(study, "industries")
    raw = yaml.safe_load(study.read_text(encoding="utf-8"))["stage1"]
    other = np.random.default_rng(2).normal(0.5, 3, size=(SESSIONS, 3))
    other[:400, 2] = -99.99
    table = f"  Average Value Weighted Returns -- Daily\n,Agric,Food ,Soda\n{rows(other)}\n"
    write_zip(study.parent / raw["industries_file"], table)

    assert run(study, "industries")[1] == before


def test_backtest_writes_the_report(study: Path) -> None:
    report = study.parent / "raport" / "etap1.md"
    code, text = run(study, "industries-backtest", "--out", str(report), "--jobs", "2")

    assert code == 0
    assert "Etap 1 nie przechodzi" in text
    written = report.read_text(encoding="utf-8")
    assert written.startswith("# Trend na branżach USA, etap 1")
    assert f"do {LAST:%d.%m.%Y}" in written
    assert "55,55" not in written
    assert "liczy 93 prób" in written


def test_files_must_share_sessions(study: Path) -> None:
    raw = yaml.safe_load(study.read_text(encoding="utf-8"))["stage1"]
    shifted = DAYS[1:1250]
    write_zip(
        study.parent / raw["factors_file"],
        f"Opis.\n\n,Mkt-RF,SMB,HML,RF\n{rows(np.zeros((1249, 4)), shifted)}\n",
    )

    code, text = run(study, "industries")

    assert code == 1
    assert "różne sesje" in text


def test_missing_risk_free_rate_is_refused(study: Path) -> None:
    raw = yaml.safe_load(study.read_text(encoding="utf-8"))["stage1"]
    values = np.zeros((1250, 4))
    values[900, 3] = -99.99
    write_zip(
        study.parent / raw["factors_file"],
        f"Opis.\n\n,Mkt-RF,SMB,HML,RF\n{rows(values, DAYS[:1250])}\n",
    )

    code, text = run(study, "industries")

    assert code == 1
    assert "stopa wolna od ryzyka" in text
