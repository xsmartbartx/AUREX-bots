"""Prowadzi jednego bota: świeca → strategia → intencja → ``risk`` → zlecenie.

Host nie zna silnika wykonawczego. Backtest, paper i live podstawiają własny
:class:`ExecutionPort`, więc droga od sygnału do zlecenia jest wszędzie ta sama, a każde
zlecenie powstaje wyłącznie z zaakceptowanej :class:`RiskDecision` (ADR-B06).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Protocol

from aurex_bots.core import (
    BotConfig,
    Candle,
    Clock,
    ConfigurationError,
    Direction,
    Instrument,
    IntentAction,
    KillSwitchEvent,
    KillSwitchLevel,
    MarketSnapshot,
    Order,
    PositionIntent,
    RiskDecision,
)
from aurex_bots.core.money import ZERO
from aurex_bots.core.types import new_id
from aurex_bots.risk import (
    AccountRiskState,
    BotRiskState,
    KillSwitch,
    PositionState,
    RiskEngine,
    RiskPolicy,
)
from aurex_bots.strategies import Proposal, Strategy, StrategyContext

_RATE_WINDOW = timedelta(minutes=1)
#: Tyle czasu ma zlecenie zamykające po kill switchu, zanim host złoży następne. Ceny przychodzą
#: wiele razy na sekundę, więc bez tej przerwy każde zlecenie byłoby anulowane przed wykonaniem.
_FLATTEN_RETRY = timedelta(minutes=1)


class ExecutionPort(Protocol):
    """Co host musi wiedzieć i móc zrobić po stronie wykonania."""

    def equity(self) -> Decimal: ...

    def position_quantity(self) -> Decimal: ...

    def market(self) -> MarketSnapshot: ...

    def submit(self, order: Order) -> None:
        """Składa zlecenie; po wejściu stawia ``order.protective_stop`` na giełdzie."""
        ...

    def cancel_entries(self) -> None:
        """Anuluje niewykonane zlecenia wejścia. Nic nie robi, gdy ich nie ma."""
        ...

    def cancel_unfilled(self) -> None:
        """Anuluje niewykonane zlecenia wejścia i wyjścia. Nie rusza stop-lossa."""
        ...

    def mismatch_since(self) -> datetime | None:
        """Od kiedy nasz zapis nie zgadza się z giełdą; ``None``, gdy się zgadza."""
        ...


@dataclass(frozen=True, slots=True)
class EquityPoint:
    ts: datetime
    equity: Decimal
    exposure: Decimal


class BotJournal(Protocol):
    """Gdzie host zapisuje ślad swojego działania. Zapis następuje przed skutkiem."""

    def record_decision(
        self, decision: RiskDecision, *, intent: PositionIntent, forced: bool
    ) -> None:
        """Decyzja ``risk``; ``forced``: zamknięcie wymusił kill switch, a nie strategia."""
        ...

    def record_kill_switch(self, event: KillSwitchEvent) -> None: ...

    def record_equity(self, at: datetime, equity: Decimal, exposure: Decimal) -> None:
        """Kapitał i wartość pozycji w chwili decyzji strategii."""
        ...

    def save_baseline(self, day: datetime, day_start_equity: Decimal, peak: Decimal) -> None:
        """Punkty odniesienia limitów strat; każdy zapis zastępuje poprzedni."""
        ...


@dataclass(slots=True)
class HostJournal:
    """Ślad działania w pamięci, na potrzeby backtestu."""

    decisions: list[RiskDecision] = field(default_factory=list)
    equity: list[EquityPoint] = field(default_factory=list)
    #: Decyzje o zamknięciu wymuszone kill switchem, a nie sygnałem strategii.
    forced_exits: set[str] = field(default_factory=set)

    def record_decision(
        self,
        decision: RiskDecision,
        *,
        intent: PositionIntent,  # noqa: ARG002 - raport backtestu nie pokazuje intencji
        forced: bool,
    ) -> None:
        self.decisions.append(decision)
        if forced:
            self.forced_exits.add(decision.decision_id)

    def record_kill_switch(self, event: KillSwitchEvent) -> None:
        """Backtest czyta zdarzenia prosto z kill switcha."""

    def record_equity(self, at: datetime, equity: Decimal, exposure: Decimal) -> None:
        self.equity.append(EquityPoint(at, equity, exposure))

    def save_baseline(self, day: datetime, day_start_equity: Decimal, peak: Decimal) -> None:
        """Backtest nie ma restartów."""


@dataclass(frozen=True, slots=True)
class PastFill:
    """Wykonanie sprzed startu procesu."""

    at: datetime
    #: Dodatnia przy kupnie, ujemna przy sprzedaży.
    quantity: Decimal
    is_stop: bool = False


@dataclass(frozen=True, slots=True)
class HostMemory:
    """To, co bot musi pamiętać po restarcie. Bez tego limity strat liczyłyby się od nowa."""

    day: datetime | None = None
    day_start_equity: Decimal = ZERO
    peak: Decimal = ZERO
    kill_switch_events: tuple[KillSwitchEvent, ...] = ()
    #: Chwile złożenia ostatnich zleceń (limit częstotliwości).
    order_times: tuple[datetime, ...] = ()
    fills: tuple[PastFill, ...] = ()


class BotHost:
    def __init__(
        self,
        *,
        bot: BotConfig,
        instrument: Instrument,
        strategy: Strategy,
        policy: RiskPolicy,
        port: ExecutionPort,
        clock: Clock,
        trade_from: datetime,
        id_factory: Callable[[str], str] = new_id,
        journal: BotJournal | None = None,
        memory: HostMemory | None = None,
    ) -> None:
        if (bot.strategy, bot.strategy_version) != (strategy.name, strategy.version):
            msg = (
                f"Bot {bot.bot_id} wymaga {bot.strategy} {bot.strategy_version}, "
                f"a uruchomiono {strategy.name} {strategy.version}"
            )
            raise ConfigurationError(msg)
        if bot.instrument_ids != (instrument.instrument_id,):
            msg = f"Host prowadzi jeden instrument, a bot ma {bot.instrument_ids}"
            raise ConfigurationError(msg)
        self._bot = bot
        self._instrument = instrument
        self._strategy = strategy
        self._port = port
        self._clock = clock
        self._trade_from = trade_from
        self._new_id = id_factory
        self._risk = RiskEngine(policy, clock, id_factory)
        self._journal: BotJournal = journal if journal is not None else HostJournal()
        memory = memory or HostMemory()
        self.kill_switch = KillSwitch.restore(
            memory.kill_switch_events, clock, id_factory, self._journal.record_kill_switch
        )
        self._stopped_out = False
        self._day = None if memory.day is None else (memory.day, memory.day_start_equity)
        self._peak = memory.peak
        self._order_times = list(memory.order_times)
        self._past_fills = memory.fills
        self._flattened_at: datetime | None = None

    def warm_up(self, candles: Iterable[Candle]) -> None:
        """Odtwarza pamięć strategii z historii świec i wykonań sprzed startu.

        Nic nie składa i nic nie anuluje, więc wolno to zrobić przy otwartej pozycji.
        """
        since = datetime.min.replace(tzinfo=self._trade_from.tzinfo)
        for candle in candles:
            until = candle.start + timedelta(seconds=candle.interval)
            position = sum((f.quantity for f in self._past_fills if f.at <= until), start=ZERO)
            self._strategy.on_candle(
                candle,
                StrategyContext(
                    position_open=position != ZERO, stopped_out=self._stop_hit(since, until)
                ),
            )
            since = until
        self._stopped_out = self._stop_hit(since, self._clock.now())

    def _stop_hit(self, since: datetime, until: datetime) -> bool:
        return any(f.is_stop and since < f.at <= until for f in self._past_fills)

    @property
    def baseline(self) -> tuple[Decimal, Decimal] | None:
        """Kapitał z początku dnia i szczyt, od których liczą się limity strat."""
        return None if self._day is None else (self._day[1], self._peak)

    def on_stop_filled(self) -> None:
        """Wykonanie zgłasza, że pozycję zamknął stop-loss."""
        self._stopped_out = True

    def on_price(self) -> None:
        """Nowa cena rynkowa: pilnuje limitów także między decyzjami strategii."""
        now = self._clock.now()
        if now < self._trade_from:
            return
        self.kill_switch.expire_timed_pauses()
        equity = self._port.equity()
        account, bot_state = self._states(now, equity)
        self.kill_switch.apply_triggers(
            self._risk.monitor(bot=self._bot, account=account, bot_state=bot_state),
            bot_id=self._bot.bot_id,
        )
        if self.kill_switch.account_level is KillSwitchLevel.FLATTEN:
            self._flatten(now, equity)
        elif self.kill_switch.account_level >= KillSwitchLevel.PAUSE_ACCOUNT or (
            self.kill_switch.is_bot_paused(self._bot.bot_id)
        ):
            self._port.cancel_entries()

    def on_candle(self, candle: Candle) -> None:
        """Zamknięta świeca decyzyjna strategii."""
        if candle.instrument_id != self._instrument.instrument_id:
            msg = f"Świeca {candle.instrument_id} nie należy do bota {self._bot.bot_id}"
            raise ValueError(msg)
        now = self._clock.now()
        if now >= self._trade_from:
            self.on_price()
        if not self._is_flattening(now):
            self._port.cancel_unfilled()
        quantity = self._port.position_quantity()
        proposal = self._strategy.on_candle(
            candle,
            StrategyContext(position_open=quantity != ZERO, stopped_out=self._stopped_out),
        )
        self._stopped_out = False
        if now < self._trade_from:
            return

        equity = self._port.equity()
        exposure = abs(quantity) * self._port.market().mid * self._instrument.multiplier
        self._journal.record_equity(now, equity, exposure)
        if proposal is not None and self.kill_switch.account_level is not KillSwitchLevel.FLATTEN:
            self._execute(proposal, now, equity, quantity)

    # --- wnętrze ---------------------------------------------------------------------

    def _flatten(self, now: datetime, equity: Decimal) -> None:
        """Kill switch poziomu 3: anuluje zlecenia i zamyka pozycję, aż się uda."""
        if self._is_flattening(now):
            return
        self._port.cancel_unfilled()
        quantity = self._port.position_quantity()
        if quantity == ZERO:
            return
        self._flattened_at = now
        proposal = Proposal(action=IntentAction.CLOSE, rationale="kill switch poziomu 3")
        self._execute(proposal, now, equity, quantity, forced=True)

    def _is_flattening(self, now: datetime) -> bool:
        return self._flattened_at is not None and now - self._flattened_at < _FLATTEN_RETRY

    def _states(
        self, now: datetime, equity: Decimal, quantity: Decimal = ZERO
    ) -> tuple[AccountRiskState, BotRiskState]:
        """Stan konta i bota dla ``risk``; bot jest jedynym na swoim subkoncie."""
        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
        if self._day is None or self._day[0] != midnight or equity > self._peak:
            if self._day is None or self._day[0] != midnight:
                self._day = (midnight, equity)
            self._peak = max(self._peak, equity)
            self._journal.save_baseline(*self._day, self._peak)
        self._order_times = [t for t in self._order_times if now - t < _RATE_WINDOW]
        positions = (
            (
                PositionState(
                    instrument_id=self._instrument.instrument_id,
                    quantity=quantity,
                    mark_price=self._port.market().mid,
                    multiplier=self._instrument.multiplier,
                ),
            )
            if quantity != ZERO
            else ()
        )
        account = AccountRiskState(
            account_id=self._bot.account,
            equity=equity,
            day_start_equity=self._day[1],
            peak_equity=self._peak,
            kill_level=self.kill_switch.account_level,
            positions=positions,
            reconciliation_mismatch_since=self._port.mismatch_since(),
        )
        bot_state = BotRiskState(
            bot_id=self._bot.bot_id,
            equity=equity,
            day_start_equity=self._day[1],
            peak_equity=self._peak,
            paused=self.kill_switch.is_bot_paused(self._bot.bot_id),
            recent_order_times=tuple(self._order_times),
        )
        return account, bot_state

    def _execute(
        self,
        proposal: Proposal,
        now: datetime,
        equity: Decimal,
        quantity: Decimal,
        *,
        forced: bool = False,
    ) -> None:
        intent = PositionIntent(
            intent_id=self._new_id("int"),
            bot_id=self._bot.bot_id,
            instrument_id=self._instrument.instrument_id,
            created_at=now,
            action=proposal.action,
            direction=Direction.LONG if quantity >= ZERO else Direction.SHORT,
            stop_loss=proposal.stop_loss,
            rationale=proposal.rationale,
        )
        account, bot_state = self._states(now, equity, quantity)
        decision = self._risk.evaluate(
            intent,
            bot=self._bot,
            instrument=self._instrument,
            market=self._port.market(),
            account=account,
            bot_state=bot_state,
        )
        self._journal.record_decision(decision, intent=intent, forced=forced)
        self.kill_switch.apply_triggers(decision.kill_switch_triggers, bot_id=self._bot.bot_id)
        if decision.approved:
            self._order_times.append(now)
            self._port.submit(
                Order.from_decision(decision, created_at=now, requires_approval=False)
            )


__all__ = [
    "BotHost",
    "BotJournal",
    "EquityPoint",
    "ExecutionPort",
    "HostJournal",
    "HostMemory",
    "PastFill",
]
