"""Komenda ``stocks service``: bot na akcje, którego włącza i wyłącza konsola (ADR-B13).

Program działa bez przerwy, a bot w nim tylko wtedy, gdy chce tego właściciel. Co sekundę czyta
prośby z konsoli, co 30 sekund prowadzi bota i publikuje stan dla panelu. Zatrzymany bot niczego nie
kupuje, a jego stop-lossy zostają w Alpace.
"""

from __future__ import annotations

import argparse
import sqlite3
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Self

from aurex_bots.cli.context import Context
from aurex_bots.cli.loop import run_loop
from aurex_bots.cli.observe import Observer, loss_pct
from aurex_bots.cli.stock_bot import TICK_S, bot_observer, bot_status, open_bot
from aurex_bots.cli.stocks import block_command, key_hint, liquidation_text, release_reason
from aurex_bots.control import (
    BOT_LEDGER,
    BOT_VIEW,
    SAFE_ACTIONS,
    AccountView,
    BenchmarkView,
    BlockView,
    BotView,
    ControlAction,
    ControlRequest,
    Desk,
    LedgerCopy,
    LimitView,
    MarketView,
    OrderView,
    PositionView,
    RequestBox,
    ResultBox,
    RunState,
    Verifier,
    publish,
    read_wanted,
    save_wanted,
)
from aurex_bots.core import AurexBotsError, ConfigurationError, KillSwitchLevel
from aurex_bots.core.money import ZERO
from aurex_bots.integration.alpaca import (
    AlpacaApiError,
    AlpacaDataClient,
    AlpacaError,
    AlpacaOrder,
    AlpacaPosition,
    AlpacaTradingClient,
    read_keys,
)
from aurex_bots.ledger import BotLedger, EventKind, Ledger
from aurex_bots.processing.stock_instrument import stock_id
from aurex_bots.quant_lab.stock_study import load_stock_study
from aurex_bots.risk import effective_limits, load_bot_config, load_policy
from aurex_bots.stocks import (
    CHANNEL_FILE,
    LEDGER_FILE,
    BotRelease,
    LiquidationStatus,
    ProcessLock,
    StockBot,
    last_release,
    liquidate,
    read_memory,
)
from aurex_bots.watchdog import Pulse, SqliteChannel

_POLL_S = 1.0
_PUBLISH_S = 30.0
#: Przerwa po odmowie dostępu i po nieudanym starcie.
_AFTER_REFUSAL_S = 300.0
_OPEN_AGAIN_S = 60.0
#: Tyle bot czeka, aż strażnik odda swój dziennik na czas zdjęcia blokady.
_HANDOVER_S = 45.0
_BENCHMARK_S = 3600.0
#: Odstęp między próbami pauzy, zatrzymania i wyłącznika, które się nie udały.
_RETRY_S = 30.0
_UNAUTHORIZED = 401
_HUNDRED = Decimal(100)
_CENT = Decimal("0.01")
SERVICE_FILE = "service.sqlite"
_WANTED_FILE = "wanted.json"
_ACTIONS = frozenset(ControlAction) - {ControlAction.BACKTEST}
_KEEPS_CLOSING = (
    "Bot i strażnik próbują dalej. Możesz też uruchomić na serwerze /opt/aurex-bots/kill.sh."
)
#: Te prośby działają także w środku kilkuminutowego pobierania danych.
_URGENT = frozenset({ControlAction.PAUSE, ControlAction.KILL, ControlAction.START})
#: Te zamykają bota, więc przerywają pobieranie. Podpisana prośba nie doczekałaby jego końca.
_INTERRUPTING = frozenset({ControlAction.STOP, ControlAction.RELEASE})
#: Błędy, po których program zostaje i próbuje dalej.
_EXPECTED = (AurexBotsError, OSError, sqlite3.Error)


_NAMES = {
    ControlAction.PAUSE: "pauza",
    ControlAction.KILL: "wyłącznik",
    ControlAction.STOP: "zatrzymanie bota",
}


class _Superseded(Exception):  # noqa: N818 - to nie błąd, tylko nowsza decyzja właściciela
    """W trakcie zdejmowania blokady przyszła nowsza."""


