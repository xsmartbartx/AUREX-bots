"""Backtest jednego bota na silniku NautilusTrader z naszym ``risk`` i modelem kosztów.

Założenia wykonania:

- Strategia decyduje po zamknięciu świecy dziennej; zlecenie dociera na giełdę po
  ``latency_ms`` i wykonuje się po cenie otwarcia pierwszej świecy 1 h nowej doby.
- Przebieg dnia odtwarzają świece 1 h. Stop-loss wykonuje się po cenie aktywacji, a gdy rynek
  otworzy się poniżej niej, po cenie otwarcia (luka działa na naszą niekorzyść).
- Limity strat i obsunięcia z polityki ryzyka są sprawdzane co godzinę. Nikt nie wznawia
  bota: po trwałej pauzie albo kill switchu poziomu 3 nie handluje do końca okresu.
- Kurs w symulatorze nie ma spreadu. Opłatę, połowę spreadu i poślizg dolicza do każdego
  wykonania :class:`CostModel`, jako taker, z obrotem znanym w dniu transakcji.
"""

from __future__ import annotations

import itertools
from bisect import bisect_left
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import Decimal

from nautilus_trader.backtest.config import BacktestEngineConfig
from nautilus_trader.backtest.engine import BacktestEngine
from nautilus_trader.backtest.models import FeeModel, LatencyModel
from nautilus_trader.config import LoggingConfig, RiskEngineConfig
from nautilus_trader.model.data import Bar, BarType, QuoteTick
from nautilus_trader.model.enums import AccountType, OmsType
from nautilus_trader.model.enums import OrderSide as NautilusSide
from nautilus_trader.model.identifiers import Venue
from nautilus_trader.model.instruments import CurrencyPair
from nautilus_trader.model.objects import Currency, Money, Price, Quantity
from nautilus_trader.model.orders import Order as NautilusOrder

from aurex_bots.core import (
    BotConfig,
    Candle,
    ConfigurationError,
    Instrument,
    KillSwitchEvent,
    Lifecycle,
    Liquidity,
    OrderSide,
    RiskDecision,
)
from aurex_bots.processing import CostBreakdown, CostModel
from aurex_bots.quant_lab.trades import Trade, build_trades
from aurex_bots.risk import RiskPolicy
from aurex_bots.strategies import Strategy
from aurex_bots.strategy_runtime import BotHost, EquityPoint, HostJournal
from aurex_bots.strategy_runtime.nautilus import (
    NautilusBot,
    NautilusClockAdapter,
    precision,
    to_nautilus_instrument,
    to_ns,
)

_HOUR = 3_600
_DAY = 86_400
_ADV_DAYS = 30
#: Otwarcie doby trafia do silnika przed zleceniem z północy (najmniejsze opóźnienie: 1 ms).
_OPEN_DELAY = timedelta(microseconds=100)


@dataclass(frozen=True, slots=True)
class BacktestSetup:
    bot: BotConfig
    instrument: Instrument
    policy: RiskPolicy
    costs: CostModel
    capital: Decimal
    trade_from: datetime
    trade_until: datetime

    def __post_init__(self) -> None:
        if self.bot.lifecycle is not Lifecycle.BACKTEST:
            msg = f"Backtest wymaga bota na etapie backtest, nie {self.bot.lifecycle}"
            raise ConfigurationError(msg)
        if self.costs.instrument_id != self.instrument.instrument_id:
            msg = "Model kosztów dotyczy innego instrumentu"
            raise ConfigurationError(msg)
        if self.costs.fee_rate(Liquidity.TAKER) != self.instrument.taker_fee_rate:
            msg = "Opłata w modelu kosztów i w instrumencie musi być ta sama"
            raise ConfigurationError(msg)
        if self.costs.latency_ms < 1:
            msg = "Backtest wymaga opóźnienia co najmniej 1 ms"
            raise ConfigurationError(msg)
        if not self.trade_from < self.trade_until:
            msg = "Początek okresu musi być przed końcem"
            raise ConfigurationError(msg)


@dataclass(frozen=True, slots=True)
class BacktestResult:
    setup: BacktestSetup
    trades: tuple[Trade, ...]
    open_trade: Trade | None
    equity: tuple[EquityPoint, ...]
    decisions: tuple[RiskDecision, ...]
    kill_switch_events: tuple[KillSwitchEvent, ...]
    costs: tuple[CostBreakdown, ...]
    problems: tuple[str, ...]


