"""Bot na akcje na koncie paper: raz na sesję decyzja, a przez cały czas pilnowanie konta.

Decyzja zapada na danych do wczorajszego zamknięcia, a zlecenia idą kilka minut po otwarciu, tą
samą drogą co w backteście: strategia → :class:`PortfolioHost` → ``risk`` → zlecenie. Bot działa
przez :meth:`StockBot.tick`, wołane co kilkadziesiąt sekund. Każde wywołanie zaczyna od stanu konta
w Alpace, a nie od pamięci programu, więc start po awarii niczym się nie różni od zwykłej pracy.

Decyzję można powtórzyć w tej samej sesji: wyjścia, które się nie wykonały, wracają, a o wejściu
w daną spółkę ``risk`` decyduje raz na sesję. Dlatego przerwany proces po prostu zaczyna od nowa.
"""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import Callable, Collection, Mapping
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Self

from aurex_bots.core import (
    BotConfig,
    Clock,
    ConfigurationError,
    Direction,
    Initiator,
    IntentAction,
    KillSwitchLevel,
    OrderStatus,
    Severity,
)
from aurex_bots.core.enums import Lifecycle
from aurex_bots.core.money import ZERO
from aurex_bots.execution import OrderKind, OrderStore
from aurex_bots.integration.alpaca import (
    AlpacaDataClient,
    AlpacaError,
    AlpacaSession,
    AlpacaTradingClient,
)
from aurex_bots.ledger import BotLedger, EntryReport, Ledger
from aurex_bots.processing.stock_instrument import (
    VENUE,
    broker_symbol,
    domain_symbol,
    stock_id,
    stock_instrument,
)
from aurex_bots.processing.stock_panel import BoolArray, StockPanel, column_index
from aurex_bots.risk import RiskPolicy
from aurex_bots.stocks.account import StockAccount
from aurex_bots.stocks.book import Lot, Split, StockBook, new_york_day
from aurex_bots.stocks.lock import BOT_LOCK, ProcessLock
from aurex_bots.stocks.protection import StopKeeper
from aurex_bots.stocks.release import CHANNEL_FILE, LEDGER_FILE
from aurex_bots.strategies import Proposal
from aurex_bots.strategies.stocks import (
    StockDecision,
    StockHoldings,
    StockSignals,
    StockStrategy,
)
from aurex_bots.strategy_runtime import HostMemory
from aurex_bots.strategy_runtime.basket import BasketSettings, PortfolioHost
from aurex_bots.watchdog import Pulse, SqliteChannel, obey

#: Pierwsze minuty po otwarciu mają szerokie spready.
_AFTER_OPEN = timedelta(minutes=5)
#: Potem bot już nie kupuje: backtest zakłada cenę z otwarcia.
_ENTRY_WINDOW = timedelta(minutes=35)
#: Tyle przed zamknięciem sesji kończą się próby wyjścia, a stop schodzi przed splitem.
_BEFORE_CLOSE = timedelta(minutes=10)
#: Tyle przed otwarciem bot pobiera dane.
_PREPARE = timedelta(minutes=45)
#: Ile zlecenie czeka na wykonanie. Częściowo kupiona pozycja nie ma jeszcze stop-lossa.
_PATIENCE = {
    OrderKind.ENTRY: timedelta(minutes=10),
    OrderKind.EXIT: timedelta(minutes=2),
}
_PARTIAL_PATIENCE = timedelta(minutes=1)
#: Przerwa między próbami decyzji w oknie wejść i po nim.
_NEXT_TRY = timedelta(minutes=1)
_LATE_TRY = timedelta(minutes=5)
_LOAD_AGAIN = timedelta(minutes=5)
_SPLITS_FOR = timedelta(minutes=30)
_CALENDAR = timedelta(days=10)
_MAX_CLOCK_SKEW = timedelta(seconds=30)
FIRST_START = "pierwszy start, bot czeka na zgodę właściciela"
_SPLIT_TYPES = ("forward_split", "reverse_split", "stock_dividend")


