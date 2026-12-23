"""Backtest koszyka akcji na świecach dziennych, sesja po sesji.

Droga od decyzji do zlecenia jest ta sama co na koncie paper: strategia widzi dane do
zamknięcia poprzedniej sesji, a :class:`PortfolioHost` i ``risk`` składają zlecenia po otwarciu
następnej. Symulator dolicza to, czego Alpaca paper nie liczy: spread, poślizg, opłaty,
dywidendy pomniejszone o podatek u źródła, luki cenowe na stop-lossach i wycofanie spółki.
"""

from __future__ import annotations

import itertools
import math
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from decimal import ROUND_FLOOR, Decimal
from zoneinfo import ZoneInfo

import numpy as np
from pydantic import Field

from aurex_bots.core import (
    BotConfig,
    ConfigurationError,
    Direction,
    FixedClock,
    Instrument,
    InstrumentType,
    IntentAction,
    KillSwitchEvent,
    Lifecycle,
    Liquidity,
    MarketSnapshot,
    Order,
    OrderSide,
    RiskDecision,
)
from aurex_bots.core.models import DomainModel, Fill
from aurex_bots.core.money import HUNDRED, ZERO
from aurex_bots.core.types import NonNegativeAmount, Percent
from aurex_bots.processing import CostBreakdown, CostModel
from aurex_bots.processing.stock_panel import BoolArray, StockPanel, column_index, rolling_mean
from aurex_bots.quant_lab.numbering import SequentialIds
from aurex_bots.quant_lab.trades import Trade, build_trades
from aurex_bots.risk import OpenOrderState, RiskPolicy
from aurex_bots.strategies import Proposal
from aurex_bots.strategies.stocks import StockHoldings, StockSignals
from aurex_bots.strategy_runtime import EquityPoint, HostJournal
from aurex_bots.strategy_runtime.basket import BasketSettings, PortfolioHost
from aurex_bots.strategy_runtime.fills import RecordedFill

VENUE = "ALPACA"
_NEW_YORK = ZoneInfo("America/New_York")
_MINUTE = timedelta(minutes=1)
_BPS = Decimal(10_000)
_CENT = Decimal("0.01")
_ADV_SESSIONS = 30


class DelistingRules(DomainModel):
    """Co zostaje z pozycji, gdy spółka znika z giełdy.

    Zwykle znika, bo ktoś ją kupił, i wtedy ostatnia cena jest bliska ceny z oferty. Gdy przed
    końcem notowań kurs się załamał, zakładamy upadłość, a więc stratę prawie całej kwoty.
    """

    #: Po tylu sesjach bez handlu pozycja schodzi z konta.
    after_sessions: int = Field(ge=1)
    haircut_pct: Percent
    #: Upadłość: spadek o tyle procent od szczytu z ``failure_window`` ostatnich sesji.
    failure_drop_pct: Percent
    failure_window: int = Field(ge=2)
    failure_haircut_pct: Percent


class StockExecution(DomainModel):
    """Założenia wykonania zapisane w karcie badania."""

    #: O tyle cena wejścia może być gorsza od ceny otwarcia; od niej ``risk`` liczy wielkość.
    entry_limit_pct: NonNegativeAmount
    #: Dodatkowy poślizg stop-lossa ponad zwykły.
    stop_extra_bps: NonNegativeAmount
    #: Podatek u źródła od dywidend.
    dividend_tax_pct: NonNegativeAmount = Field(le=100)
    delisting: DelistingRules


@dataclass(frozen=True, slots=True)
class StockMarket:
    """Dane wspólne dla wszystkich wariantów badania."""

    panel: StockPanel
    #: Spółki, które wolno kupić po danej sesji.
    eligible: BoolArray
    costs: CostModel

    @property
    def instruments(self) -> dict[str, Instrument]:
        rate = self.costs.fee_rate(Liquidity.TAKER)
        return {s: stock_instrument(s, rate) for s in self.panel.symbols}


