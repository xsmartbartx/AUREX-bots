"""Komenda ``stocks watchdog``: niezależny strażnik bota na akcje, w osobnym procesie.

Z opcją ``--requests`` strażnik sam czyta prośby z konsoli, więc pauza i wyłącznik działają także
wtedy, gdy program bota nie działa.
"""

from __future__ import annotations

import argparse
import sqlite3
from pathlib import Path

from aurex_bots.cli.context import Context
from aurex_bots.cli.loop import run_loop
from aurex_bots.cli.observe import Observer
from aurex_bots.cli.stocks import block_command, open_trading
from aurex_bots.control import (
    WATCHDOG_LEDGER,
    WATCHDOG_VIEW,
    ControlAction,
    ControlRequest,
    Desk,
    LedgerCopy,
    RequestBox,
    ResultBox,
    Verifier,
    WatchdogView,
    publish,
)
from aurex_bots.core import AurexBotsError, KillSwitchLevel, Severity
from aurex_bots.monitoring import Reading
from aurex_bots.monitoring.messages import watchdog_messages
from aurex_bots.risk import load_bot_config
from aurex_bots.stocks import (
    WATCHDOG_FILE,
    StockWatchdog,
    last_release,
    load_stock_watchdog,
)
from aurex_bots.watchdog import Alert, WatchdogLimits

_STEP_S = 30.0
#: Odstęp między próbami zapisania blokady z konsoli.
_RETRY_S = 5.0
#: Najdłuższa przerwa strażnika na zdjęcie blokady przez program bota.
_HANDOVER_S = 90.0
_LEVELS = {
    ControlAction.PAUSE: KillSwitchLevel.PAUSE_BOT,
    ControlAction.KILL: KillSwitchLevel.FLATTEN,
}
_ACTIONS = frozenset({*_LEVELS, ControlAction.RELEASE})


class _Console:
    """Strona strażnika w rozmowie z konsolą: prośby na wejściu, stan dla panelu na wyjściu."""

    def __init__(self, args: argparse.Namespace, ctx: Context, dog: StockWatchdog) -> None:
        self._ctx = ctx
        self._dog = dog
        self._view = Path(args.view)
        directory = Path(args.dir) / dog.bot_id
        self._desk = Desk(
            source="watchdog",
            target=dog.bot_id,
            actions=_ACTIONS,
            requests=RequestBox(Path(args.requests)),
            results=ResultBox(self._view / "results"),
            journal=dog.journal,
            verifier=Verifier(Path(args.control_key)),
            clock=ctx.clock,
            released_at=lambda: last_release(directory, dog.bot_id, ctx.clock),
        )
        self._copy = LedgerCopy(directory / WATCHDOG_FILE, self._view / WATCHDOG_LEDGER)
        self._broken = False
        #: Prośba o zdjęcie blokady, na czas której strażnik oddaje swój dziennik.
        self.handover: ControlRequest | None = None

    def tick(self) -> bool:
        """``True``: przyszła blokada i strażnik ma ją sprawdzić od razu."""
        hurry = False
        for request in self._desk.take():
            if request.action is ControlAction.RELEASE:
                # Przekazanie zamyka dziennik, więc niezapisana blokada by w nim zginęła.
                if (problem := self._dog.journal.flush()) is not None:
                    text = f"strażnik nie może pisać na dysku ({problem}), więc blokada zostaje"
                    self._desk.refuse(request, text)
                else:
                    self.handover = request
                continue
            hurry = True
            try:
                self._dog.forward(block_command(request, _LEVELS[request.action]))
                self._desk.done(request, "Strażnik zna blokadę i dopilnuje, żeby zadziałała.")
            except (AurexBotsError, sqlite3.Error, OSError) as exc:
                text = f"Strażnik zna blokadę, ale nie może jej zapisać: {exc}. Próbuje dalej."
                self._desk.retry(request, text, after_s=_RETRY_S)
        return hurry

    def publish(self, message: str) -> None:
        """Panel jest dodatkiem: pełny dysk albo brak katalogu nie zatrzymuje strażnika."""
        view = WatchdogView(
            at=self._ctx.clock.now(),
            message=message,
            bot_works=self._dog.bot_works(),
            silence_seconds=max(0, int(self._dog.silence().total_seconds())),
            level=self._dog.kill_switch.account_level.name,
        )
        try:
            publish(self._view, WATCHDOG_VIEW, view)
            self._copy.refresh()
            self._broken = False
        except (sqlite3.Error, OSError) as exc:
            if not self._broken:
                self._ctx.echo(f"Stan dla panelu: zapis się nie udał ({exc}), pilnuję dalej")
            self._broken = True