@dataclass(frozen=True, slots=True)
class StockBotPlan:
    bot: BotConfig
    policy: RiskPolicy
    strategy: StockStrategy
    #: O ile procent od ceny rynku może odbiec cena wejścia; ta sama wartość co w badaniu.
    entry_limit_pct: Decimal
    fee_rate: Decimal

    def __post_init__(self) -> None:
        bot, strategy = self.bot, self.strategy
        if bot.lifecycle is not Lifecycle.PAPER:
            msg = f"Bot {bot.bot_id} jest na etapie {bot.lifecycle}, a nie paper"
            raise ConfigurationError(msg)
        if bot.venue != VENUE:
            msg = f"Bot {bot.bot_id} ma giełdę {bot.venue}, a nie {VENUE}"
            raise ConfigurationError(msg)
        if (bot.strategy, bot.strategy_version) != (strategy.name, strategy.version):
            msg = (
                f"Bot {bot.bot_id} wymaga {bot.strategy} {bot.strategy_version}, "
                f"a uruchomiono {strategy.name} {strategy.version}"
            )
            raise ConfigurationError(msg)


@dataclass(frozen=True, slots=True)
class StockData:
    """Dane do decyzji: wszystkie sesje przed dniem handlu."""

    panel: StockPanel
    eligible: BoolArray
    #: Spółki pominięte, bo Alpaca podała tylko ich ceny surowe.
    skipped: tuple[str, ...] = ()


#: Dzień handlu i spółki, które muszą być w tablicy, bo bot je trzyma.
type LoadStocks = Callable[[date, Collection[str]], StockData]


@dataclass(frozen=True, slots=True)
class _Prepared:
    day: date
    panel: StockPanel
    signals: StockSignals


