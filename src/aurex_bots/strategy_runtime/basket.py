"""Prowadzi jednego bota na wielu instrumentach ze wspólnym kapitałem i limitami.

:class:`PortfolioHost` dostaje gotowe propozycje, np. od strategii, która porównuje akcje
między sobą. :class:`BasketHost` dodaje do niego osobną strategię na każdy instrument i
przycinanie koszyka, który polityka liczy jak jedną pozycję.

Droga jest ta sama co w :class:`BotHost`: świeca → strategia → intencja → ``risk`` →
zlecenie. Dochodzą trzy rzeczy, których jeden instrument nie potrzebuje:

- kolejność: najpierw wyjścia, potem przycięcia, a wejścia od najpłynniejszej pary,
- tempo: zlecenia ponad limit na minutę czekają w kolejce,
- przycinanie: gdy łączna ekspozycja urośnie ponad limit polityki, każda pozycja maleje.

Pozycja krótka to ujemna ilość. Ekspozycja sumuje wartości bezwzględne, więc pozycje długie i
krótkie zajmują ten sam limit i wzajemnie się nie znoszą. Na spocie krótką odrzuca ``risk``.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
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
)
from aurex_bots.core.money import HUNDRED, ZERO, pct_of
from aurex_bots.core.types import new_id
from aurex_bots.risk import (
    KillSwitch,
    OpenOrderState,
    PositionState,
    RiskEngine,
    RiskPolicy,
    effective_limits,
)
from aurex_bots.strategies import Proposal, Strategy, StrategyContext
from aurex_bots.strategy_runtime.book import AccountBook
from aurex_bots.strategy_runtime.host import BotJournal, HostJournal, HostMemory

#: Tyle czasu mają zlecenia zamykające po kill switchu, zanim host złoży następne.
_FLATTEN_RETRY = timedelta(minutes=1)


class BasketPort(Protocol):
    """Co host koszyka musi wiedzieć i móc zrobić po stronie wykonania."""

    def equity(self) -> Decimal: ...

    def positions(self) -> Mapping[str, Decimal]:
        """Ilości niezerowych pozycji według instrumentu; krótka jest ujemna."""
        ...

    def open_entries(self) -> tuple[OpenOrderState, ...]:
        """Niewykonane zlecenia wejścia; liczą się do ekspozycji."""
        ...

    def market(self, instrument_id: str) -> MarketSnapshot: ...

    def submit(self, order: Order) -> None:
        """Składa zlecenie. Stop-loss na giełdzie zawsze obejmuje całą bieżącą pozycję."""
        ...

    def cancel_entries(self) -> None: ...

    def cancel_unfilled(self) -> None: ...

    def mismatch_since(self) -> datetime | None: ...


@dataclass(frozen=True, slots=True)
class BasketSettings:
    #: O ile procent od ceny decyzji może odbiec cena wejścia (kupno wyżej, sprzedaż niżej).
    entry_limit_pct: Decimal
    #: Od jakiej wielokrotności limitu ekspozycji pozycje są przycinane do limitu.
    trim_above: Decimal

    def __post_init__(self) -> None:
        if self.entry_limit_pct < 0 or self.trim_above < 1:
            msg = "Limit wejścia nie może być ujemny, a próg przycinania mniejszy niż 1"
            raise ConfigurationError(msg)


@dataclass(frozen=True, slots=True)
class _Task:
    instrument_id: str
    proposal: Proposal
    #: O ile zmniejszyć przy przycinaniu; ``None`` oznacza całą pozycję albo wejście.
    quantity: Decimal | None = None
    forced: bool = False


class PortfolioHost:
    """Propozycje → intencje → ``risk`` → zlecenia: najpierw wyjścia, potem wejścia."""

    def __init__(
        self,
        *,
        bot: BotConfig,
        instruments: Mapping[str, Instrument],
        policy: RiskPolicy,
        settings: BasketSettings,
        port: BasketPort,
        clock: Clock,
        trade_from: datetime,
        id_factory: Callable[[str], str] = new_id,
        journal: BotJournal | None = None,
        memory: HostMemory | None = None,
        before_order: Callable[[], None] = lambda: None,
    ) -> None:
        """``before_order``: wołane przed każdym zleceniem, np. żeby odebrać świeżą blokadę."""
        if set(bot.instrument_ids) != set(instruments):
            msg = "Każdy instrument bota musi mieć reguły handlu"
            raise ConfigurationError(msg)
        if any(i.multiplier != 1 for i in instruments.values()):
            msg = "Bot na wielu instrumentach obsługuje tylko te z mnożnikiem 1"
            raise ConfigurationError(msg)
        self._bot = bot
        self._instruments = dict(instruments)
        self._policy = policy
        self._settings = settings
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
        self._book = AccountBook(
            bot,
            self.kill_switch,
            self._journal.save_baseline,
            day=None if memory.day is None else (memory.day, memory.day_start_equity),
            peak=memory.peak,
            order_times=memory.order_times,
        )
        self._before_order = before_order
        self._max_per_minute = effective_limits(bot.risk, policy.limits).max_orders_per_minute
        self._queue: deque[_Task] = deque()
        self._flattened_at: datetime | None = None

    @property
    def pending(self) -> bool:
        """Czy jakieś zlecenia czekają jeszcze na swoją minutę (patrz :meth:`work`)."""
        return bool(self._queue)

    def on_prices(self) -> None:
        """Nowe ceny: pilnuje limitów strat także między decyzjami strategii."""
        now = self._clock.now()
        if now < self._trade_from:
            return
        self.kill_switch.expire_timed_pauses()
        account, bot_state = self._book.states(
            now, self._port.equity(), mismatch_since=self._port.mismatch_since()
        )
        self.kill_switch.apply_triggers(
            self._risk.monitor(bot=self._bot, account=account, bot_state=bot_state),
            bot_id=self._bot.bot_id,
        )
        if self.kill_switch.account_level is KillSwitchLevel.FLATTEN:
            self._flatten(now)
        elif self.kill_switch.is_bot_blocked(self._bot.bot_id):
            self._port.cancel_entries()

    def on_proposals(self, proposals: Mapping[str, Proposal], order: Sequence[str]) -> None:
        """Decyzje strategii z tej sesji. ``order``: kolejność wejść, od najważniejszego.

        Nowe decyzje zastępują niewykonane. Zlecenia składa :meth:`work`.
        """
        now = self._clock.now()
        self.on_prices()
        flattening = self.kill_switch.account_level is KillSwitchLevel.FLATTEN
        if not flattening:
            self._queue.clear()
            self._port.cancel_unfilled()
        if now < self._trade_from:
            return
        positions = self._port.positions()
        equity = self._port.equity()
        exposure = {i: abs(q) * self._port.market(i).mid for i, q in positions.items()}
        self._journal.record_equity(now, equity, sum(exposure.values(), start=ZERO))
        if flattening:
            return
        closing = {i for i, p in proposals.items() if p.action is IntentAction.CLOSE}
        self._queue.extend(_Task(i, proposals[i]) for i in sorted(closing))
        self._queue.extend(self._trims(positions, exposure, closing, equity))
        self._queue.extend(
            _Task(i, proposals[i])
            for i in order
            if i in proposals and proposals[i].action is IntentAction.OPEN
        )

    def work(self) -> None:
        """Składa zlecenia z kolejki, dopóki pozwala na to limit na minutę."""
        while self._queue:
            now = self._clock.now()
            if self._book.recent_orders(now) >= self._max_per_minute:
                return
            self._before_order()
            self._execute(self._queue.popleft(), now)

    # --- wnętrze ---------------------------------------------------------------------

    def _trims(
        self,
        positions: Mapping[str, Decimal],  # noqa: ARG002 - przycinanie dodaje BasketHost
        exposure: Mapping[str, Decimal],  # noqa: ARG002
        closing: set[str],  # noqa: ARG002
        equity: Decimal,  # noqa: ARG002
    ) -> Sequence[_Task]:
        """Zmniejszenia pozycji, których wymaga polityka."""
        return ()

    def _flatten(self, now: datetime) -> None:
        """Kill switch poziomu 3: anuluje zlecenia i zamyka wszystkie pozycje, aż się uda."""
        if self._flattened_at is not None and now - self._flattened_at < _FLATTEN_RETRY:
            return
        self._flattened_at = now
        self._port.cancel_unfilled()
        proposal = Proposal(action=IntentAction.CLOSE, rationale="kill switch poziomu 3")
        self._queue = deque(_Task(i, proposal, forced=True) for i in sorted(self._port.positions()))

    def _position_states(self) -> tuple[PositionState, ...]:
        return tuple(
            PositionState(instrument_id=i, quantity=quantity, mark_price=self._port.market(i).mid)
            for i, quantity in self._port.positions().items()
        )

    def _entry_limit(
        self, direction: Direction, instrument: Instrument, market: MarketSnapshot
    ) -> Decimal:
        """Najgorsza cena wejścia: limit po gorszej stronie rynku, nigdy lepszy niż rynek."""
        margin = self._settings.entry_limit_pct / HUNDRED
        if direction is Direction.LONG:
            return max(instrument.round_price(market.ask * (1 + margin), up=False), market.ask)
        return min(instrument.round_price(market.bid * (1 - margin), up=True), market.bid)

    def _execute(self, task: _Task, now: datetime) -> None:
        instrument = self._instruments[task.instrument_id]
        market = self._port.market(task.instrument_id)
        entry = None
        if task.proposal.action is IntentAction.OPEN:
            direction = task.proposal.direction
            entry = self._entry_limit(direction, instrument, market)
        else:
            # Pozycja mogła w międzyczasie zniknąć; wtedy zamknięcie odrzuci ``risk``.
            direction = _direction(self._port.positions().get(task.instrument_id, ZERO))
        intent = PositionIntent(
            intent_id=self._new_id("int"),
            bot_id=self._bot.bot_id,
            instrument_id=task.instrument_id,
            created_at=now,
            action=task.proposal.action,
            direction=direction,
            entry_price=entry,
            stop_loss=task.proposal.stop_loss,
            quantity=task.quantity,
            rationale=task.proposal.rationale,
        )
        account, bot_state = self._book.states(
            now,
            self._port.equity(),
            positions=self._position_states(),
            open_orders=self._port.open_entries(),
            mismatch_since=self._port.mismatch_since(),
        )
        decision = self._risk.evaluate(
            intent,
            bot=self._bot,
            instrument=instrument,
            market=market,
            account=account,
            bot_state=bot_state,
        )
        self._journal.record_decision(decision, intent=intent, forced=task.forced)
        self.kill_switch.apply_triggers(decision.kill_switch_triggers, bot_id=self._bot.bot_id)
        if decision.approved:
            self._book.order_sent(now)
            self._port.submit(
                Order.from_decision(decision, created_at=now, requires_approval=False)
            )


class BasketHost(PortfolioHost):
    """Osobna strategia na każdym instrumencie koszyka, który polityka liczy łącznie."""

    def __init__(
        self,
        *,
        bot: BotConfig,
        instruments: Mapping[str, Instrument],
        strategies: Mapping[str, Strategy],
        policy: RiskPolicy,
        settings: BasketSettings,
        port: BasketPort,
        clock: Clock,
        trade_from: datetime,
        id_factory: Callable[[str], str] = new_id,
        journal: BotJournal | None = None,
    ) -> None:
        for strategy in strategies.values():
            if (bot.strategy, bot.strategy_version) != (strategy.name, strategy.version):
                msg = (
                    f"Bot {bot.bot_id} wymaga {bot.strategy} {bot.strategy_version}, "
                    f"a uruchomiono {strategy.name} {strategy.version}"
                )
                raise ConfigurationError(msg)
        members = set(bot.instrument_ids)
        if members != set(instruments) or members != set(strategies):
            msg = "Każdy instrument bota musi mieć reguły handlu i własną strategię"
            raise ConfigurationError(msg)
        if any(set(policy.group_of(i)) != members for i in members):
            # Inaczej przycinanie do limitu grupy nie miałoby jednego punktu odniesienia.
            msg = "Koszyk musi być w polityce jedną grupą skorelowaną"
            raise ConfigurationError(msg)
        super().__init__(
            bot=bot,
            instruments=instruments,
            policy=policy,
            settings=settings,
            port=port,
            clock=clock,
            trade_from=trade_from,
            id_factory=id_factory,
            journal=journal,
        )
        self._strategies = dict(strategies)
        self._stopped_out: dict[str, Direction] = {}

    def on_stop_filled(self, instrument_id: str, direction: Direction) -> None:
        self._stopped_out[instrument_id] = direction

    def on_day(self, candles: Mapping[str, Candle], eligible: Sequence[str]) -> None:
        """Zamknięte świece dzienne i pary, na których wolno dziś otwierać pozycje.

        ``eligible`` idzie od najwyższego priorytetu. Zlecenia składa :meth:`work`.
        """
        positions = self._port.positions()
        proposals: dict[str, Proposal] = {}
        for instrument_id, candle in candles.items():
            if candle.instrument_id != instrument_id:
                msg = f"Świeca {candle.instrument_id} podana jako {instrument_id}"
                raise ValueError(msg)
            stopped = self._stopped_out.pop(instrument_id, None)
            held = positions.get(instrument_id)
            proposal = self._strategies[instrument_id].on_candle(
                candle,
                StrategyContext(
                    position_open=held is not None,
                    stopped_out=stopped is not None,
                    direction=_direction(held) if held is not None else stopped or Direction.LONG,
                ),
            )
            if proposal is not None:
                proposals[instrument_id] = proposal
        self.on_proposals(proposals, eligible)

    def _trims(
        self,
        positions: Mapping[str, Decimal],
        exposure: Mapping[str, Decimal],
        closing: set[str],
        equity: Decimal,
    ) -> list[_Task]:
        """Zmniejszenia, które sprowadzają łączną ekspozycję do limitu polityki."""
        kept = {i: value for i, value in exposure.items() if i not in closing}
        total = sum(kept.values(), start=ZERO)
        limit = pct_of(max(equity, ZERO), self._policy.limits.max_instrument_exposure_pct)
        if total <= self._settings.trim_above * limit:
            return []
        share = 1 - limit / total
        tasks = []
        for instrument_id in sorted(kept):
            instrument = self._instruments[instrument_id]
            quantity = instrument.floor_quantity(abs(positions[instrument_id]) * share)
            notional = quantity * self._port.market(instrument_id).mid
            if quantity < instrument.min_quantity or notional < instrument.min_notional:
                continue  # giełda nie przyjmie tak małego zlecenia
            proposal = Proposal(
                action=IntentAction.CLOSE,
                rationale=f"przycięcie: ekspozycja {total:.2f} przy limicie {limit:.2f}",
            )
            tasks.append(_Task(instrument_id, proposal, quantity=quantity))
        return tasks


def _direction(quantity: Decimal) -> Direction:
    return Direction.LONG if quantity >= 0 else Direction.SHORT


__all__ = ["BasketHost", "BasketPort", "BasketSettings", "PortfolioHost"]