def stock_instrument(symbol: str, fee_rate: Decimal) -> Instrument:
    """Akcja kupowana w całych sztukach: Alpaca nie przyjmuje stałych stopów na ułamki."""
    name = domain_symbol(symbol)
    return Instrument(
        instrument_id=f"{name}.{VENUE}",
        venue=VENUE,
        symbol=name,
        type=InstrumentType.SPOT,
        base_currency=symbol,
        quote_currency="USD",
        price_increment=_CENT,
        size_increment=Decimal(1),
        min_quantity=Decimal(1),
        taker_fee_rate=fee_rate,
    )


def domain_symbol(symbol: str) -> str:
    """``BRK.B`` → ``BRK/B``, bo kropka oddziela w identyfikatorze symbol od giełdy."""
    return symbol.replace(".", "/")


@dataclass(frozen=True, slots=True)
class StockTrade:
    symbol: str
    trade: Trade


@dataclass(frozen=True, slots=True)
class StockResult:
    trades: tuple[StockTrade, ...]
    open_trades: tuple[StockTrade, ...]
    #: Kapitał po zamknięciu każdej sesji, od sesji przed pierwszą decyzją.
    equity: tuple[EquityPoint, ...]
    decisions: tuple[RiskDecision, ...]
    kill_switch_events: tuple[KillSwitchEvent, ...]
    costs: tuple[CostBreakdown, ...]
    dividends: Decimal


@dataclass(slots=True)
class _Position:
    order: Order
    stop: Decimal
    quantity: Decimal
    opened_row: int
    traded_row: int
    #: Gotówka za ułamek akcji, który został po splicie.
    from_fractions: Decimal = ZERO


