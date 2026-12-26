"""Program badań: jedno naraz, tylko z listy, z rejestrem prób i zapasem pamięci dla platformy."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import pytest

from aurex_bots.cli.context import Context
from aurex_bots.cli.main import build_parser
from aurex_bots.cli.stock_lab import StudyLab, available_memory_mb, variant_keys
from aurex_bots.control import (
    LAB_TARGET,
    LAB_VIEW,
    ControlAction,
    ControlRequest,
    LabView,
    RequestBox,
    RequestResult,
    ResultBox,
    ResultStatus,
    read_view,
)
from aurex_bots.core import FixedClock
from aurex_bots.quant_lab.stock_study import load_stock_study
from tests import factories as f

ROOT = Path(__file__).resolve().parents[3]
STUDY = "stocks-2026-12"


class FakeProcess:
    def __init__(self) -> None:
        self.returncode: int | None = None

    def poll(self) -> int | None:
        return self.returncode

    def terminate(self) -> None:
        self.returncode = -15

    def wait(self, timeout: float) -> int:
        return self.returncode or 0


class Bench:
    def __init__(self, path: Path, *extra: str) -> None:
        self.path = path
        self.clock = FixedClock(f.NOW)
        self.requests = RequestBox(path / "inbox")
        self.results = ResultBox(path / "lab" / "results")
        self.launched: list[list[str]] = []
        self.process = FakeProcess()
        self.free: int | None = 6000
        (path / "history.duckdb").write_bytes(b"x")
        argv = ["stocks", "lab", "--requests", str(path / "inbox"), "--lab", str(path / "lab")]
        argv += ["--history", str(path / "history.duckdb")]
        argv += ["--catalog", str(ROOT / "config/console/studies.yaml")]
        argv += ["--research", str(ROOT / "config/research")]
        argv += ["--published", str(ROOT / "docs/strategies/results"), *extra]
        self.args = build_parser().parse_args(argv)
        self.lab = self.open()
        self.count = 0

    def open(self) -> StudyLab:
        ctx = Context(clock=self.clock)
        return StudyLab(self.args, ctx, launch=self.launch, memory=lambda: self.free)  # type: ignore[arg-type]

    def launch(self, argv: list[str], log: Path) -> FakeProcess:
        self.launched.append(argv)
        log.write_text("Spółek: 1\n  stock_breakout: entry_days=126\n", encoding="utf-8")
        self.process = FakeProcess()
        return self.process

    def ask(self, study: str = STUDY) -> RequestResult:
        self.count += 1
        self.clock.set(self.clock.now() + timedelta(seconds=1))
        now = self.clock.now()
        request = ControlRequest(
            request_id=f"req-{self.count}",
            target=LAB_TARGET,
            action=ControlAction.BACKTEST,
            actor="właściciel",
            issued_at=now,
            expires_at=now + timedelta(minutes=2),
            study=study,
        )
        self.requests.send(request)
        self.lab.step()
        return self.answer(request.request_id)

    def answer(self, name: str) -> RequestResult:
        return next(r for r in reversed(self.results.results()) if r.request_id == name)

    def finish(self, code: int = 0) -> None:
        out = Path(self.launched[-1][self.launched[-1].index("--out") + 1])
        if code == 0:
            out.write_text("# Raport\n", encoding="utf-8")
        self.process.returncode = code
        self.clock.set(self.clock.now() + timedelta(minutes=5))
        self.lab.step()

    @property
    def view(self) -> LabView:
        view = read_view(self.path / "lab", LAB_VIEW, LabView)
        assert view is not None
        return view


@pytest.fixture
def bench(tmp_path: Path):
    opened = Bench(tmp_path)
    yield opened
    opened.lab.close()


def test_study_runs_once_and_leaves_a_report(bench: Bench) -> None:
    assert bench.ask().status is ResultStatus.ACCEPTED
    bench.lab.step()
    assert bench.view.current is not None
    assert "entry_days=126" in bench.view.current.message

    refused = bench.ask()
    assert refused.status is ResultStatus.REFUSED
    assert "Jedno naraz" in refused.message

    bench.finish()
    assert bench.answer("req-1").status is ResultStatus.DONE
    assert len(bench.launched) == 1
    run = bench.view.runs[0]
    assert run.ok
    assert run.report is not None
    assert (bench.path / "lab" / "reports" / run.report).is_file()


def test_published_reports_are_there_from_the_first_day(bench: Bench) -> None:
    bench.lab.step()
    reports = [r.report for r in bench.view.runs]
    assert len(reports) == 5
    assert all(r and (bench.path / "lab" / "reports" / r).is_file() for r in reports)
    assert bench.view.trials == 91  # tyle samo, ile liczy raport z komputera właściciela


@pytest.mark.parametrize("study", ["basket-2026-12", "inne", "../stocks-2026-12"])
def test_only_listed_studies_with_data_can_run(bench: Bench, study: str) -> None:
    if "/" in study:
        with pytest.raises(ValueError, match="study"):
            bench.ask(study)
    else:
        assert bench.ask(study).status is ResultStatus.REFUSED
    assert bench.launched == []


def test_platform_keeps_a_gigabyte(tmp_path: Path) -> None:
    bench = Bench(tmp_path, "--memory-mb", "2048")
    for free in (3071, None):
        bench.free = free
        assert bench.ask().status is ResultStatus.REFUSED
    assert bench.launched == []
    bench.free = 3072
    assert bench.ask().status is ResultStatus.ACCEPTED
    bench.lab.close()


def test_repeating_a_study_adds_no_trials_and_never_lowers_the_count(bench: Bench) -> None:
    bench.ask()
    earlier = bench.launched[0][bench.launched[0].index("--earlier-trials") + 1]
    assert earlier == "64"
    bench.finish()
    assert bench.view.trials == 91


def test_new_variants_from_the_register_raise_the_bar(bench: Bench) -> None:
    bench.lab.close()
    row = {"at": f.NOW.isoformat(), "key": "ab" * 32, "variant": "inny wariant"}
    with (bench.path / "lab" / "trials.jsonl").open("a", encoding="utf-8") as out:
        out.write(json.dumps(row) + "\n")
    bench.lab = bench.open()
    assert "65 wcześniejszych prób" in bench.ask().message
    bench.finish()
    assert bench.view.trials == 92


def test_different_rules_are_a_different_trial() -> None:
    config = load_stock_study(ROOT / "config/research/stocks-2026-12.yaml")
    keys = variant_keys(config)
    assert len(keys) == 27
    riskier = config.model_copy(update={"risk_per_trade_pct": config.risk_per_trade_pct * 2})
    assert set(variant_keys(riskier)).isdisjoint(keys)
    relabeled = config.model_copy(update={"card": "inna", "earlier_trials": 500})
    assert set(variant_keys(relabeled)) == set(keys)
    # Opis braku w danych to nie jest nowa próba.
    assert config.known_gaps
    assert variant_keys(config.model_copy(update={"known_gaps": ()})) == keys


def test_failed_and_interrupted_studies_say_so(bench: Bench) -> None:
    bench.ask()
    bench.finish(code=137)
    assert "Kod wyjścia 137" in bench.answer("req-1").message
    assert not bench.view.runs[0].ok

    bench.ask()
    bench.lab.close()
    bench.lab = bench.open()
    bench.lab.step()
    assert "Przerwane" in bench.view.runs[0].message


def test_free_memory_is_read_from_the_system(tmp_path: Path) -> None:
    info = tmp_path / "meminfo"
    info.write_text("MemTotal: 10240000 kB\nMemAvailable:    6144000 kB\n", encoding="ascii")
    assert available_memory_mb(info) == 6000
    assert available_memory_mb(tmp_path / "brak") is None


def test_full_disk_does_not_end_the_program(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def refuse(*_: object, **__: object) -> None:
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as full:
        full.setattr("aurex_bots.cli.stock_lab.write_atomic", refuse)
        full.setattr("aurex_bots.cli.stock_lab.publish", refuse)
        bench.clock.set(bench.clock.now() + timedelta(minutes=5))
        assert bench.lab.step() == "czeka na prośbę"
        bench.lab.close()
        bench.lab = bench.open()
        bench.ask()
        assert len(bench.launched) == 1
        bench.finish()
    bench.lab.close()
    bench.lab = bench.open()
    assert bench.ask().status is ResultStatus.ACCEPTED


def test_study_that_cannot_start_is_refused(bench: Bench) -> None:
    def refuse(argv: list[str], log: Path) -> FakeProcess:
        raise OSError(28, "No space left on device")

    bench.lab._launch = refuse  # type: ignore[assignment]
    result = bench.ask()
    assert result.status is ResultStatus.REFUSED
    assert "No space left" in result.message
