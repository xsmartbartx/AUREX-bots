"""Backtest jednego bota na koszyku par: symulator godzinowy z naszym ``risk`` i kosztami.

NautilusTrader (ADR-B03) prowadzi backtest jednego instrumentu. Koszyk stu kilku par, z których
większość przez większość czasu nie ma pozycji, liczy się tu wprost z tablic świec. Strategia,
host, ``risk``, kill switch i model kosztów to ten sam kod, a zgodność obu silników na jednym
instrumencie sprawdza test.

Założenia wykonania:

- Decyzja po zamknięciu świecy dziennej. Kupno po otwarciu następnej godziny, gdy mieści się w
  limicie; inaczej zlecenie czeka na powrót ceny do limitu, najdłużej do następnej decyzji.
- Gdy w ostatniej godzinie przed decyzją nie było transakcji, ``risk`` uznaje cenę za nieświeżą i
  odrzuca zlecenie; strategia ponawia je przy następnej decyzji, jeśli warunek nadal zachodzi.
- Sprzedaż na sygnał po otwarciu następnej godziny, bez względu na lukę.
- Stop-loss po cenie aktywacji albo po otwarciu świecy, jeśli jest niższe, i jeszcze o
  ``stop_extra_bps`` gorzej. Gdy w jednej godzinie mieści się i wejście, i stop, liczymy oba.
- Para bez transakcji przez ``delisted_after_days`` jest sprzedana po ostatniej cenie z potrąceniem.
- Limity strat i obsunięcia sprawdzane co godzinę. Nikt nie wznawia zatrzymanego bota.
"""

from __future__ import annotations

import itertools
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import numpy as np

from aurex_bots.core import (
    BotConfig,
    Candle,
    ConfigurationError,
    Fill,
    FixedClock,
    Instrument,
    KillSwitchEvent,
    Lifecycle,
    Liquidity,
    MarketSnapshot,
    Order,
    OrderSide,
    RiskDecision,
)
from aurex_bots.core.money import HUNDRED, ZERO
from aurex_bots.processing import CostBreakdown, CostModel
from aurex_bots.quant_lab.metrics import FloatArray
from aurex_bots.quant_lab.trades import Trade, build_trades
from aurex_bots.quant_lab.turnover import DailyTurnover
from aurex_bots.quant_lab.universe import Baskets
from aurex_bots.risk import OpenOrderState, RiskPolicy
from aurex_bots.strategies import Strategy
from aurex_bots.strategy_runtime import EquityPoint, HostJournal
from aurex_bots.strategy_runtime.basket import BasketHost, BasketSettings
from aurex_bots.strategy_runtime.fills import RecordedFill

_HOUR = timedelta(hours=1)
_DAY = timedelta(days=1)
_MINUTE = timedelta(minutes=1)
_BPS = Decimal(10_000)


@dataclass(frozen=True, slots=True)
class HourlyBars:
    """Świece 1 h jednej pary, godzina po godzinie od ``first``; brak transakcji to ``NaN``.

    Tablice ``float`` zamiast modeli, bo koszyk ma miliony świec. Ceny mają mniej niż 15 cyfr
    znaczących, więc zamiana na ``Decimal`` przez zapis dziesiętny jest dokładna.
    """

    first: datetime
    open: FloatArray
    high: FloatArray
    low: FloatArray
    close: FloatArray

    @classmethod
    def from_columns(
        cls,
        starts: Sequence[int] | np.ndarray,
        open_: FloatArray,
        high: FloatArray,
        low: FloatArray,
        close: FloatArray,
    ) -> HourlyBars:
        """Z kolumn uporządkowanych w czasie; ``starts`` w sekundach od epoki."""
        hours = np.asarray(starts, dtype=np.int64)
        if len(hours) == 0 or np.any(hours % 3600) or np.any(np.diff(hours) <= 0):
            msg = "Świece 1 h muszą być niepuste, wyrównane do godziny i uporządkowane"
            raise ValueError(msg)
        index = (hours - hours[0]) // 3600
        dense = []
        for column in (open_, high, low, close):
            values = np.full(int(index[-1]) + 1, np.nan)
            values[index] = column
            dense.append(values)
        return cls(datetime.fromtimestamp(int(hours[0]), tz=UTC), *dense)

    @property
    def end(self) -> datetime:
        return self.first + len(self.open) * _HOUR

    def at(self, start: datetime) -> tuple[float, float, float, float] | None:
        """OHLC godziny zaczynającej się w ``start`` albo ``None``, gdy nie było transakcji."""
        row = (start - self.first) // _HOUR
        if not 0 <= row < len(self.open) or np.isnan(self.open[row]):
            return None
        return (
            float(self.open[row]),
            float(self.high[row]),
            float(self.low[row]),
            float(self.close[row]),
        )