class _Interrupted(Exception):  # noqa: N818 - to nie błąd, tylko prośba właściciela
    """Pobieranie danych przerwane, bo bot i tak zaraz się zamknie."""


@dataclass(frozen=True, slots=True)
class _Session:
    bot: StockBot
    observer: Observer


class BotService:
    def __init__(self, args: argparse.Namespace, ctx: Context) -> None:
        self._args = args
        self._ctx = ctx
        self._config = load_bot_config(args.bot)
        self._bot_id = self._config.bot_id
        self._policy = load_policy(args.policy)
        self._study = load_stock_study(args.study)
        self._directory = Path(args.dir) / self._bot_id
        self._directory.mkdir(parents=True, exist_ok=True)
        self._view = Path(args.view)
        self._lock = ProcessLock(
            self._directory / "service.lock", busy=f"Program bota {self._bot_id} już działa"
        )
        self._ledger = Ledger(self._directory / SERVICE_FILE, ctx.clock)
        self._desk = Desk(
            source="bot",
            target=self._bot_id,
            actions=_ACTIONS,
            requests=RequestBox(Path(args.requests)),
            results=ResultBox(self._view / "results"),
            journal=BotLedger(self._ledger, self._bot_id, ctx.clock),
            verifier=Verifier(Path(args.control_key)),
            clock=ctx.clock,
            released_at=lambda: last_release(self._directory, self._bot_id, ctx.clock),
        )
        self._copy = LedgerCopy(self._directory / LEDGER_FILE, self._view / BOT_LEDGER)
        self._wanted = read_wanted(self._directory / _WANTED_FILE)
        self._session: _Session | None = None
        self._trouble = ""
        self._ticking = False
        #: Prośby odebrane w trakcie pobierania danych, do wykonania po jego przerwaniu.
        self._queue: list[ControlRequest] = []
        self._broken: set[str] = set()
        self._tick_at = self._open_at = self._publish_at = self._benchmark_at = ctx.monotonic()
        self._pulse_at = self._tick_at
        #: Najbliższy odczyt konta dla panelu, gdy Alpaca odrzuciła klucze.
        self._look_at = self._publish_at
        self._last = BotView(
            at=ctx.clock.now(),
            bot_id=self._bot_id,
            strategy=self._config.strategy,
            strategy_version=self._config.strategy_version,
            lifecycle=self._config.lifecycle.value,
            state=RunState.STOPPED,
            message="bot jest zatrzymany",
        )
        self._handlers: dict[ControlAction, Callable[[ControlRequest], None]] = {
            ControlAction.PAUSE: self._pause,
            ControlAction.KILL: self._kill,
            ControlAction.STOP: self._stop,
            ControlAction.START: self._start,
            ControlAction.RELEASE: self._release,
        }

    # --- pętla ---------------------------------------------------------------------------

    def step(self) -> str:
        now = self._ctx.monotonic
        # Prośby, które przyszły w trakcie poprzednich, mają pierwszeństwo przed krokiem bota.
        while requests := [*self._queue, *self._desk.take()]:
            self._queue = []
            self._serve(requests)
        if self._wanted and self._session is None and now() >= self._open_at:
            self._reopen()
        if self._session is not None and now() >= self._tick_at:
            self._tick(self._session)
        if self._session is None and now() >= self._pulse_at:
            self._pulse_at = now() + TICK_S
            self._guarded("Puls dla strażnika", self._pulse)
        if now() >= self._publish_at:
            self._publish()
        if self._session is not None:
            self._session.observer.tick()
        return self._line()

    def _serve(self, requests: Iterable[ControlRequest]) -> None:
        for request in requests:
            self._ctx.echo(f"Prośba z konsoli: {request.action.value}, {request.actor}")
            try:
                self._handlers[request.action](request)
            except _EXPECTED as exc:
                self._failed(request, exc)
            self._publish_at = self._look_at = self._ctx.monotonic()

    def _failed(self, request: ControlRequest, exc: Exception) -> None:
        text = self._explain(exc)
        if request.action not in SAFE_ACTIONS:
            self._desk.refuse(request, f"nie udało się: {text}")
            return
        after_s = _AFTER_REFUSAL_S if _is_refusal(exc) else _RETRY_S
        if request.action is ControlAction.KILL:
            text = f"Zamykanie trwa, ale na razie się nie udaje: {text}. {_KEEPS_CLOSING}"
        else:
            text = f"Na razie się nie udało: {text}. Bot próbuje dalej."
        self._desk.retry(request, text, after_s=after_s)

    def _between_batches(self) -> None:
        """W trakcie pobierania danych. Bot przeczyta blokadę, zanim podejmie decyzję."""
        self._serve(self._desk.take(_URGENT))
        self._queue += self._desk.take(_INTERRUPTING)
        if self._queue:
            raise _Interrupted
        if self._ctx.monotonic() >= self._publish_at:
            self._publish()

    def _line(self) -> str:
        if self._trouble:
            return f"Błąd: {self._trouble}. Próbuję dalej."
        return "bot zatrzymany" if self._session is None else bot_status(self._session.bot)

    def _tick(self, session: _Session) -> None:
        if self._ticking:
            return  # prośba przyszła w trakcie kroku, który sam odczyta blokadę
        pause = TICK_S
        self._ticking = True
        try:
            session.bot.tick()
            self._trouble = ""
        except _Interrupted:
            pause = 0.0
        except (AlpacaError, ConfigurationError) as exc:
            self._trouble = self._explain(exc)
            if _is_refusal(exc):
                pause = _AFTER_REFUSAL_S
        except _EXPECTED as exc:
            # Nieudany zapis urywa krok w środku. Nowy bot zaczyna od stanu konta w Alpace.
            self._trouble = f"bot przerwał pracę: {self._explain(exc)}"
            self._session = None
            self._open_at = self._ctx.monotonic() + _OPEN_AGAIN_S
            session.observer.close()
            session.bot.close()
        finally:
            self._ticking = False
        self._tick_at = self._ctx.monotonic() + pause

    def _open(self) -> _Session:
        ctx, args = self._ctx, self._args
        started = ctx.clock.now()
        bot = open_bot(args, ctx, study=self._study, between=self._between_batches)
        try:
            observer = bot_observer(args, ctx, bot, since=started)
        except BaseException:
            bot.close()
            raise
        self._session = _Session(bot, observer)
        self._tick_at = ctx.monotonic()
        return self._session

    def _reopen(self) -> None:
        """Bot miał działać przed restartem programu albo przed zdjęciem blokady."""
        try:
            self._open()
            self._trouble = ""
        except (AurexBotsError, OSError, sqlite3.Error) as exc:
            self._trouble = f"bot nie wstał: {self._explain(exc)}"
            again = _AFTER_REFUSAL_S if _is_refusal(exc) else _OPEN_AGAIN_S
            self._open_at = self._ctx.monotonic() + again

    def _close_session(self, reason: str) -> None:
        if self._session is None:
            return
        session, self._session = self._session, None
        try:
            session.bot.stop(reason, last_pulse=False)
            session.observer.tick()
        finally:
            session.observer.close()
            session.bot.close()

    def _pulse(self) -> None:
        """Puls programu bez bota: „wyłączony przez właściciela" albo żaden.

        Bot, który miał działać, a nie wstał, ma dla strażnika milczeć. Dlatego zostaje wtedy jego
        ostatni puls, a jeśli mówił o planowym zatrzymaniu, przestaje obowiązywać.
        """
        with SqliteChannel(self._directory / CHANNEL_FILE, timeout_s=_POLL_S) as channel:
            last = channel.last_pulse(self._bot_id)
            if self._wanted and (last is None or not last.stopped):
                return
            now = self._ctx.clock.now()
            last = last or Pulse(bot_id=self._bot_id, sent_at=now, level=KillSwitchLevel.NONE)
            state = {"sent_at": now, "stopped": False, "waiting": not self._wanted}
            channel.send_pulse(last.model_copy(update=state))

    def _set_wanted(self, *, running: bool) -> None:
        self._wanted = running
        save_wanted(self._directory / _WANTED_FILE, running=running)

    def close(self, reason: str = "program zatrzymany") -> None:
        """Bot, który miał działać, wstanie razem z programem."""
        self._guarded("Dziennik bota", lambda: self._close_session(reason))
        self._publish()
        self._ledger.close()
        self._lock.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    # --- prośby zmniejszające ryzyko --------------------------------------------------------

    def _pause(self, request: ControlRequest) -> None:
        self._block(request, KillSwitchLevel.PAUSE_BOT)
        if self._session is None:
            self._desk.done(
                request, "Zapisane. Bot jest zatrzymany, a po starcie nie będzie kupował."
            )
            return
        self._tick(self._session)
        self._desk.done(request, "Bot nie otwiera nowych pozycji. Stop-lossy w Alpace działają.")

    def _stop(self, request: ControlRequest) -> None:
        # Najpierw zatrzymanie, bo przy pełnym dysku zapis się nie uda i prośba wróci.
        self._wanted = False
        self._trouble = ""
        self._close_session(f"konsola: {request.actor}")
        self._set_wanted(running=False)
        self._desk.done(request, "Bot zatrzymany. Pozycje i stop-lossy zostają w Alpace.")

    def _kill(self, request: ControlRequest) -> None:
        """Ta sama droga co ``stocks kill``: blokada dla bota, a pozycje zamyka wprost Alpaca."""
        try:
            self._block(request, KillSwitchLevel.FLATTEN)
        except _EXPECTED as exc:
            self._ctx.echo(f"Nie udało się zapisać blokady ({exc}). Zamykam pozycje mimo to.")
        self._desk.accept(request, "Zamykam pozycje i anuluję zlecenia.")
        client = self._trading()
        result = liquidate(client, sleep=self._ctx.sleep, monotonic=self._ctx.monotonic)
        text = " ".join(liquidation_text(result))
        self._tick_at = self._ctx.monotonic()
        if result.status is LiquidationStatus.INCOMPLETE:
            self._desk.retry(request, f"Zamykanie trwa. {text} {_KEEPS_CLOSING}", after_s=_RETRY_S)
        elif result.status is LiquidationStatus.QUEUED:
            self._desk.done(
                request, f"{text} Strażnik sprawdzi to po otwarciu i zablokuje nowe zlecenia."
            )
        else:
            client.suspend_trading(suspended=True)
            self._desk.done(request, f"{text} Nowe zlecenia są zablokowane.")

    def _block(self, request: ControlRequest, level: KillSwitchLevel) -> None:
        command = block_command(request, level)
        with SqliteChannel(self._directory / CHANNEL_FILE, timeout_s=_POLL_S) as channel:
            channel.send_command(command)

    # --- prośby zwiększające ryzyko -----------------------------------------------------------

    def _start(self, request: ControlRequest) -> None:
        if self._session is not None:
            self._desk.done(request, "Bot już działa.")
            return
        session = self._open()
        self._set_wanted(running=True)
        self._trouble = ""
        self._tick(session)
        if session.bot.host.kill_switch.is_bot_blocked(self._bot_id):
            text = "Bot działa, ale nie kupuje, bo trzyma go blokada. Zdejmuje się ją osobno."
        else:
            text = "Bot działa i może kupować w najbliższej sesji."
        self._desk.done(request, text)

    def _release(self, request: ControlRequest) -> None:
        try:
            self._lift(request)
        except _Superseded as exc:
            self._desk.refuse(request, f"Przerwane, bo później przyszła nowsza prośba: {exc}.")

    def _yield_to_newer(self, request: ControlRequest) -> None:
        if (newer := self._desk.newer_block(request)) is not None:
            raise _Superseded(_NAMES[newer.action])

    def _lift(self, request: ControlRequest) -> None:
        if not (self._directory / LEDGER_FILE).is_file():
            # Dziennik zakłada bot przy pierwszym starcie. Odblokowanie samego konta nic by nie
            # dało: strażnik pamięta swoją blokadę i zaraz założyłby ją znowu.
            text = (
                "Bot nie był jeszcze uruchomiony, blokada zostaje. Najpierw użyj „Uruchom bota”: "
                "pierwszy start niczego nie kupi. Potem zdejmij blokadę."
            )
            self._desk.refuse(request, text)
            return
        self._desk.accept(request, "Czekam, aż strażnik odda swój dziennik.")
        self._close_session("zdejmowanie blokady")
        self._open_at = self._ctx.monotonic()
        client = self._trading()
        account = client.account()
        limit = effective_limits(self._config.risk, self._policy.limits).bot_max_drawdown_pct
        released = False
        with self._hold_journals(request) as release:
            blockade = release.blockade(account.equity, max_drawdown_pct=limit)
            if blockade is not None:
                if blockade.flattens and (client.positions() or client.open_orders()):
                    text = "Na koncie zostały pozycje albo zlecenia. Najpierw użyj wyłącznika."
                    self._desk.refuse(request, text)
                    return
                if blockade.after_drawdown and not _consents(request, blockade.drawdown_pct):
                    self._desk.refuse(
                        request,
                        f"Kapitał jest o {blockade.drawdown_pct:.1f}% niższy niż szczyt. "
                        "Zdjęcie blokady wymaga zgody na dokładnie taki spadek.",
                    )
                    return
                source = f"hasło w konsoli, {request.actor}"
                if (trigger := release.newer_block(request.issued_at)) is not None:
                    raise _Superseded(trigger)
                self._yield_to_newer(request)
                release.release(
                    blockade,
                    reason=release_reason(blockade, source),
                    decided_at=request.issued_at,
                )
                released = True
        # Konto na końcu: gdyby coś wcześniej zawiodło, Alpaca dalej odrzuca nowe zlecenia.
        self._yield_to_newer(request)
        if account.trade_suspended_by_user:
            client.suspend_trading(suspended=False)
        elif not released:
            text = "Nie ma blokady do zdjęcia. Pauza po dziennej stracie mija sama."
            self._desk.done(request, text)
            return
        after = "Bot wraca do pracy." if self._wanted else "Bot jest zatrzymany, uruchom go osobno."
        self._desk.done(request, f"Blokada zdjęta. {after}")

    def _hold_journals(self, request: ControlRequest) -> BotRelease:
        """Strażnik widzi tę samą prośbę i na chwilę zwalnia swój dziennik."""
        deadline = self._ctx.monotonic() + _HANDOVER_S
        while True:
            self._yield_to_newer(request)
            try:
                return BotRelease(self._directory, self._bot_id, self._ctx.clock)
            except ConfigurationError:
                if self._ctx.monotonic() >= deadline:
                    raise
                self._ctx.sleep(_POLL_S)

    # --- stan dla panelu ----------------------------------------------------------------------

    def _publish(self) -> None:
        now = self._ctx.monotonic()
        self._publish_at = now + _PUBLISH_S
        try:
            if now >= self._look_at:
                self._last = self._look()
            else:
                self._last = self._last.model_copy(update={"at": self._ctx.clock.now()})
        except _EXPECTED as exc:
            # Stare dane zostają razem z godziną odczytu, więc panel pokaże, że są stare.
            self._last = self._last.model_copy(
                update={
                    "at": self._ctx.clock.now(),
                    "state": RunState.TROUBLE,
                    "message": self._explain(exc),
                }
            )
            if _is_refusal(exc):
                self._look_at = now + _AFTER_REFUSAL_S
        self._guarded("Stan dla panelu", lambda: publish(self._view, BOT_VIEW, self._last))
        self._guarded("Kopia dziennika", self._copy.refresh)

    def _look(self) -> BotView:
        client, ctx = self._trading(), self._ctx
        clock, account = client.clock(), client.account()
        positions = client.positions()
        orders = [o for top in client.open_orders() for o in top.flat() if not o.is_final]
        limits = effective_limits(self._config.risk, self._policy.limits)
        memory = read_memory(
            self._directory,
            self._bot_id,
            ctx.clock,
            account.equity,
            max_drawdown_pct=limits.bot_max_drawdown_pct,
        )
        session = self._session
        if self._trouble:
            state, message = RunState.TROUBLE, self._trouble
        elif session is None:
            state, message = RunState.STOPPED, "bot jest zatrzymany"
        else:
            state, message = RunState.RUNNING, _panel_message(session.bot)
        return BotView(
            at=ctx.clock.now(),
            bot_id=self._bot_id,
            strategy=self._config.strategy,
            strategy_version=self._config.strategy_version,
            lifecycle=self._config.lifecycle.value,
            state=state,
            message=message,
            account=AccountView(
                equity=account.equity,
                cash=account.cash,
                day_start=memory.day_start,
                peak=memory.peak,
                suspended=account.trade_suspended_by_user,
                read_at=ctx.clock.now(),
            ),
            market=MarketView(
                is_open=clock.is_open, next_open=clock.next_open, next_close=clock.next_close
            ),
            positions=tuple(_position(p, orders) for p in positions),
            orders=tuple(_order(o) for o in orders),
            limits=self._limits(account.equity, memory.day_start, memory.peak, positions, orders),
            blocks=tuple(
                BlockView(level=b.level.name, trigger=b.trigger, since=b.since, until=b.until)
                for b in memory.blocks
            ),
            mismatches=() if session is None else session.bot.account.mismatches,
            drawdown_pct=memory.drawdown_pct,
            needs_consent=memory.needs_consent,
            benchmark=self._benchmark(account.equity),
        )

    def _limits(
        self,
        equity: Decimal,
        day_start: Decimal,
        peak: Decimal,
        positions: tuple[AlpacaPosition, ...],
        orders: list[AlpacaOrder],
    ) -> tuple[LimitView, ...]:
        account, bot = self._policy.limits, effective_limits(self._config.risk, self._policy.limits)
        value: dict[str, Decimal] = {p.symbol: abs(p.market_value or ZERO) for p in positions}
        groups: dict[frozenset[str], Decimal] = {}
        for symbol, amount in value.items():
            members = frozenset(self._policy.group_of(stock_id(symbol)))
            groups[members] = groups.get(members, ZERO) + amount
        risks = [
            max(ZERO, p.avg_entry_price - stop) * abs(p.qty)
            for p in positions
            if (stop := _stop(p.symbol, orders)[0]) is not None
        ]
        recent = 0
        if self._session is not None:
            since = self._ctx.clock.now() - timedelta(minutes=1)
            recent = len(self._session.bot.journal.order_times(since))
        day, fall = loss_pct(day_start, equity), loss_pct(peak, equity)
        rows = (
            ("Strata dzienna bota", day, bot.bot_daily_loss_pct, "%"),
            ("Strata dzienna konta", day, account.account_daily_loss_pct, "%"),
            ("Spadek od szczytu, bot", fall, bot.bot_max_drawdown_pct, "%"),
            ("Spadek od szczytu, konto", fall, account.account_max_drawdown_pct, "%"),
            (
                "Wszystkie pozycje do kapitału",
                _pct(sum(value.values(), start=ZERO), equity),
                bot.max_effective_leverage * _HUNDRED,
                "%",
            ),
            (
                "Największa spółka",
                _pct(max(groups.values(), default=ZERO), equity),
                account.max_instrument_exposure_pct,
                "%",
            ),
            (
                "Największe ryzyko do stop-lossa",
                _pct(max(risks, default=ZERO), equity),
                bot.risk_per_trade_pct,
                "%",
            ),
            (
                "Zlecenia w ostatniej minucie",
                Decimal(recent),
                Decimal(bot.max_orders_per_minute),
                "",
            ),
        )
        return tuple(
            LimitView(name=name, used=used.quantize(_CENT), limit=limit, unit=unit)
            for name, used, limit, unit in rows
        )

    def _benchmark(self, equity: Decimal) -> BenchmarkView | None:
        """Wynik bota obok trzymania indeksu od pierwszego dnia bota."""
        if self._ctx.monotonic() < self._benchmark_at:
            return self._last.benchmark
        self._benchmark_at = self._ctx.monotonic() + _BENCHMARK_S
        path = self._directory / LEDGER_FILE
        if not path.is_file():
            return None
        with Ledger(path, self._ctx.clock) as ledger:
            first = next(ledger.events(EventKind.DAY_STARTED, bot_id=self._bot_id), None)
        if first is None:
            return None
        symbol, since = self._study.market_symbol, first.occurred_at.date()
        try:
            change = index_change_pct(self._data(), symbol, since, self._ctx.clock.now().date())
        except (AlpacaError, ConfigurationError):
            return self._last.benchmark
        if change is None:
            return self._last.benchmark
        start = Decimal(first.body["equity"])
        return BenchmarkView(
            symbol=symbol,
            since=since,
            bot_pct=_gain_pct(start, equity).quantize(_CENT),
            index_pct=change.quantize(_CENT),
        )

    # --- drobiazgi ------------------------------------------------------------------------------

    def _trading(self) -> AlpacaTradingClient:
        """Za każdym razem z plików, więc nowe klucze działają bez restartu programu."""
        return self._ctx.trading_factory(read_keys(self._args.secrets)).hurry()

    def _data(self) -> AlpacaDataClient:
        return self._ctx.data_factory(read_keys(self._args.secrets))

    def _explain(self, exc: Exception) -> str:
        hint = key_hint(self._args, exc)
        return str(exc) if hint is None else f"{exc}. {hint}"

    def _guarded(self, what: str, action: Callable[[], None]) -> None:
        """Panel jest dodatkiem: pełny dysk albo brak katalogu nie zatrzymuje bota."""
        try:
            action()
            self._broken.discard(what)
        except (OSError, sqlite3.Error) as exc:
            if what not in self._broken:
                self._broken.add(what)
                self._ctx.echo(f"{what}: zapis się nie udał ({exc}), bot pracuje dalej")