def cmd_stocks_watchdog(args: argparse.Namespace, ctx: Context) -> int:
    bot_id, limits = load_bot_config(args.bot).bot_id, load_stock_watchdog(args.limits)
    deadline = None if args.seconds is None else ctx.monotonic() + args.seconds
    while True:
        left = None if deadline is None else max(0.0, deadline - ctx.monotonic())
        release = _guard(args, ctx, bot_id, limits, left)
        if release is None:
            return 0
        _wait_for_release(ResultBox(Path(args.view) / "results"), release, ctx)


def _guard(
    args: argparse.Namespace,
    ctx: Context,
    bot_id: str,
    limits: WatchdogLimits,
    seconds: float | None,
) -> ControlRequest | None:
    """Pilnuje konta do zatrzymania albo do prośby o zdjęcie blokady, którą wtedy zwraca."""
    started = ctx.clock.now()

    unsent: list[str] = []

    def alert(item: Alert) -> None:
        mark = "ALARM" if item.severity is Severity.ERROR else item.severity.value
        ctx.echo(f"{ctx.clock.now():%d.%m %H:%M:%S} UTC {mark} {item.message}")
        unsent.append(item.message)

    with (
        StockWatchdog(
            bot_id=bot_id,
            limits=limits,
            client=open_trading(args, ctx),
            clock=ctx.clock,
            directory=Path(args.dir) / bot_id,
            alert=alert,
        ) as dog,
        Observer(
            ctx,
            secrets=args.alerts,
            optional=args.alerts_optional,
            metrics=args.metrics,
            role="watchdog",
            bot_id=bot_id,
            title=f"Strażnik bota {bot_id} (konto paper)",
            ledger=dog.ledger,
            describe=watchdog_messages("USD"),
            readings=lambda: _readings(dog),
            since=started,
        ) as observer,
    ):
        console = None if args.requests is None else _Console(args, ctx, dog)
        dog.record(Severity.INFO, "strażnik uruchomiony")
        ctx.echo(f"Strażnik bota {bot_id} pilnuje konta paper. Zatrzymanie: Ctrl+C")

        def step() -> str:
            try:
                dog.step()
            except (sqlite3.Error, OSError) as exc:
                return f"Błąd: {exc}. Próbuję dalej."
            finally:
                if console is not None:
                    console.publish(_status(dog))
            return _status(dog)

        def between() -> bool:
            # Zwykle alarmy wychodzą z dziennika. Przy pełnym dysku wysyłamy je z pominięciem.
            if unsent and dog.journal.problem is not None:
                observer.shout("\n".join(unsent))
            unsent.clear()
            observer.tick()
            return console is not None and console.tick()

        def until() -> str | None:
            waits = console is not None and console.handover is not None
            return "właściciel zdejmuje blokadę" if waits else None

        reason = run_loop(ctx, step, every_s=_STEP_S, seconds=seconds, between=between, until=until)
        dog.record(Severity.WARN, f"strażnik zatrzymany: {reason}")
        observer.tick()
    ctx.echo(f"Strażnik zatrzymany: {reason}")
    return None if console is None else console.handover


def _wait_for_release(results: ResultBox, request: ControlRequest, ctx: Context) -> None:
    """Strażnik wraca po odpowiedzi bota, a bez niej najpóźniej po półtorej minuty."""
    deadline = ctx.monotonic() + _HANDOVER_S
    while ctx.monotonic() < deadline:
        for result in results.results():
            answers = result.source == "bot" and result.request_id == request.request_id
            if answers and result.is_final:
                return
        ctx.sleep(1.0)


def _status(dog: StockWatchdog) -> str:
    if dog.bot_works():
        text = "bot działa"
    else:
        text = "bot jest wyłączony" if dog.bot_is_off() else "bot milczy"
    level = dog.kill_switch.account_level
    return text if level is KillSwitchLevel.NONE else f"{text}, blokada konta {level.name}"


def _readings(dog: StockWatchdog) -> list[Reading]:
    readings = [
        Reading("aurex_bot_silence_seconds", dog.silence().total_seconds()),
        Reading("aurex_kill_switch_level", dog.kill_switch.account_level),
    ]
    if dog.last is not None:
        readings += [
            Reading("aurex_equity", dog.last.equity or 0),
            Reading("aurex_exposure", dog.last.exposure or 0),
            Reading("aurex_unprotected_positions", len(dog.last.unprotected)),
        ]
    return readings


__all__ = ["cmd_stocks_watchdog"]