@dataclass(frozen=True, slots=True)
class ExecutionRules:
    host: BasketSettings
    stop_extra_bps: Decimal
    delisted_after_days: int
    delisted_haircut_pct: Decimal


@dataclass(frozen=True, slots=True)
class BasketMarket:
    """Dane wspólne dla wszystkich wariantów badania."""

    instruments: Mapping[str, Instrument]
    costs: Mapping[str, CostModel]
    daily: Mapping[str, Sequence[Candle]]
    hourly: Mapping[str, HourlyBars]
    baskets: Baskets

    def __post_init__(self) -> None:
        members = set(self.instruments)
        if not members or any(
            set(source) != members for source in (self.costs, self.daily, self.hourly)
        ):
            msg = "Każda para koszyka musi mieć reguły, koszty, świece dzienne i godzinowe"
            raise ConfigurationError(msg)
        if any(not set(basket) <= members for basket in self.baskets.values()):
            msg = "Koszyk zawiera parę bez danych"
            raise ConfigurationError(msg)
        for instrument_id, instrument in self.instruments.items():
            if self.costs[instrument_id].fee_rate(Liquidity.TAKER) != instrument.taker_fee_rate:
                msg = f"{instrument_id}: opłata w modelu kosztów i w instrumencie musi być ta sama"
                raise ConfigurationError(msg)


@dataclass(frozen=True, slots=True)
class BasketTrade:
    instrument_id: str
    trade: Trade


@dataclass(frozen=True, slots=True)
class BasketResult:
    trades: tuple[BasketTrade, ...]
    open_trades: tuple[BasketTrade, ...]
    equity: tuple[EquityPoint, ...]
    decisions: tuple[RiskDecision, ...]
    kill_switch_events: tuple[KillSwitchEvent, ...]
    costs: tuple[CostBreakdown, ...]
    #: Wejścia, do których cena nie wróciła przed następną decyzją.
    missed_entries: int
    trims: int


