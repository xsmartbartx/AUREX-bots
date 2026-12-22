"""Prowadzi jednego bota: świeca → strategia → intencja → ``risk`` → zlecenie.

Host nie zna silnika wykonawczego. Backtest, paper i live podstawiają własny
:class:`ExecutionPort`, więc droga od sygnału do zlecenia jest wszędzie ta sama, a każde
zlecenie powstaje wyłącznie z zaakceptowanej :class:`RiskDecision` (ADR-B06).
"""

from __future__ import annotations

from collections.abc import Callable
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


class ExecutionPort(Protocol):
    """Co host musi wiedzieć i móc zrobić po stronie wykonania."""

    def equity(self) -> Decimal: ...

    def position_quantity(self) -> Decimal: ...

    def market(self) -> MarketSnapshot: ...

    def submit(self, order: Order) -> None:
        """Składa zlecenie; po wejściu stawia ``order.protective_stop`` na giełdzie."""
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


@dataclass(slots=True)
class HostJournal:
    """Ślad działania bota do raportu: decyzje i dzienny stan kapitału."""

    decisions: list[RiskDecision] = field(default_factory=list)
    equity: list[EquityPoint] = field(default_factory=list)
    #: Decyzje o zamknięciu wymuszone kill switchem, a nie sygnałem strategii.
    forced_exits: set[str] = field(default_factory=set)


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
        self.kill_switch = KillSwitch(clock, id_factory)
        self.journal = HostJournal()
        self._stopped_out = False
        self._day: tuple[datetime, Decimal] | None = None
        self._peak = ZERO
        self._order_times: list[datetime] = []
        self._flattened_at: datetime | None = None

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

    def on_candle(self, candle: Candle) -> None:
        """Zamknięta świeca decyzyjna strategii."""
        if candle.instrument_id != self._instrument.instrument_id:
            msg = f"Świeca {candle.instrument_id} nie należy do bota {self._bot.bot_id}"
            raise ValueError(msg)
        now = self._clock.now()
        if now >= self._trade_from:
            self.on_price()
        if self._flattened_at != now:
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
        self.journal.equity.append(EquityPoint(now, equity, exposure))
        if proposal is not None and self.kill_switch.account_level is not KillSwitchLevel.FLATTEN:
            self._execute(proposal, now, equity, quantity)

    # --- wnętrze ---------------------------------------------------------------------

    def _flatten(self, now: datetime, equity: Decimal) -> None:
        """Kill switch poziomu 3: anuluje zlecenia i zamyka pozycję, aż się uda."""
        if self._flattened_at == now:
            return
        self._port.cancel_unfilled()
        quantity = self._port.position_quantity()
        if quantity == ZERO:
            return
        self._flattened_at = now
        proposal = Proposal(action=IntentAction.CLOSE, rationale="kill switch poziomu 3")
        self.journal.forced_exits.add(self._execute(proposal, now, equity, quantity).decision_id)

    def _states(
        self, now: datetime, equity: Decimal, quantity: Decimal = ZERO
    ) -> tuple[AccountRiskState, BotRiskState]:
        """Stan konta i bota dla ``risk``; bot jest jedynym na swoim subkoncie."""
        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
        if self._day is None or self._day[0] != midnight:
            self._day = (midnight, equity)
        self._peak = max(self._peak, equity)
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
        self, proposal: Proposal, now: datetime, equity: Decimal, quantity: Decimal
    ) -> RiskDecision:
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
        self.journal.decisions.append(decision)
        self.kill_switch.apply_triggers(decision.kill_switch_triggers, bot_id=self._bot.bot_id)
        if decision.approved:
            self._order_times.append(now)
            self._port.submit(
                Order.from_decision(decision, created_at=now, requires_approval=False)
            )
        return decision


__all__ = ["BotHost", "EquityPoint", "ExecutionPort", "HostJournal"]