class CostModelFees(FeeModel):
    """Podaje silnikowi pełny koszt wykonania z naszego modelu jako prowizję."""

    def __init__(self, costs: CostModel, daily: Sequence[Candle]) -> None:
        super().__init__()
        self._costs = costs
        self._ends = [c.end for c in daily]
        turnover = [c.close * c.volume for c in daily]
        self._cumulative = list(itertools.accumulate(turnover, initial=Decimal(0)))
        self.now: datetime | None = None
        self.breakdowns: list[CostBreakdown] = []

    def average_daily_turnover(self, at: datetime) -> Decimal:
        """Średni obrót z 30 ostatnich dób zamkniętych do chwili ``at``."""
        index = bisect_left(self._ends, at + timedelta(microseconds=1))
        first = max(0, index - _ADV_DAYS)
        if index == first:
            msg = f"Brak historii obrotu przed {at.isoformat()}"
            raise ValueError(msg)
        return (self._cumulative[index] - self._cumulative[first]) / (index - first)

    def get_commission(
        self, order: NautilusOrder, fill_qty: Quantity, fill_px: Price, instrument: CurrencyPair
    ) -> Money:
        if self.now is None:
            msg = "Model opłat nie zna czasu decyzji"
            raise RuntimeError(msg)
        cost = self._costs.estimate(
            OrderSide.BUY if order.side == NautilusSide.BUY else OrderSide.SELL,
            fill_qty.as_decimal(),
            fill_px.as_decimal(),
            liquidity=Liquidity.TAKER,
            adv_notional=self.average_daily_turnover(self.now),
        )
        self.breakdowns.append(cost)
        return Money(cost.total, instrument.quote_currency)


class _IdFactory:
    """Kolejne identyfikatory zamiast losowych: ten sam backtest daje ten sam zapis."""

    def __init__(self) -> None:
        self._counter = itertools.count(1)

    def __call__(self, prefix: str) -> str:
        return f"{prefix}-{next(self._counter):08d}"


def _check_series(candles: Sequence[Candle], interval: int, what: str) -> None:
    if not candles:
        msg = f"Brak świec: {what}"
        raise ValueError(msg)
    if any(c.interval != interval for c in candles):
        msg = f"{what}: oczekiwany interwał {interval} s"
        raise ValueError(msg)
    if any(b.start <= a.start for a, b in itertools.pairwise(candles)):
        msg = f"{what}: świece nie są uporządkowane w czasie"
        raise ValueError(msg)


def _bars(candles: Sequence[Candle], bar_type: BarType, instrument: Instrument) -> list[Bar]:
    price = precision(instrument.price_increment)
    size = precision(instrument.size_increment)
    bars = []
    for c in candles:
        ts = to_ns(c.end)
        bars.append(
            Bar(
                bar_type,
                Price(c.open, price),
                Price(c.high, price),
                Price(c.low, price),
                Price(c.close, price),
                Quantity(c.volume, size),
                ts,
                ts,
            )
        )
    return bars


def _open_quotes(
    hourly: Sequence[Candle], instrument: Instrument, latency: timedelta
) -> list[QuoteTick]:
    """Cena otwarcia świec jako kwotowania między świecami.

    O północy tuż po zamknięciu doby: po tej cenie wykona się zlecenie. Po każdej pełnej
    godzinie jeszcze raz, gdy minie czas na wejście i postawienie stop-lossa. Bez tego
    silnik zobaczyłby stop-loss dopiero po następnej świecy, a przez godzinę pozycja byłaby
    w symulacji niechroniona.
    """
    price = precision(instrument.price_increment)
    size = Quantity(Decimal(1_000_000), precision(instrument.size_increment))
    nautilus_id = to_nautilus_instrument(instrument).id
    ticks = []
    for c in hourly:
        value = Price(c.open, price)
        delays = [2 * latency + _OPEN_DELAY]
        if c.start.hour == 0:
            delays.insert(0, _OPEN_DELAY)
        for delay in delays:
            ts = to_ns(c.start + delay)
            ticks.append(QuoteTick(nautilus_id, value, value, size, size, ts, ts))
    return ticks