def index_change_pct(
    data: AlpacaDataClient, symbol: str, since: date, today: date
) -> Decimal | None:
    """Zmiana ceny z dywidendami od zamknięcia przed ``since`` do teraz."""
    bars = [
        bar
        for page in data.daily_bars(
            [symbol], since - timedelta(days=10), today - timedelta(days=1), adjustment="all"
        )
        for bar in page
    ]
    before = [Decimal(str(b.close)) for b in bars if b.day < since]
    if not before:
        return None
    last = Decimal(str(bars[-1].close))
    quote = data.latest_quotes([symbol]).get(symbol)
    if quote is not None and quote.bid > 0 and quote.ask > 0:
        last = (quote.bid + quote.ask) / 2
    return (last / before[-1] - 1) * _HUNDRED


def _gain_pct(start: Decimal, equity: Decimal) -> Decimal:
    return (equity / start - 1) * _HUNDRED if start > 0 else ZERO


def _pct(amount: Decimal, equity: Decimal) -> Decimal:
    return amount / equity * _HUNDRED if equity > 0 else ZERO


def _is_refusal(exc: Exception) -> bool:
    return isinstance(exc, AlpacaApiError) and exc.status == _UNAUTHORIZED


def _consents(request: ControlRequest, drawdown_pct: Decimal) -> bool:
    given = request.drawdown_consent
    return given is not None and f"{given:.1f}" == f"{drawdown_pct:.1f}"