class SimulatedStocks:
    """Konto z pozycjami długimi: otwarcie sesji, zlecenia, stop-lossy, zamknięcie."""

    def __init__(
        self, market: StockMarket, rules: StockExecution, capital: Decimal, clock: FixedClock
    ) -> None:
        self._market = market
        self._panel = market.panel
        self._rules = rules
        self._clock = clock
        self._columns = {
            f"{domain_symbol(s)}.{VENUE}": i for s, i in column_index(self._panel.symbols).items()
        }
        self._adv = rolling_mean(self._panel.turnover(), _ADV_SESSIONS)
        self._closes = self._panel.adjusted().close
        self._row = 0
        self._cash = capital
        self._held: dict[str, _Position] = {}
        self._prices: dict[str, Decimal] = {}
        self._ids = itertools.count(1)
        self._unsettled: defaultdict[str, Decimal] = defaultdict(Decimal)
        self._stopped: dict[int, int] = {}
        self.fills: dict[str, list[RecordedFill]] = defaultdict(list)
        self.costs: list[CostBreakdown] = []
        self.dividends = ZERO

    # --- BasketPort ----------------------------------------------------------------------

    def equity(self) -> Decimal:
        held = (p.quantity * self._prices[i] for i, p in self._held.items())
        return sum(held, start=self._cash)

    def positions(self) -> Mapping[str, Decimal]:
        return {i: p.quantity for i, p in self._held.items()}

    def open_entries(self) -> tuple[OpenOrderState, ...]:
        """Wejścia wykonują się od razu po cenie otwarcia, więc żadne nie czeka."""
        return ()

    def market(self, instrument_id: str) -> MarketSnapshot:
        now, column = self._clock.now(), self._columns[instrument_id]
        opening = self._price(self._panel.open[self._row, column])
        # Spread jest w modelu kosztów, więc obie strony rynku mają tę samą cenę.
        price = self._prices[instrument_id] if opening is None else opening
        # Spółka bez handlu ma starą cenę, więc ``risk`` odrzuci zlecenie.
        ts = now if opening is not None else now - timedelta(days=1)
        return MarketSnapshot(instrument_id=instrument_id, bid=price, ask=price, ts=ts)

    def submit(self, order: Order) -> None:
        opening = self._price(self._panel.open[self._row, self._columns[order.instrument_id]])
        if opening is None:
            msg = f"Zlecenie {order.instrument_id} w sesji bez handlu"
            raise RuntimeError(msg)
        if not order.reduce_only:
            self._open(order, opening)
            return
        if order.quantity != self._held[order.instrument_id].quantity:
            msg = f"{order.instrument_id}: pozycje akcji zamykają się tylko w całości"
            raise RuntimeError(msg)
        self._close(order, opening, "signal")

    def cancel_entries(self) -> None:
        """Nie ma czego anulować, patrz :meth:`open_entries`."""

    def cancel_unfilled(self) -> None:
        """Nie ma czego anulować, patrz :meth:`open_entries`."""

    def mismatch_since(self) -> None:
        """W symulacji jest jeden zapis, więc nie ma się co rozjechać."""

    # --- przebieg sesji ------------------------------------------------------------------

    def open_session(self, row: int) -> None:
        """Splity, dywidendy, luki poniżej stop-lossów i spółki, które zniknęły z giełdy."""
        self._row = row
        panel = self._panel
        for instrument_id in sorted(self._held):
            position, column = self._held[instrument_id], self._columns[instrument_id]
            opening = self._price(panel.open[row, column])
            if opening is None:
                self._write_off_if_gone(position)
                continue
            position.traded_row = row
            if panel.split[row, column] != 1:
                self._split(instrument_id, position, _exact(panel.split[row, column]), opening)
            if panel.dividend[row, column] != 0:
                self._pay_dividend(instrument_id, position, _exact(panel.dividend[row, column]))
            self._prices[instrument_id] = opening
            if opening <= position.stop:
                self._stop(position, opening)

    def play_session(self) -> None:
        """Reszta dnia po otwarciu: stop-lossy, także na pozycjach kupionych tego ranka."""
        for instrument_id in sorted(self._held):
            position, column = self._held[instrument_id], self._columns[instrument_id]
            low = self._price(self._panel.low[self._row, column])
            if low is None:
                continue
            if low <= position.stop:
                self._stop(position, position.stop)
            else:
                self._prices[instrument_id] = _exact(self._panel.close[self._row, column])

    def holdings(self) -> StockHoldings:
        """Stan po zamknięciu bieżącej sesji, w kolumnach tablicy cen."""
        return StockHoldings(
            held={self._columns[i]: self._row - p.opened_row + 1 for i, p in self._held.items()},
            stopped={c: self._row - r + 1 for c, r in self._stopped.items()},
        )

    @property
    def exposure(self) -> Decimal:
        return self.equity() - self._cash

    # --- wnętrze -------------------------------------------------------------------------

    @staticmethod
    def _price(value: float) -> Decimal | None:
        return None if math.isnan(value) else _exact(value)

    def _split(
        self, instrument_id: str, position: _Position, ratio: Decimal, opening: Decimal
    ) -> None:
        exact = position.quantity * ratio
        position.stop /= ratio
        position.quantity = exact.to_integral_value(rounding=ROUND_FLOOR)
        if position.quantity == 0:
            msg = f"{instrument_id}: split {ratio} zostawił ułamek jednej akcji"
            raise RuntimeError(msg)
        # Ułamek akcji po splicie broker wypłaca w gotówce.
        fraction = (exact - position.quantity) * opening
        position.from_fractions += fraction
        self._cash += fraction

    def _pay_dividend(self, instrument_id: str, position: _Position, per_share: Decimal) -> None:
        net = position.quantity * per_share * (1 - self._rules.dividend_tax_pct / HUNDRED)
        self._cash += net
        self.dividends += net
        self._unsettled[instrument_id] -= net

    def _stop(self, position: _Position, price: Decimal) -> None:
        self._stopped[self._columns[position.order.instrument_id]] = self._row
        self._close(position.order, price * (1 - self._rules.stop_extra_bps / _BPS), "stop")

    def _write_off_if_gone(self, position: _Position) -> None:
        rules, instrument_id = self._rules.delisting, position.order.instrument_id
        if self._row - position.traded_row < rules.after_sessions:
            return
        first = max(0, position.traded_row - rules.failure_window + 1)
        closes = self._closes[:, self._columns[instrument_id]]
        peak = float(np.nanmax(closes[first : position.traded_row + 1]))
        fallen = 1 - closes[position.traded_row] / peak >= float(rules.failure_drop_pct) / 100
        lost = rules.failure_haircut_pct if fallen else rules.haircut_pct
        price = self._prices[instrument_id] * (1 - lost / HUNDRED)
        self._close(position.order, price, "delisted")

    def _open(self, order: Order, price: Decimal) -> None:
        if order.protective_stop is None or order.price is None or price > order.price:
            msg = f"Wejście {order.client_order_id} bez stop-lossa albo ponad ceną graniczną"
            raise RuntimeError(msg)
        cost = self._cost(order, OrderSide.BUY, order.quantity, price)
        self._cash -= order.quantity * price + cost.total
        if self._cash < 0:
            msg = f"Kupno {order.client_order_id} za więcej, niż jest gotówki"
            raise RuntimeError(msg)
        self._held[order.instrument_id] = _Position(
            order, order.protective_stop, order.quantity, self._row, self._row
        )
        self._prices[order.instrument_id] = price
        self._record(order, OrderSide.BUY, order.quantity, price, kind="entry", fee=cost.total)

    def _close(self, order: Order, price: Decimal, kind: str) -> None:
        position = self._held.pop(order.instrument_id)
        cost = self._cost(order, OrderSide.SELL, position.quantity, price)
        proceeds = position.quantity * price
        self._cash += proceeds - cost.total
        # Po splicie liczymy wynik w akcjach z dnia zakupu, żeby wejście i wyjście się zgadzały.
        bought = position.order.quantity
        unit = (proceeds + position.from_fractions) / bought
        self._record(order, OrderSide.SELL, bought, unit, kind=kind, fee=cost.total)

    def _cost(
        self, order: Order, side: OrderSide, quantity: Decimal, price: Decimal
    ) -> CostBreakdown:
        # Obrót znany przed sesją, w której zapada wykonanie.
        adv = self._price(self._adv[self._row - 1, self._columns[order.instrument_id]])
        if adv is None:
            # Pauza w notowaniach: brak pełnego okna, więc najostrożniej, jak się da.
            adv = quantity * price
        cost = self._market.costs.estimate(
            side, quantity, price, liquidity=Liquidity.TAKER, adv_notional=adv
        )
        self.costs.append(cost)
        return cost

    def _record(
        self,
        order: Order,
        side: OrderSide,
        quantity: Decimal,
        price: Decimal,
        *,
        kind: str,
        fee: Decimal,
    ) -> None:
        now = self._clock.now()
        self.fills[order.instrument_id].append(
            RecordedFill(
                fill=Fill(
                    fill_id=f"sim-{next(self._ids):08d}",
                    client_order_id=order.client_order_id,
                    instrument_id=order.instrument_id,
                    side=side,
                    price=price,
                    quantity=quantity,
                    fee=fee,
                    fee_currency="USD",
                    exchange_ts=now,
                    received_ts=now,
                ),
                kind=kind,
                decision_id=order.decision_id,
                planned_stop=order.protective_stop,
                planned_entry=order.price,
                funding=self._unsettled.pop(order.instrument_id, ZERO),
            )
        )