class SimulatedVenue:
    """Giełda ze świec 1 h: gotówka, pozycje, zlecenia i stop-lossy koszyka."""

    def __init__(
        self, market: BasketMarket, rules: ExecutionRules, capital: Decimal, clock: FixedClock
    ) -> None:
        self._market = market
        self._rules = rules
        self._clock = clock
        self._turnover = {i: DailyTurnover(c) for i, c in market.daily.items()}
        self._cash = capital
        self._positions: dict[str, Decimal] = {}
        self._stops: dict[str, tuple[Decimal, Order]] = {}
        self._prices: dict[str, Decimal] = {}
        self._traded_at: dict[str, datetime] = {}
        self._entries: dict[str, Order] = {}
        self._exits: dict[str, Order] = {}
        self._ids = itertools.count(1)
        self.on_stop_filled: Callable[[str], None] = lambda _instrument_id: None
        self.fills: dict[str, list[RecordedFill]] = defaultdict(list)
        self.costs: list[CostBreakdown] = []
        self.missed_entries = 0

    # --- BasketPort ----------------------------------------------------------------------

    def equity(self) -> Decimal:
        held = (q * self._prices[i] for i, q in self._positions.items())
        return sum(held, start=self._cash)

    def positions(self) -> Mapping[str, Decimal]:
        return dict(self._positions)

    def open_entries(self) -> tuple[OpenOrderState, ...]:
        return tuple(
            OpenOrderState(
                bot_id=o.bot_id,
                instrument_id=o.instrument_id,
                side=o.side,
                price=self._limit(o),
                quantity=o.quantity,
            )
            for o in self._entries.values()
        )

    def market(self, instrument_id: str) -> MarketSnapshot:
        now = self._clock.now()
        last_hour = now.replace(minute=0, second=0, microsecond=0) - _HOUR
        # Godzina bez transakcji to zwykle awaria giełdy, więc cena jest nieświeża dla ``risk``.
        fresh = self._market.hourly[instrument_id].at(last_hour) is not None
        price = self._prices[instrument_id]
        # Spread jest w modelu kosztów, więc obie strony rynku mają tę samą cenę.
        return MarketSnapshot(
            instrument_id=instrument_id, bid=price, ask=price, ts=now if fresh else last_hour
        )

    def submit(self, order: Order) -> None:
        waiting = self._exits if order.reduce_only else self._entries
        waiting[order.instrument_id] = order
        now = self._clock.now()
        hour = now.replace(minute=0, second=0, microsecond=0)
        bar = self._market.hourly[order.instrument_id].at(hour)
        if bar is not None:
            self._fill_waiting(order.instrument_id, hour, opening=Decimal(repr(bar[0])))

    def cancel_entries(self) -> None:
        self.missed_entries += len(self._entries)
        self._entries.clear()

    def cancel_unfilled(self) -> None:
        self.cancel_entries()
        self._exits.clear()

    def mismatch_since(self) -> None:
        """W symulacji jest jeden zapis, więc nie ma się co rozjechać."""

    # --- przebieg czasu ------------------------------------------------------------------

    @property
    def idle(self) -> bool:
        return not (self._positions or self._entries or self._exits)

    def mark(self, candles: Mapping[str, Candle]) -> None:
        """Ceny zamknięcia doby dla wszystkich par, także tych bez pozycji."""
        for instrument_id, candle in candles.items():
            self._prices[instrument_id] = candle.close
            if candle.volume > 0:
                self._traded_at[instrument_id] = candle.end

    def play_hour(self, hour: datetime) -> None:
        """Godzina ``hour``: czekające zlecenia, stop-lossy i nowe ceny."""
        for instrument_id in sorted({*self._positions, *self._entries, *self._exits}):
            bar = self._market.hourly[instrument_id].at(hour)
            if bar is None:
                continue
            opening, low, close = (Decimal(repr(bar[k])) for k in (0, 2, 3))
            self._fill_waiting(instrument_id, hour, opening=opening, low=low)
            stop = self._stops.get(instrument_id)
            if stop is not None and low <= stop[0]:
                worse = 1 - self._rules.stop_extra_bps / _BPS
                self._sell(
                    stop[1],
                    self._positions[instrument_id],
                    min(opening, stop[0]) * worse,
                    hour,
                    kind="stop",
                )
                self.on_stop_filled(instrument_id)
            self._prices[instrument_id] = close
            self._traded_at[instrument_id] = hour + _HOUR

    def write_off_delisted(self, now: datetime) -> None:
        """Sprzedaje pozycje na parach, którymi od kilku dni nikt nie handluje."""
        patience = timedelta(days=self._rules.delisted_after_days)
        for instrument_id in sorted(self._positions):
            if now - self._traded_at[instrument_id] >= patience:
                price = self._prices[instrument_id]
                price *= 1 - self._rules.delisted_haircut_pct / HUNDRED
                order = self._stops[instrument_id][1]
                self._sell(order, self._positions[instrument_id], price, now, kind="delisted")

    # --- wnętrze -------------------------------------------------------------------------

    @staticmethod
    def _limit(order: Order) -> Decimal:
        if order.price is None:
            msg = "Host składa wyłącznie zlecenia z ceną graniczną"
            raise ValueError(msg)
        return order.price

    def _fill_waiting(
        self, instrument_id: str, hour: datetime, *, opening: Decimal, low: Decimal | None = None
    ) -> None:
        leaving = self._exits.pop(instrument_id, None)
        if leaving is not None and instrument_id in self._positions:
            quantity = min(leaving.quantity, self._positions[instrument_id])
            self._sell(leaving, quantity, opening, hour, kind="signal")
        entering = self._entries.get(instrument_id)
        if entering is None:
            return
        limit = self._limit(entering)
        if opening <= limit:
            self._buy(entering, opening, hour)
        elif low is not None and low < limit:
            self._buy(entering, limit, hour)

    def _buy(self, order: Order, price: Decimal, at: datetime) -> None:
        if order.protective_stop is None:
            msg = f"Wejście {order.client_order_id} bez stop-lossa"
            raise RuntimeError(msg)
        del self._entries[order.instrument_id]
        cost = self._execute(order, OrderSide.BUY, order.quantity, price, at=at, kind="entry")
        self._cash -= order.quantity * price + cost
        if self._cash < 0:
            msg = f"Kupno {order.client_order_id} za więcej, niż jest gotówki"
            raise RuntimeError(msg)
        held = self._positions.get(order.instrument_id, ZERO)
        self._positions[order.instrument_id] = held + order.quantity
        self._stops[order.instrument_id] = (order.protective_stop, order)

    def _sell(
        self, order: Order, quantity: Decimal, price: Decimal, at: datetime, *, kind: str
    ) -> None:
        instrument_id = order.instrument_id
        cost = self._execute(order, OrderSide.SELL, quantity, price, at=at, kind=kind)
        self._cash += quantity * price - cost
        left = self._positions[instrument_id] - quantity
        if left > 0:
            self._positions[instrument_id] = left
        else:
            del self._positions[instrument_id]
            del self._stops[instrument_id]

    def _execute(
        self,
        order: Order,
        side: OrderSide,
        quantity: Decimal,
        price: Decimal,
        *,
        at: datetime,
        kind: str,
    ) -> Decimal:
        """Zapisuje wykonanie i zwraca jego pełny koszt."""
        instrument_id = order.instrument_id
        cost = self._market.costs[instrument_id].estimate(
            side,
            quantity,
            price,
            liquidity=Liquidity.TAKER,
            adv_notional=self._turnover[instrument_id].average(at),
        )
        self.costs.append(cost)
        self.fills[instrument_id].append(
            RecordedFill(
                fill=Fill(
                    fill_id=f"sim-{next(self._ids):08d}",
                    client_order_id=order.client_order_id,
                    instrument_id=instrument_id,
                    side=side,
                    price=price,
                    quantity=quantity,
                    fee=cost.total,
                    fee_currency=self._market.instruments[instrument_id].quote_currency,
                    exchange_ts=at,
                    received_ts=at,
                ),
                kind=kind,
                decision_id=order.decision_id,
                planned_stop=order.protective_stop,
                # Po luce poniżej stop-lossa cena wykonania nie mówi, ile bot ryzykował.
                planned_entry=order.price,
            )
        )
        return cost.total


