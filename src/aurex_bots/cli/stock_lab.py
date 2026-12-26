"""Komenda ``stocks lab``: badania na prośbę z konsoli, jedno naraz (ADR-B13).

Program nie ma kluczy ani sieci. Uruchamia tylko karty z listy, dopisuje ich warianty do rejestru
prób, zanim zacznie liczyć, a liczbę prób w ocenie może tylko podnieść. Zakres dat pochodzi z karty
w obrazie, więc okresu zamrożonego nie da się stąd zbadać.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from pathlib import Path
from typing import Self

from pydantic import Field, TypeAdapter, ValidationError

from aurex_bots.cli.context import Context
from aurex_bots.cli.loop import run_loop
from aurex_bots.control import (
    LAB_TARGET,
    LAB_VIEW,
    ControlAction,
    ControlRequest,
    Desk,
    LabView,
    RequestBox,
    ResultBox,
    StudyOption,
    StudyRun,
    Verifier,
    publish,
    read_small,
    write_atomic,
)
from aurex_bots.core import ConfigurationError
from aurex_bots.core.config import load_yaml
from aurex_bots.core.models import DomainModel
from aurex_bots.core.types import Identifier
from aurex_bots.ledger import BotLedger, Ledger
from aurex_bots.quant_lab.stock_study import StockStudyConfig, load_stock_study
from aurex_bots.stocks import ProcessLock

_POLL_S = 1.0
_PUBLISH_S = 30.0
_KEEP_RUNS = 20
#: Tyle pamięci serwera musi zostać platformie po odjęciu limitu badania.
_RESERVE_MB = 1024
_RUNS_FILE = "runs.json"
_TRIALS_FILE = "trials.jsonl"
_LOG_FILE = "log.txt"
_runs = TypeAdapter(tuple[StudyRun, ...])
#: To, co nie zmienia wyniku wariantu, tylko jego ocenę albo opis.
_NOT_RULES = {
    "card",
    "strategies",
    "earlier_trials",
    "cscv_blocks",
    "bootstrap_samples",
    "bootstrap_seed",
    "criteria",
    "known_gaps",
}


class ListedStudy(DomainModel):
    name: Identifier
    title: str = Field(min_length=1)
    #: Warianty zbadane, zanim powstał rejestr.
    trials: int = Field(ge=0)
    finished_on: date
    verdict: str = Field(min_length=1)
    report: str
    obstacle: str | None = None


class StudyList(DomainModel):
    studies: tuple[ListedStudy, ...] = Field(min_length=1)


def load_study_list(path: Path) -> StudyList:
    try:
        return StudyList.model_validate(load_yaml(path, what="listy badań"))
    except ValidationError as exc:
        msg = f"Lista badań {path} jest niepoprawna: {exc}"
        raise ConfigurationError(msg) from exc


# --- rejestr prób -------------------------------------------------------------------------------


def variant_keys(config: StockStudyConfig) -> dict[str, str]:
    """Skrót reguł każdego wariantu i jego opis. Inny okres albo koszty to inna próba."""
    rules = config.model_dump(mode="json", exclude=_NOT_RULES)
    found = {}
    for plan in config.strategies:
        for params in plan.variants():
            body = [plan.name, plan.version, params.model_dump(mode="json"), rules]
            text = json.dumps(body, sort_keys=True, ensure_ascii=False)
            found[hashlib.sha256(text.encode()).hexdigest()] = f"{plan.name}: {plan.label(params)}"
    return found


class TrialRegister:
    """Warianty zbadane na tym serwerze i te sprzed rejestru. Plik tylko rośnie."""

    def __init__(self, path: Path, *, elsewhere: int, known: set[str]) -> None:
        """``elsewhere``: próby spoza akcji. ``known``: skróty zbadanych już wariantów."""
        self._path = path
        self._elsewhere = elsewhere
        self._keys = set(known)
        if path.is_file():
            for line in path.read_text(encoding="utf-8").splitlines():
                self._keys.add(json.loads(line)["key"])

    @property
    def total(self) -> int:
        return self._elsewhere + len(self._keys)

    def add(self, variants: dict[str, str], at: datetime) -> None:
        new = {k: v for k, v in variants.items() if k not in self._keys}
        if not new:
            return
        with self._path.open("a", encoding="utf-8") as out:
            for key, label in new.items():
                row = {"at": at.isoformat(), "key": key, "variant": label}
                out.write(json.dumps(row, ensure_ascii=False) + "\n")
        self._keys |= set(new)

    def earlier(self, variants: dict[str, str]) -> int:
        """Próby spoza badania, które ocena dolicza do jego własnych wariantów."""
        return self._elsewhere + len(self._keys - set(variants))


def available_memory_mb(path: Path = Path("/proc/meminfo")) -> int | None:
    """Pamięć, którą serwer może jeszcze oddać; ``None``, gdy system jej nie podaje."""
    try:
        for line in path.read_text(encoding="ascii").splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) // 1024
    except (OSError, ValueError):
        return None
    return None


# --- program ------------------------------------------------------------------------------------


@dataclass(slots=True)
class _Job:
    request: ControlRequest
    run: StudyRun
    process: subprocess.Popen[bytes]


type Launch = Callable[[list[str], Path], subprocess.Popen[bytes]]


def _launch(argv: list[str], log: Path) -> subprocess.Popen[bytes]:
    code = "from aurex_bots.cli.main import main_entry; main_entry()"
    with log.open("wb") as out:
        return subprocess.Popen(  # noqa: S603 - stałe polecenie, nazwa badania z listy
            [sys.executable, "-c", code, *argv], stdout=out, stderr=subprocess.STDOUT
        )


class StudyLab:
    def __init__(
        self,
        args: argparse.Namespace,
        ctx: Context,
        *,
        launch: Launch = _launch,
        memory: Callable[[], int | None] = available_memory_mb,
    ) -> None:
        self._args = args
        self._ctx = ctx
        self._launch = launch
        self._memory = memory
        self._listed = {s.name: s for s in load_study_list(args.catalog).studies}
        self._configs = {
            name: load_stock_study(args.research / f"{name}.yaml")
            for name, study in self._listed.items()
            if study.obstacle is None
        }
        self._home = Path(args.lab)
        self._reports = self._home / "reports"
        self._reports.mkdir(parents=True, exist_ok=True)
        self._lock = ProcessLock(self._home / "lab.lock", busy="Program badań już działa")
        self._ledger = Ledger(self._home / "lab.sqlite", ctx.clock)
        self._desk = Desk(
            source="lab",
            target=LAB_TARGET,
            actions=frozenset({ControlAction.BACKTEST}),
            requests=RequestBox(Path(args.requests)),
            results=ResultBox(self._home / "results"),
            journal=BotLedger(self._ledger, LAB_TARGET, ctx.clock),
            verifier=Verifier(self._home),  # badania nie mają podpisu
            clock=ctx.clock,
        )
        self._disk_full = False
        self._variants = {name: variant_keys(c) for name, c in self._configs.items()}
        self._register = TrialRegister(
            self._home / _TRIALS_FILE,
            elsewhere=sum(s.trials for s in self._listed.values() if s.name not in self._configs),
            known={key for keys in self._variants.values() for key in keys},
        )
        self._copy_published()
        self._runs = self._load_runs()
        self._job: _Job | None = None
        self._publish_at = ctx.monotonic()

    def _copy_published(self) -> None:
        """Raporty badań z komputera właściciela, żeby panel miał co pokazać od pierwszego dnia."""
        for study in self._listed.values():
            source = Path(self._args.published) / study.report
            if source.is_file():
                with self._saving():
                    write_atomic(self._reports / study.report, source.read_bytes())

    @contextmanager
    def _saving(self) -> Iterator[None]:
        """Pełny dysk to komunikat, a nie koniec programu: Docker mógłby go już nie podnieść."""
        try:
            yield
        except OSError as exc:
            if not self._disk_full:
                self._ctx.echo(f"Zapis się nie udał ({exc}), czekam na miejsce na dysku")
            self._disk_full = True
        else:
            self._disk_full = False

    def _load_runs(self) -> tuple[StudyRun, ...]:
        content = read_small(self._home / _RUNS_FILE, 1024 * 1024)
        try:
            runs = () if content is None else _runs.validate_json(content)
        except ValidationError:
            runs = ()
        # Badanie bez końca przerwał restart programu.
        now = self._ctx.clock.now()
        broken = {"finished_at": now, "message": "Przerwane przez restart programu."}
        return tuple(r if r.finished_at else r.model_copy(update=broken) for r in runs)

    # --- pętla ---------------------------------------------------------------------------

    def step(self) -> str:
        changed = False
        for request in self._desk.take():
            self._start(request)
            changed = True
        if self._job is not None and self._job.process.poll() is not None:
            self._finish(self._job)
            changed = True
        if changed or self._ctx.monotonic() >= self._publish_at:
            self._publish()
        return "czeka na prośbę" if self._job is None else f"liczy {self._job.run.study}"

    def _start(self, request: ControlRequest) -> None:
        study = request.study or ""
        if (obstacle := self._obstacle(study)) is not None:
            self._desk.refuse(request, obstacle)
            return
        now, variants = self._ctx.clock.now(), self._variants[study]
        earlier = self._register.earlier(variants)
        try:
            self._register.add(variants, now)
        except OSError as exc:
            self._desk.refuse(request, f"nie udało się dopisać prób do rejestru: {exc}")
            return
        report = f"{study}-{now:%Y%m%d-%H%M%S}.md"
        argv = ["stocks", "backtest", "--study", str(self._args.research / f"{study}.yaml")]
        argv += ["--history", str(self._args.history), "--out", str(self._reports / report)]
        argv += ["--policy", str(self._args.policy), "--fees", str(self._args.fees)]
        argv += ["--earlier-trials", str(earlier)]
        try:
            process = self._launch(argv, self._home / _LOG_FILE)
        except OSError as exc:
            self._desk.refuse(request, f"nie udało się uruchomić badania: {exc}")
            return
        run = StudyRun(study=study, started_at=now, report=report)
        self._job = _Job(request, run, process)
        self._save_runs((run, *self._runs))
        self._desk.accept(request, f"Badanie ruszyło. Ocena doliczy {earlier} wcześniejszych prób.")
        self._ctx.echo(f"Badanie {study}, prób razem: {self._register.total}")

    def _obstacle(self, study: str) -> str | None:
        if self._job is not None:
            return f"Trwa badanie {self._job.run.study}. Jedno naraz."
        listed = self._listed.get(study)
        if listed is None:
            return "Nie ma takiego badania na liście."
        if listed.obstacle is not None:
            return listed.obstacle
        if not Path(self._args.history).is_file():
            return "Na serwerze nie ma pliku z historią cen."
        return self._too_little_memory(self._args.memory_mb)

    def _too_little_memory(self, limit: int) -> str | None:
        if not limit:
            return None
        free = self._memory()
        if free is None:
            return "Nie wiadomo, ile pamięci ma serwer, więc badanie nie rusza."
        if free - limit >= _RESERVE_MB:
            return None
        return (
            f"Serwer ma {free} MB wolnej pamięci, a badanie może zająć {limit} MB. "
            f"Platformie musi zostać co najmniej {_RESERVE_MB} MB."
        )

    def _finish(self, job: _Job) -> None:
        self._job = None
        report = self._reports / (job.run.report or "")
        ok = job.process.returncode == 0 and report.is_file()
        if ok:
            message = "Wynik jest w raporcie."
            self._desk.done(job.request, message)
        else:
            message = f"Kod wyjścia {job.process.returncode}. {self._last_line()}".strip()
            self._desk.refuse(job.request, message)
        ended = {
            "finished_at": self._ctx.clock.now(),
            "ok": ok,
            "message": message,
            "report": job.run.report if ok else None,
        }
        self._save_runs((job.run.model_copy(update=ended), *self._runs[1:]))

    def _last_line(self) -> str:
        try:
            with (self._home / _LOG_FILE).open("rb") as log:
                log.seek(0, 2)
                log.seek(max(0, log.tell() - 2000))
                lines = log.read().decode("utf-8", errors="replace").split("\n")
        except OSError:
            return ""
        return next((s.strip()[:300] for s in reversed(lines) if s.strip()), "")

    def _save_runs(self, runs: tuple[StudyRun, ...]) -> None:
        self._runs = runs[:_KEEP_RUNS]
        with self._saving():
            write_atomic(self._home / _RUNS_FILE, _runs.dump_json(self._runs))

    def _publish(self) -> None:
        self._publish_at = self._ctx.monotonic() + (_POLL_S * 5 if self._job else _PUBLISH_S)
        current = None
        if self._job is not None:
            current = self._job.run.model_copy(update={"message": self._last_line()})
        finished = [r for r in self._runs if r.finished_at is not None]
        published = [
            StudyRun(
                study=s.name,
                started_at=datetime.combine(s.finished_on, time(), UTC),
                finished_at=datetime.combine(s.finished_on, time(), UTC),
                ok=True,
                message=f"{s.verdict} Badanie z komputera właściciela.",
                report=s.report if (self._reports / s.report).is_file() else None,
            )
            for s in self._listed.values()
        ]
        view = LabView(
            at=self._ctx.clock.now(),
            studies=tuple(self._option(s) for s in self._listed.values()),
            current=current,
            runs=(*finished, *published),
            trials=self._register.total,
        )
        with self._saving():
            publish(self._home, LAB_VIEW, view)

    def _option(self, study: ListedStudy) -> StudyOption:
        obstacle = study.obstacle
        if obstacle is None and not Path(self._args.history).is_file():
            obstacle = "Na serwerze nie ma pliku z historią cen."
        return StudyOption(
            name=study.name, title=study.title, variants=study.trials, obstacle=obstacle
        )

    def close(self) -> None:
        if self._job is not None:
            self._job.process.terminate()
            self._job.process.wait(timeout=30)
        self._ledger.close()
        self._lock.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


def cmd_stocks_lab(args: argparse.Namespace, ctx: Context) -> int:
    with StudyLab(args, ctx) as lab:
        ctx.echo("Program badań czeka na prośby z konsoli.")
        reason = run_loop(ctx, lab.step, every_s=_POLL_S, seconds=args.seconds)
    ctx.echo(f"Program badań zatrzymany: {reason}")
    return 0


__all__ = [
    "StudyLab",
    "TrialRegister",
    "available_memory_mb",
    "cmd_stocks_lab",
    "load_study_list",
    "variant_keys",
]
