"""Stan programów dla panelu: małe pliki JSON, które bot, strażnik i program badań publikują.

Konsola tylko je czyta. Kwoty idą jako tekst, więc panel pokazuje dokładnie to, co widział bot.
"""

from __future__ import annotations

import contextlib
import json
import sqlite3
from datetime import date
from decimal import Decimal
from enum import StrEnum
from pathlib import Path

from pydantic import Field, ValidationError

from aurex_bots.control.box import read_small, write_atomic
from aurex_bots.core.models import DomainModel
from aurex_bots.core.types import UtcDatetime

BOT_VIEW = "bot.json"
WATCHDOG_VIEW = "watchdog.json"
LAB_VIEW = "lab.json"
#: Adresat próśb o badanie; reszta idzie do bota.
LAB_TARGET = "lab"
BOT_LEDGER = "bot-ledger.sqlite"
WATCHDOG_LEDGER = "watchdog-ledger.sqlite"
_MAX_BYTES = 512 * 1024


class RunState(StrEnum):
    RUNNING = "running"
    STOPPED = "stopped"
    #: Program działa, ale ostatni krok się nie udał, np. Alpaca nie odpowiada.
    TROUBLE = "trouble"


class AccountView(DomainModel):
    equity: Decimal
    cash: Decimal
    #: Kapitał z początku dnia, od którego liczy się dzienny limit.
    day_start: Decimal
    peak: Decimal
    suspended: bool
    read_at: UtcDatetime


class MarketView(DomainModel):
    is_open: bool
    next_open: UtcDatetime
    next_close: UtcDatetime


class PositionView(DomainModel):
    symbol: str
    quantity: Decimal
    entry: Decimal
    price: Decimal | None = None
    value: Decimal | None = None
    #: Najniższy działający stop-loss i liczba akcji, które obejmują stopy.
    stop: Decimal | None = None
    protected: Decimal = Decimal(0)


class OrderView(DomainModel):
    symbol: str
    side: str
    type: str
    quantity: Decimal
    price: Decimal | None = None
    status: str
    submitted_at: UtcDatetime


class LimitView(DomainModel):
    name: str
    used: Decimal
    limit: Decimal
    unit: str = "%"

    @property
    def share(self) -> Decimal:
        """Wykorzystanie limitu, od 0 do 1 i więcej."""
        return self.used / self.limit if self.limit > 0 else Decimal(1)


class BlockView(DomainModel):
    level: str
    trigger: str
    since: UtcDatetime
    #: ``None``: blokada bez terminu, którą zdejmuje tylko właściciel.
    until: UtcDatetime | None = None


class BenchmarkView(DomainModel):
    """Bot i trzymanie indeksu od tego samego dnia, w procentach."""

    symbol: str
    since: date
    bot_pct: Decimal
    index_pct: Decimal


class BotView(DomainModel):
    at: UtcDatetime
    bot_id: str
    strategy: str
    strategy_version: str
    lifecycle: str
    state: RunState
    message: str
    account: AccountView | None = None
    market: MarketView | None = None
    positions: tuple[PositionView, ...] = ()
    orders: tuple[OrderView, ...] = ()
    limits: tuple[LimitView, ...] = ()
    blocks: tuple[BlockView, ...] = ()
    mismatches: tuple[str, ...] = ()
    drawdown_pct: Decimal = Decimal(0)
    #: Zdjęcie blokady wymaga osobnej zgody na spadek od szczytu.
    needs_consent: bool = False
    benchmark: BenchmarkView | None = None


class WatchdogView(DomainModel):
    at: UtcDatetime
    message: str
    bot_works: bool
    silence_seconds: int = Field(ge=0)
    level: str


class StudyRun(DomainModel):
    study: str
    started_at: UtcDatetime
    finished_at: UtcDatetime | None = None
    ok: bool = False
    message: str = ""
    #: Nazwa pliku raportu w katalogu raportów.
    report: str | None = None


class StudyOption(DomainModel):
    name: str
    title: str
    #: Warianty, które każde nowe uruchomienie dopisuje do rejestru prób.
    variants: int = Field(ge=0)
    #: Dlaczego tego badania nie da się uruchomić na serwerze; ``None``, gdy się da.
    obstacle: str | None = None


class LabView(DomainModel):
    at: UtcDatetime
    studies: tuple[StudyOption, ...] = ()
    #: Trwające badanie; ``None``, gdy program czeka.
    current: StudyRun | None = None
    #: Zakończone, od najnowszego.
    runs: tuple[StudyRun, ...] = ()
    #: Liczba prób, które program badań doliczył do tej pory.
    trials: int = 0


def publish(directory: Path, name: str, view: DomainModel) -> None:
    write_atomic(directory / name, view.model_dump_json().encode())


def read_view[View: DomainModel](directory: Path, name: str, model: type[View]) -> View | None:
    """``None``, gdy programu jeszcze nie było albo pliku nie da się odczytać."""
    content = read_small(directory / name, _MAX_BYTES)
    if content is None:
        return None
    try:
        return model.model_validate_json(content)
    except ValidationError:
        return None


class LedgerCopy:
    """Kopia dziennika dla panelu, robiona tylko wtedy, gdy przybył wpis.

    Panel nie otwiera oryginału, więc nie może go zablokować ani popsuć.
    """

    def __init__(self, source: Path, target: Path) -> None:
        self._source = source
        self._target = target
        self._copied = -1

    def refresh(self) -> None:
        if not self._source.is_file():
            return
        with contextlib.closing(
            sqlite3.connect(f"{self._source.resolve().as_uri()}?mode=ro", uri=True)
        ) as db:
            last = int(db.execute("SELECT COALESCE(MAX(seq), 0) FROM events").fetchone()[0])
            if last == self._copied and self._target.is_file():
                return
            self._target.parent.mkdir(parents=True, exist_ok=True)
            draft = self._target.with_name(f".{self._target.name}")
            draft.unlink(missing_ok=True)
            with contextlib.closing(sqlite3.connect(draft)) as copy:
                db.backup(copy)
        draft.replace(self._target)
        self._copied = last


def save_wanted(path: Path, *, running: bool) -> None:
    """Czy bot ma działać; przeżywa restart kontenera."""
    write_atomic(path, json.dumps({"running": running}).encode())


def read_wanted(path: Path) -> bool:
    """Bez czytelnego pliku bot stoi: uruchomić go może tylko właściciel."""
    content = read_small(path, 1024)
    if content is None:
        return False
    try:
        saved = json.loads(content)
    except ValueError:
        return False
    return isinstance(saved, dict) and saved.get("running") is True


__all__ = [
    "BOT_LEDGER",
    "BOT_VIEW",
    "LAB_TARGET",
    "LAB_VIEW",
    "WATCHDOG_LEDGER",
    "WATCHDOG_VIEW",
    "AccountView",
    "BenchmarkView",
    "BlockView",
    "BotView",
    "LabView",
    "LedgerCopy",
    "LimitView",
    "MarketView",
    "OrderView",
    "PositionView",
    "RunState",
    "StudyOption",
    "StudyRun",
    "WatchdogView",
    "publish",
    "read_view",
    "read_wanted",
    "save_wanted",
]