def run_backtest(
    setup: BacktestSetup,
    strategy: Strategy,
    *,
    daily: Sequence[Candle],
    hourly: Sequence[Candle],
) -> BacktestResult:
    """Uruchamia bota na świecach zamkniętych najpóźniej w ``trade_until``."""
    daily = [c for c in daily if c.end <= setup.trade_until]
    first_needed = setup.trade_from - timedelta(days=strategy.warmup + _ADV_DAYS)
    daily = [c for c in daily if c.start >= first_needed]
    hourly = [c for c in hourly if first_needed <= c.start and c.end <= setup.trade_until]
    _check_series(daily, _DAY, "dzienne")
    _check_series(hourly, _HOUR, "godzinowe")
    if daily[0].start > setup.trade_from - timedelta(days=strategy.warmup):
        msg = f"Za krótka historia: strategia potrzebuje {strategy.warmup} dni przed startem"
        raise ValueError(msg)

    instrument = setup.instrument
    nautilus_instrument = to_nautilus_instrument(instrument)
    daily_type = BarType.from_str(f"{instrument.instrument_id}-1-DAY-LAST-EXTERNAL")
    hourly_type = BarType.from_str(f"{instrument.instrument_id}-1-HOUR-LAST-EXTERNAL")
    fees = CostModelFees(setup.costs, daily)
    latency = timedelta(milliseconds=setup.costs.latency_ms)
    quote = Currency.from_str(instrument.quote_currency)
    engine = BacktestEngine(
        BacktestEngineConfig(
            logging=LoggingConfig(bypass_logging=True),
            # Kontrole przed zleceniem robi nasz moduł risk; druga, inna kopia reguł mogłaby
            # po cichu blokować zlecenia, których na giełdzie nic by nie zablokowało.
            risk_engine=RiskEngineConfig(bypass=True),
            run_analysis=False,
        )
    )
    try:
        engine.add_venue(
            venue=Venue(instrument.venue),
            oms_type=OmsType.NETTING,
            account_type=AccountType.CASH,
            starting_balances=[Money(setup.capital, quote)],
            fee_model=fees,
            latency_model=LatencyModel(base_latency_nanos=setup.costs.latency_ms * 1_000_000),
            bar_adaptive_high_low_ordering=True,
        )
        engine.add_instrument(nautilus_instrument)
        # Sortowanie jest stabilne: o północy najpierw kończy się godzina, potem doba.
        engine.add_data(_bars(hourly, hourly_type, instrument), sort=False)
        engine.add_data(_bars(daily, daily_type, instrument), sort=False)
        engine.add_data(_open_quotes(hourly, instrument, latency), sort=False)
        engine.sort_data()

        by_end = {c.end: c for c in daily}

        def candle_at(end: datetime) -> Candle:
            fees.now = end
            return by_end[end]

        runner = NautilusBot(
            instrument=instrument,
            decision_bar=daily_type,
            price_bar=hourly_type,
            candles_by_end=candle_at,
            latency=latency,
            base_currency=instrument.base_currency,
            quote_currency=instrument.quote_currency,
        )
        engine.add_strategy(runner)
        journal = HostJournal()
        host = BotHost(
            bot=setup.bot,
            instrument=instrument,
            strategy=strategy,
            policy=setup.policy,
            port=runner,
            clock=NautilusClockAdapter(runner.clock),
            trade_from=setup.trade_from,
            id_factory=_IdFactory(),
            journal=journal,
        )
        runner.attach(host)
        engine.run()
    finally:
        engine.dispose()

    forced = journal.forced_exits
    fills = [replace(f, kind="kill_switch") if f.decision_id in forced else f for f in runner.fills]
    closed, still_open = build_trades(fills, fee_rate=instrument.taker_fee_rate)
    return BacktestResult(
        setup=setup,
        trades=closed,
        open_trade=still_open,
        equity=tuple(journal.equity),
        decisions=tuple(journal.decisions),
        kill_switch_events=host.kill_switch.events,
        costs=tuple(fees.breakdowns),
        problems=tuple(runner.problems),
    )


__all__ = ["BacktestResult", "BacktestSetup", "CostModelFees", "run_backtest"]