class _IdFactory:
    """Kolejne identyfikatory zamiast losowych: ten sam backtest daje ten sam zapis."""

    def __init__(self) -> None:
        self._counter = itertools.count(1)

    def __call__(self, prefix: str) -> str:
        return f"{prefix}-{next(self._counter):08d}"


def _candles_by_end(daily: Mapping[str, Sequence[Candle]]) -> dict[datetime, dict[str, Candle]]:
    grouped: defaultdict[datetime, dict[str, Candle]] = defaultdict(dict)
    for instrument_id in sorted(daily):
        for candle in daily[instrument_id]:
            grouped[candle.end][instrument_id] = candle
    return grouped


def run_basket_backtest(
    market: BasketMarket,
    *,
    bot: BotConfig,
    policy: RiskPolicy,
    rules: ExecutionRules,
    capital: Decimal,
    trade_from: date,
    trade_until: date,
    new_strategy: Callable[[], Strategy],
) -> BasketResult:
    """Uruchamia bota od północy ``trade_from`` do północy ``trade_until``."""
    if bot.lifecycle is not Lifecycle.BACKTEST:
        msg = f"Backtest wymaga bota na etapie backtest, nie {bot.lifecycle}"
        raise ConfigurationError(msg)
    start, end = (datetime(d.year, d.month, d.day, tzinfo=UTC) for d in (trade_from, trade_until))
    by_end = _candles_by_end(market.daily)
    day = min(by_end)
    if day > start:
        msg = f"Dane zaczynają się {day.isoformat()}, po początku okresu"
        raise ValueError(msg)
    clock = FixedClock(day)
    venue = SimulatedVenue(market, rules, capital, clock)
    journal = HostJournal()
    host = BasketHost(
        bot=bot,
        instruments=market.instruments,
        strategies={i: new_strategy() for i in market.instruments},
        policy=policy,
        settings=rules.host,
        port=venue,
        clock=clock,
        trade_from=start,
        id_factory=_IdFactory(),
        journal=journal,
    )
    venue.on_stop_filled = host.on_stop_filled

    def send_orders() -> None:
        while host.pending:
            host.work()
            clock.set(clock.now() + _MINUTE)

    while day <= end:
        clock.set(day)
        candles = by_end.get(day, {})
        venue.mark(candles)
        venue.write_off_delisted(day)
        eligible = market.baskets[day.date().replace(day=1)] if start <= day < end else ()
        host.on_day(candles, eligible)
        if day < end:
            send_orders()
        if start <= day < end:
            for hour in (day + k * _HOUR for k in range(24)):
                if venue.idle:
                    break
                venue.play_hour(hour)
                clock.set(hour + _HOUR)
                host.on_prices()
                send_orders()
        day += _DAY

    trims = _label(venue.fills, journal)
    closed, still_open = [], []
    for instrument_id, fills in sorted(venue.fills.items()):
        done, current = build_trades(
            fills, fee_rate=market.instruments[instrument_id].taker_fee_rate
        )
        closed += [BasketTrade(instrument_id, t) for t in done]
        still_open += [BasketTrade(instrument_id, current)] if current is not None else []
    closed.sort(key=lambda t: (t.trade.opened_at, t.instrument_id))
    return BasketResult(
        trades=tuple(closed),
        open_trades=tuple(still_open),
        equity=tuple(journal.equity),
        decisions=tuple(journal.decisions),
        kill_switch_events=host.kill_switch.events,
        costs=tuple(venue.costs),
        missed_entries=venue.missed_entries,
        trims=trims,
    )


def _label(fills: Mapping[str, list[RecordedFill]], journal: HostJournal) -> int:
    """Nazywa sprzedaże po ich powodzie i liczy przycięcia."""
    trims = 0
    for items in fills.values():
        held = ZERO
        for index, item in enumerate(items):
            sign = 1 if item.fill.side is OrderSide.BUY else -1
            held += sign * item.fill.quantity
            if item.kind != "signal":
                continue
            if item.decision_id in journal.forced_exits:
                items[index] = replace(item, kind="kill_switch")
            elif held > 0:
                items[index] = replace(item, kind="trim")
                trims += 1
    return trims


__all__ = [
    "BasketMarket",
    "BasketResult",
    "BasketTrade",
    "ExecutionRules",
    "HourlyBars",
    "SimulatedVenue",
    "run_basket_backtest",
]