def _stop(symbol: str, orders: list[AlpacaOrder]) -> tuple[Decimal | None, Decimal]:
    """Najniższa cena działających stop-lossów i liczba akcji, które obejmują."""
    stops = [
        o
        for o in orders
        if o.symbol == symbol and o.side == "sell" and o.type == "stop" and o.status != "held"
    ]
    prices = [o.stop_price for o in stops if o.stop_price is not None]
    return min(prices, default=None), sum((o.remaining for o in stops), start=ZERO)


def _panel_message(bot: StockBot) -> str:
    """Pozycje, zlecenia i blokady panel pokazuje osobno, świeżo odczytane z konta."""
    if bot.account.mismatches:
        return f"konto różni się od dziennika bota: {'; '.join(bot.account.mismatches)}"
    return "prowadzi konto według reguł strategii"


def _position(position: AlpacaPosition, orders: list[AlpacaOrder]) -> PositionView:
    stop, protected = _stop(position.symbol, orders)
    return PositionView(
        symbol=position.symbol,
        quantity=position.qty,
        entry=position.avg_entry_price,
        price=position.current_price,
        value=position.market_value,
        stop=stop,
        protected=protected,
    )


def _order(order: AlpacaOrder) -> OrderView:
    return OrderView(
        symbol=order.symbol,
        side=order.side,
        type=order.type,
        quantity=order.remaining,
        price=order.stop_price or order.limit_price,
        status=order.status,
        submitted_at=order.submitted_at,
    )


def cmd_stocks_service(args: argparse.Namespace, ctx: Context) -> int:
    with BotService(args, ctx) as service:
        ctx.echo("Program bota działa na koncie paper i czeka na prośby z konsoli.")
        reason = run_loop(ctx, service.step, every_s=_POLL_S, seconds=args.seconds)
    ctx.echo(f"Program zatrzymany: {reason}. Stop-lossy zostają w Alpace.")
    return 0


__all__ = ["BotService", "cmd_stocks_service", "index_change_pct"]