def _exact(value: float) -> Decimal:
    return Decimal(repr(float(value)))


def session_time(day: date, at: time) -> datetime:
    return datetime.combine(day, at, tzinfo=_NEW_YORK).astimezone(UTC)


def run_stock_backtest(
    market: StockMarket,
    signals: StockSignals,
    *,
    bot: BotConfig,
    policy: RiskPolicy,
    rules: StockExecution,
    capital: Decimal,
    trade_from: date,
    trade_until: date,
) -> StockResult:
    """Handluje w sesjach od ``trade_from`` do dnia przed ``trade_until``."""
    if bot.lifecycle is not Lifecycle.BACKTEST:
        msg = f"Backtest wymaga bota na etapie backtest, nie {bot.lifecycle}"
        raise ConfigurationError(msg)
    panel = market.panel
    rows = [i for i, d in enumerate(panel.days) if trade_from <= d < trade_until]
    if not rows or rows[0] == 0:
        msg = "Przed pierwszą sesją okresu musi być co najmniej jedna wcześniejsza"
        raise ConfigurationError(msg)
    clock = FixedClock(session_time(panel.days[rows[0]], time(9, 30)))
    venue = SimulatedStocks(market, rules, capital, clock)
    journal = HostJournal()
    host = PortfolioHost(
        bot=bot,
        instruments={i.instrument_id: i for i in market.instruments.values()},
        policy=policy,
        settings=BasketSettings(entry_limit_pct=rules.entry_limit_pct, trim_above=Decimal(1)),
        port=venue,
        clock=clock,
        trade_from=clock.now(),
        id_factory=SequentialIds(),
        journal=journal,
    )
    names = [f"{domain_symbol(s)}.{VENUE}" for s in panel.symbols]
    before = panel.days[rows[0] - 1]
    equity = [EquityPoint(session_time(before, time(16)), capital, ZERO)]
    for row in rows:
        holdings = venue.holdings()
        clock.set(session_time(panel.days[row], time(9, 30)))
        venue.open_session(row)
        decision = signals.decide(row - 1, holdings)
        proposals = {
            names[c]: Proposal(action=IntentAction.CLOSE, rationale=reason)
            for c, reason in decision.exits.items()
            if names[c] in venue.positions()
        }
        order = []
        for entry in decision.entries:
            name = names[entry.column]
            opening = panel.open[row, entry.column]
            if math.isnan(opening):
                continue  # spółką dziś nie handlują
            stop = _exact(opening) * (1 - Decimal(repr(entry.stop_share)))
            proposals[name] = Proposal(
                action=IntentAction.OPEN,
                direction=Direction.LONG,
                stop_loss=stop,
                rationale=entry.rationale,
            )
            order.append(name)
        host.on_proposals(proposals, order)
        while host.pending:
            host.work()
            clock.set(clock.now() + _MINUTE)
        venue.play_session()
        clock.set(session_time(panel.days[row], time(16)))
        host.on_prices()
        equity.append(EquityPoint(clock.now(), venue.equity(), venue.exposure))
    return _result(market, venue, journal, host, equity)