class StockBot:
    def __init__(
        self,
        plan: StockBotPlan,
        *,
        trading: AlpacaTradingClient,
        data: AlpacaDataClient,
        load: LoadStocks,
        clock: Clock,
        directory: Path,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._plan = plan
        self._bot_id = plan.bot.bot_id
        self._trading = trading
        self._data = data
        self._load = load
        self._clock = clock
        self._started = clock.now()
        directory.mkdir(parents=True, exist_ok=True)
        self._lock = ProcessLock(
            directory / BOT_LOCK, busy=f"Bot {self._bot_id} już działa w katalogu {directory}"
        )
        with ExitStack() as opened:
            # Po nieudanym starcie program próbuje dalej, więc blokada nie może zostać.
            opened.callback(self._lock.close)
            self._channel = SqliteChannel(directory / CHANNEL_FILE)
            opened.callback(self._channel.close)
            self._orders = OrderStore(directory / "orders.sqlite")
            opened.callback(self._orders.close)
            self.ledger = Ledger(directory / LEDGER_FILE, clock)
            opened.callback(self.ledger.close)
            self.journal = BotLedger(self.ledger, self._bot_id, clock)
            self.book = StockBook(self._orders, self.journal, clock)
            self.account = StockAccount(
                bot_id=self._bot_id,
                trading=trading,
                data=data,
                book=self.book,
                clock=clock,
                sleep=sleep,
            )
            self._keeper = StopKeeper(self.account, self.book, clock)
            self._sessions: tuple[AlpacaSession, ...] = ()
            self._sessions_for: date | None = None
            self._splits: tuple[Split, ...] = ()
            self._splits_for: tuple[date, frozenset[str]] | None = None
            self._splits_at = self._started
            self._reported: tuple[str, ...] = ()
            self._prepared: _Prepared | None = None
            self._listed: frozenset[str] = frozenset()
            self._load_at = self._pass_at = self._started
            self.account.refresh()
            self.host = self._new_host(())
            if not self.journal.was_started():
                # Nowy bot albo utracony dziennik: bez zgody właściciela nie wolno mu kupować.
                self.host.kill_switch.pause_bot(
                    self._bot_id, trigger=FIRST_START, initiator=Initiator.RISK_ENGINE
                )
            self.journal.record_started(plan.bot, policy_version=plan.policy.version)
            opened.pop_all()

    @property
    def plan(self) -> StockBotPlan:
        return self._plan

    # --- sterowanie ----------------------------------------------------------------------

    def tick(self) -> None:
        """Jeden krok pracy. Błąd Alpaki przerywa krok; następny zaczyna od stanu konta."""
        self._obey()
        clock = self._trading.clock()
        now = self._clock.now()
        if abs(clock.timestamp - now) > _MAX_CLOCK_SKEW:
            msg = f"Zegar komputera różni się od zegara Alpaki o {abs(clock.timestamp - now)}"
            raise ConfigurationError(msg)
        current, following = self._around(now)
        self.account.refresh()
        if not self.account.symbols <= self._listed:
            # Pozycja otwarta poza botem: host musi ją znać, żeby ją policzyć i zamknąć.
            self.host = self._new_host(self._listed)
        self._load_splits(current.day, following.day, now)
        lots = self._reconcile(current.day, following.day)
        self.host.on_prices()
        self._cancel_late_orders(now)
        if clock.is_open:
            self._trade(current, lots, now)
        elif now >= following.opens_at - _PREPARE:
            self._prepare(following.day, now)
        if self.host.kill_switch.account_level is not KillSwitchLevel.FLATTEN:
            lots = self._lots(current.day)
            soon = now >= current.closes_at - _BEFORE_CLOSE
            splitting = {
                s.symbol for s in self._splits if soon and current.day < s.day <= following.day
            }
            self._keeper.keep(lots, removed=splitting, is_open=clock.is_open)
        self._pulse()

    def stop(self, reason: str, *, last_pulse: bool = True) -> None:
        """Planowe zatrzymanie. Pozycje zostają pod stop-lossami, które leżą w Alpace.

        ``last_pulse``: strażnik ma nie czekać na następne pulsy. Program, który działa dalej albo
        ma sam wstać, tego nie obiecuje, żeby jego awaria nie wyglądała na decyzję właściciela.
        """
        self.journal.record_stopped(reason)
        if last_pulse:
            self._pulse(stopped=True)

    def close(self) -> None:
        self._channel.close()
        self.ledger.close()
        self._orders.close()
        self._lock.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    # --- kalendarz i splity ----------------------------------------------------------------

    def _around(self, now: datetime) -> tuple[AlpacaSession, AlpacaSession]:
        """Ostatnia rozpoczęta sesja i następna."""
        today = new_york_day(now)
        if self._sessions_for != today:
            self._sessions = self._trading.calendar(today - _CALENDAR, today + _CALENDAR)
            self._sessions_for = today
        started = [s for s in self._sessions if s.opens_at <= now]
        ahead = [s for s in self._sessions if s.opens_at > now]
        if not started or not ahead:
            msg = f"Kalendarz giełdy nie obejmuje sesji wokół {today}"
            raise ConfigurationError(msg)
        return started[-1], ahead[0]

    def _before(self, day: date) -> date:
        return max(s.day for s in self._sessions if s.day < day)

    def _load_splits(self, day: date, following: date, now: datetime) -> None:
        """Bez aktualnej listy splitów stop miałby złą cenę, więc brak odpowiedzi przerywa krok."""
        first = self.book.first_day()
        symbols = frozenset(self.book.lots((), day)) | self.account.symbols
        if first is None or not symbols:
            self._splits, self._splits_for = (), None
            return
        wanted = (day, symbols)
        if self._splits_for == wanted and now - self._splits_at < _SPLITS_FOR:
            return
        found = self._data.corporate_actions(
            sorted(symbols), first - _CALENDAR, following + _CALENDAR, types=_SPLIT_TYPES
        )
        self._splits = tuple(
            Split(a.symbol, a.day, a.ratio) for a in found if a.ratio is not None and a.ratio != 1
        )
        self._splits_for, self._splits_at = wanted, now

    def _reconcile(self, day: date, following: date) -> dict[str, Lot]:
        self.account.explain(self._lots(day))
        lots = self._lots(day)
        self.account.reconcile(
            lots,
            self.book.lots(self._splits, self._before(day)),
            self.book.lots(self._splits, following),
        )
        if self.account.mismatches != self._reported:
            self._reported = self.account.mismatches
            self.journal.record_mismatch(self._reported)
        return lots

    def _lots(self, day: date) -> dict[str, Lot]:
        """Pozycje bota. Bez ułamków, które po splicie Alpaca wypłaciła w gotówce."""
        lots = self.book.lots(self._splits, day)
        return {s: x for s, x in lots.items() if x.quantity >= 1 or self.account.held(s) > 0}

    # --- decyzje sesji ---------------------------------------------------------------------

    def _trade(self, session: AlpacaSession, lots: Mapping[str, Lot], now: datetime) -> None:
        if self.host.pending:
            self.host.work()
            return
        flattening = self.host.kill_switch.account_level is KillSwitchLevel.FLATTEN
        if flattening or now < session.opens_at + _AFTER_OPEN:
            return
        if self.journal.has_session(session.day) or self.account.working():
            return
        loaded = self._prepared is not None and self._prepared.day == session.day
        if now < self._pass_at or not self._prepare(session.day, now):
            return
        if not loaded:
            # Pobieranie trwa minuty: w tym czasie mogła przyjść blokada albo zadziałać stop.
            now = self._clock.now()
            self._obey()
            self.account.refresh()
            lots = self._lots(session.day)
        in_window = now < session.opens_at + _ENTRY_WINDOW
        self._pass_at = now + (_NEXT_TRY if in_window else _LATE_TRY)
        self._decide(session, lots, now)

    def _prepare(self, day: date, now: datetime) -> bool:
        """Dane i sygnały na sesję ``day``. Nieudane pobranie bot ponawia po kilku minutach."""
        if self._prepared is not None and self._prepared.day == day:
            return True
        if now < self._load_at or self.journal.has_session(day):
            return False
        held = frozenset(self._lots(day))
        try:
            data = self._load(day, held)
            last, expected = data.panel.days[-1], self._before(day)
            if last != expected:
                msg = f"dane kończą się {last}, a ostatnia sesja była {expected}"
                raise ConfigurationError(msg)
        except (AlpacaError, ConfigurationError) as exc:
            self._load_at = now + _LOAD_AGAIN
            self._alert("brak danych do decyzji", f"brak danych na {day}: {exc}")
            return False
        signals = self._plan.strategy.prepare(data.panel, data.eligible)
        self._prepared = _Prepared(day, data.panel, signals)
        self.host = self._new_host(data.panel.symbols)
        self._report_gaps(data, held)
        return True

    def _report_gaps(self, data: StockData, held: Collection[str]) -> None:
        if data.skipped:
            names = ", ".join(data.skipped)
            self._alert("pominięte spółki", f"brak cen skorygowanych, pomijam: {names}")
        priced = {
            s
            for s, close in zip(data.panel.symbols, data.panel.close[-1], strict=True)
            if close > 0
        }
        if silent := sorted(set(held) - priced):
            text = f"brak ceny z ostatniej sesji: {', '.join(silent)}. Bot ich dziś nie sprzeda, "
            self._alert("pozycje bez ceny", text + "chroni je tylko stop-loss")

    def _decide(self, session: AlpacaSession, lots: Mapping[str, Lot], now: datetime) -> None:
        if self._prepared is None:
            return
        panel, day = self._prepared.panel, session.day
        decision = self._prepared.signals.decide(len(panel.days) - 1, self._holdings(panel, lots))
        exits = {
            stock_id(panel.symbols[c]): Proposal(action=IntentAction.CLOSE, rationale=reason)
            for c, reason in decision.exits.items()
            # Pozycja z tej sesji nie ma jeszcze żadnego zamknięcia, więc nie ma też sygnału.
            if panel.symbols[c] in lots and lots[panel.symbols[c]].opened < day
        }
        in_window = now < session.opens_at + _ENTRY_WINDOW
        entries, waiting = self._entries(decision, session) if in_window else ({}, False)
        if exits and now >= session.closes_at - _BEFORE_CLOSE:
            names = ", ".join(sorted(broker_symbol(i) for i in exits))
            self._alert("niewykonane wyjścia", f"do końca sesji nie sprzedano: {names}")
            exits = {}
        if exits or entries:
            self.host.on_proposals({**exits, **entries}, tuple(entries))
            self.host.work()
        elif not waiting:
            self.host.on_proposals({}, ())
            body = {"data_until": panel.days[-1].isoformat(), "positions": sorted(lots)}
            report, problem = None, ""
            try:
                report = self._entry_report(decision, panel, session)
            except Exception as exc:  # wyjaśnienie dla panelu nie może zatrzymać bota
                problem = type(exc).__name__
            self.journal.record_session(day, body, entries=report)
            if problem:
                text = f"nie udało się policzyć powodu zakupów ({problem}), bot pracuje dalej"
                self._alert("brak powodu zakupów", text)

    def _entries(
        self, decision: StockDecision, session: AlpacaSession
    ) -> tuple[dict[str, Proposal], bool]:
        """Wejścia z normalnym kwotowaniem i to, czy któreś jeszcze na nie czeka."""
        if self._prepared is None or self.host.kill_switch.is_bot_blocked(self._bot_id):
            return {}, False
        symbols = self._prepared.panel.symbols
        tried = self.journal.entries_tried(session.opens_at)
        wanted = [(stock_id(symbols[e.column]), e) for e in decision.entries]
        wanted = [(i, e) for i, e in wanted if i not in tried]
        self.account.watch([broker_symbol(i) for i, _ in wanted])
        ready = {}
        for instrument_id, entry in wanted:
            if self.account.tradable(instrument_id):
                share = Decimal(repr(entry.stop_share))
                ready[instrument_id] = Proposal(
                    action=IntentAction.OPEN,
                    direction=Direction.LONG,
                    stop_loss=self.account.market(instrument_id).mid * (1 - share),
                    rationale=entry.rationale,
                )
        return ready, len(ready) < len(wanted)

    def _entry_report(
        self, decision: StockDecision, panel: StockPanel, session: AlpacaSession
    ) -> EntryReport | None:
        """Co się stało z każdym sygnałem tej sesji. Liczone z zapisów, więc także po restarcie."""
        scan = decision.scan
        if scan is None:
            return None
        decided = self.journal.entry_decisions(session.opens_at)
        chosen = {stock_id(panel.symbols[e.column]) for e in decision.entries}
        # Kupionej spółki strategia nie wymienia już jako sygnału, bo bot ją trzyma.
        signals = {stock_id(panel.symbols[c]) for c in scan.signals} | decided.keys()
        fates: Counter[str] = Counter()
        for instrument_id in signals:
            if instrument_id in decided:
                fates[self._fate(decided[instrument_id])] += 1
            elif instrument_id in chosen:
                fates["not_tried"] += 1
            elif scan.rising_market:  # przy zamkniętym filtrze strategia w ogóle nie wybiera
                fates["no_room"] += 1
        return EntryReport(
            rising_market=scan.rising_market,
            basket=scan.basket,
            signals=len(signals),
            blocked=self.host.kill_switch.is_bot_blocked(self._bot_id),
            **fates,
        )

    def _fate(self, decision_id: str | None) -> str:
        """Pole :class:`EntryReport`, do którego trafia sygnał po decyzji ``risk``."""
        if decision_id is None:
            return "over_limits"
        order = self.book.entry_for(decision_id)
        if order is None:
            return "not_tried"  # program przerwał pracę między zgodą a zleceniem
        if order.filled > 0:
            return "bought"
        return "refused" if order.status is OrderStatus.REJECTED else "unfilled"

    def _holdings(self, panel: StockPanel, lots: Mapping[str, Lot]) -> StockHoldings:
        """Stan po zamknięciu poprzedniej sesji, liczony tak samo jak w backteście."""
        columns = column_index(panel.symbols)
        closings = self.book.closings(self._splits, panel.days[-1])

        def closes_since(day: date) -> int:
            return sum(d >= day for d in panel.days)

        return StockHoldings(
            held={columns[s]: closes_since(lot.opened) for s, lot in lots.items() if s in columns},
            stopped={
                columns[s]: closes_since(c.day)
                for s, c in closings.items()
                if c.by_stop and s in columns and s not in lots
            },
        )

    def _cancel_late_orders(self, now: datetime) -> None:
        for tracked in self.account.working():
            limit = _PATIENCE[tracked.kind]
            if tracked.status is OrderStatus.PARTIALLY_FILLED:
                limit = _PARTIAL_PATIENCE
            if now - tracked.order.created_at >= limit:
                self.account.cancel(tracked)

    # --- wnętrze ---------------------------------------------------------------------------

    def _new_host(self, symbols: Collection[str]) -> PortfolioHost:
        """Host na spółki tej sesji. Limity i blokady odtwarza z dziennika, jak po restarcie."""
        known = sorted({*symbols, *self.account.symbols})
        self._listed = frozenset(known)
        instruments = {
            i.instrument_id: i for i in (stock_instrument(s, self._plan.fee_rate) for s in known)
        }
        listed = tuple(domain_symbol(s) for s in known)
        return PortfolioHost(
            bot=self._plan.bot.model_copy(update={"instruments": listed}),
            instruments=instruments,
            policy=self._plan.policy,
            settings=BasketSettings(self._plan.entry_limit_pct, trim_above=Decimal(1)),
            port=self.account,
            clock=self._clock,
            trade_from=self._started,
            journal=self.journal,
            memory=self._memory(),
            before_order=self._obey,
        )

    def _memory(self) -> HostMemory:
        now = self._clock.now()
        midnight = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        baseline = self.journal.baseline()
        # Bot, który nie widział początku dnia, liczy stratę od wczorajszego zamknięcia.
        day, start = midnight, self.account.state.last_equity
        if baseline is not None and baseline.day == midnight:
            start = baseline.day_start_equity
        known = start > 0
        # Zapisany szczyt ma pierwszeństwo: po zgodzie na spadek jest niższy niż wczorajszy kapitał.
        peak = start if baseline is None else baseline.peak
        if known and (baseline is None or baseline.day != midnight):
            # Od razu, bo host zapisuje dopiero zmianę, a szczyt musi przetrwać awarię.
            self.journal.save_baseline(day, start, peak)
        return HostMemory(
            day=day if known else None,
            day_start_equity=start if known else ZERO,
            peak=peak,
            kill_switch_events=self.journal.kill_switch_events(),
            order_times=self.journal.order_times(now - timedelta(minutes=1)),
        )

    def _obey(self) -> None:
        obey(self._channel, self._bot_id, self.host.kill_switch, self.journal)

    def _alert(self, name: str, message: str) -> None:
        self.journal.record_alert(name, Severity.WARN, message)

    def _pulse(self, *, stopped: bool = False) -> None:
        self._channel.send_pulse(
            Pulse(
                bot_id=self._bot_id,
                sent_at=self._clock.now(),
                level=self.host.kill_switch.account_level,
                rejections_in_row=self.book.rejections_in_row(),
                mismatches=self.account.mismatches,
                stopped=stopped,
            )
        )


__all__ = ["LoadStocks", "StockBot", "StockBotPlan", "StockData"]