def _result(
    market: StockMarket,
    venue: SimulatedStocks,
    journal: HostJournal,
    host: PortfolioHost,
    equity: list[EquityPoint],
) -> StockResult:
    rate = market.costs.fee_rate(Liquidity.TAKER)
    closed, still_open = [], []
    for instrument_id, fills in sorted(venue.fills.items()):
        labelled = [
            replace(f, kind="kill_switch") if f.decision_id in journal.forced_exits else f
            for f in fills
        ]
        symbol = instrument_id.removesuffix(f".{VENUE}")
        done, current = build_trades(labelled, fee_rate=rate)
        closed += [StockTrade(symbol, t) for t in done]
        still_open += [StockTrade(symbol, current)] if current is not None else []
    closed.sort(key=lambda t: (t.trade.opened_at, t.symbol))
    return StockResult(
        trades=tuple(closed),
        open_trades=tuple(still_open),
        equity=tuple(equity),
        decisions=tuple(journal.decisions),
        kill_switch_events=host.kill_switch.events,
        costs=tuple(venue.costs),
        dividends=venue.dividends,
    )


__all__ = [
    "VENUE",
    "DelistingRules",
    "SimulatedStocks",
    "StockExecution",
    "StockMarket",
    "StockResult",
    "StockTrade",
    "domain_symbol",
    "run_stock_backtest",
    "session_time",
    "stock_instrument",
]
