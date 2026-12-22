"""Symulator pozycji z dwóch nóg: spot kupiony, taki sam perpetual sprzedany.

Reguły wykonania, depozytu i likwidacji opisuje ``docs/strategies/funding-carry.md``. Każda
moneta ma własną część kapitału i własny depozyt (jak depozyt izolowany na giełdzie), więc
strata na jednej nie zabiera pieniędzy drugiej. Wspólny jest tylko limit obsunięcia bota.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from enum import StrEnum

from aurex_bots.core import ConfigurationError, Liquidity, OrderSide
from aurex_bots.core.money import ceil_to_step, floor_to_step
from aurex_bots.processing import CostBreakdown, CostModel
from aurex_bots.quant_lab.turnover import DailyTurnover
from aurex_bots.strategies import CarryParams, FundingCarry
from aurex_bots.strategies.carry import HOURS_PER_DAY, HOURS_PER_YEAR

_HOUR = timedelta(hours=1)
_ZERO = Decimal(0)
_HUNDRED = Decimal(100)

#: Wartość na godzinę; ``None``, gdy w tej godzinie nie ma danych.
Hourly = Sequence[Decimal | None]


@dataclass(frozen=True, slots=True)
class CarryHistory:
    """Historia jednej monety godzina po godzinie. Wszystkie ciągi zaczynają się w ``first``."""

    first: datetime
    spot_open: Hourly
    spot_close: Hourly
    perpetual_open: Hourly
    perpetual_high: Hourly
    perpetual_close: Hourly
    #: Opłata za godzinę w walucie kwotowanej za jedną sztukę monety; dodatnia = long płaci.
    funding: Hourly
    #: Ta sama opłata jako ułamek ceny spot; z niej liczy się sygnał.
    relative_funding: Hourly

    def __post_init__(self) -> None:
        sizes = {len(getattr(self, name)) for name in self.__slots__ if name != "first"}
        if len(sizes) != 1 or self.first.replace(minute=0, second=0, microsecond=0) != self.first:
            msg = "Ciągi muszą mieć równą długość i zaczynać się o pełnej godzinie"
            raise ValueError(msg)

    @property
    def end(self) -> datetime:
        return self.first + len(self.funding) * _HOUR


@dataclass(frozen=True, slots=True)
class CarryInstrument:
    spot: str
    perpetual: str
    #: Krok ilości, wspólny dla obu nóg, żeby były dokładnie równe.
    lot: Decimal
    spot_costs: CostModel
    perpetual_costs: CostModel
    turnover: DailyTurnover
    history: CarryHistory
    #: Maker tylko w próbie czułości; badanie zakłada zlecenia taker na obu nogach.
    spot_liquidity: Liquidity = Liquidity.TAKER


@dataclass(frozen=True, slots=True)
class MarginRules:
    #: Część kapitału monety w spocie; reszta to depozyt perpetuala.
    spot_share: Decimal
    #: Depozyt do wartości kontraktów, poniżej którego zmniejszamy obie nogi.
    rebalance_below: Decimal
    #: Depozyt do wartości kontraktów, poniżej którego giełda likwiduje pozycję.
    maintenance: Decimal
    #: Obsunięcie całego kapitału, które zamyka bota na stałe.
    max_drawdown: Decimal

    def __post_init__(self) -> None:
        if not _ZERO < self.maintenance < self.rebalance_below < self.target_ratio:
            msg = "Depozyt: podtrzymujący < próg dosypania < początkowy"
            raise ValueError(msg)

    @property
    def target_ratio(self) -> Decimal:
        """Początkowy depozyt do wartości kontraktów."""
        return (1 - self.spot_share) / self.spot_share


class ExitReason(StrEnum):
    SIGNAL = "signal"
    LIQUIDATED = "liquidated"
    DRAWDOWN = "drawdown"
    END = "end"


@dataclass(frozen=True, slots=True)
class CarryFill:
    ts: datetime
    instrument_id: str
    side: OrderSide
    quantity: Decimal
    reference_price: Decimal
    cost: CostBreakdown
    purpose: str


@dataclass(frozen=True, slots=True)
class CarryTrade:
    """Pozycja od otwarcia obu nóg do zamknięcia ostatniej."""

    spot: str
    opened_at: datetime
    closed_at: datetime
    reason: ExitReason
    quantity: Decimal
    capital: Decimal
    profit: Decimal
    funding: Decimal
    costs: Decimal
    reductions: int

    @property
    def basis(self) -> Decimal:
        """Reszta wyniku: rozjazd cen spot i perpetual oraz, przy likwidacji, utrata depozytu."""
        return self.profit - self.funding + self.costs


@dataclass(frozen=True, slots=True)
class CarryPoint:
    """Stan o północy UTC."""

    ts: datetime
    equity: Decimal
    #: Kapitał zajęty pozycją w minionej dobie, ważony godzinami.
    engaged: Decimal
    spot_value: Decimal
    funding: Decimal
    costs: Decimal


@dataclass(frozen=True, slots=True)
class CarryResult:
    points: tuple[CarryPoint, ...]
    trades: tuple[CarryTrade, ...]
    fills: tuple[CarryFill, ...]
    halted_at: datetime | None

    @property
    def liquidations(self) -> int:
        return sum(t.reason is ExitReason.LIQUIDATED for t in self.trades)


@dataclass(slots=True)
class _Open:
    at: datetime
    quantity: Decimal
    capital: Decimal
    funding: Decimal = _ZERO
    costs: Decimal = _ZERO
    reductions: int = 0
    liquidated: bool = False


@dataclass(slots=True)
class _Sleeve:
    """Kapitał i pozycja jednej monety.

    ``wallet`` to rachunek perpetuala: depozyt i wpływ ze sprzedaży kontraktów. Kapitał na nim
    przy cenie ``p`` to ``wallet - short * p``.
    """

    instrument: CarryInstrument
    strategy: FundingCarry
    rules: MarginRules
    cash: Decimal
    rates: _RollingMean
    fills: list[CarryFill]
    trades: list[CarryTrade]
    spot: Decimal = _ZERO
    short: Decimal = _ZERO
    wallet: Decimal = _ZERO
    spot_price: Decimal | None = None
    perpetual_price: Decimal | None = None
    position: _Open | None = None
    pending: ExitReason | None = None
    entering: bool = False
    reducing: bool = False
    day_start: Decimal = _ZERO
    engaged_hours: int = 0
    day_funding: Decimal = _ZERO
    day_costs: Decimal = _ZERO

    # --- wycena ---------------------------------------------------------------------

    def margin(self, price: Decimal) -> Decimal:
        return self.wallet - self.short * price

    @property
    def spot_value(self) -> Decimal:
        return self.spot * self.spot_price if self.spot and self.spot_price else _ZERO

    @property
    def equity(self) -> Decimal:
        margin = self.margin(self.perpetual_price) if self.perpetual_price else self.wallet
        return self.cash + self.spot_value + margin

    # --- zlecenia -------------------------------------------------------------------

    def _fill(
        self,
        *,
        spot: bool,
        side: OrderSide,
        quantity: Decimal,
        price: Decimal,
        at: datetime,
        why: str,
    ) -> Decimal:
        """Wykonuje zlecenie i zwraca zmianę gotówki po kosztach."""
        item = self.instrument
        cost = self._estimate(spot=spot, side=side, quantity=quantity, price=price, at=at)
        name = item.spot if spot else item.perpetual
        self.fills.append(CarryFill(at, name, side, quantity, price, cost, why))
        self.day_costs += cost.total
        if self.position is not None:
            self.position.costs += cost.total
        value = quantity * price
        return (-value if side is OrderSide.BUY else value) - cost.total

    def _estimate(
        self, *, spot: bool, side: OrderSide, quantity: Decimal, price: Decimal, at: datetime
    ) -> CostBreakdown:
        item = self.instrument
        model = item.spot_costs if spot else item.perpetual_costs
        return model.estimate(
            side,
            quantity,
            price,
            liquidity=item.spot_liquidity if spot else Liquidity.TAKER,
            adv_notional=item.turnover.average(at),
        )

    def _enter(self, at: datetime, spot: Decimal, perpetual: Decimal) -> None:
        budget = self.cash * self.rules.spot_share
        rough = budget / spot
        cost = self._estimate(spot=True, side=OrderSide.BUY, quantity=rough, price=spot, at=at)
        quantity = floor_to_step(rough / (1 + cost.total / cost.notional), self.instrument.lot)
        if quantity <= 0:
            return
        self.position = _Open(at, quantity, capital=self.cash)
        self.cash += self._fill(
            spot=True, side=OrderSide.BUY, quantity=quantity, price=spot, at=at, why="wejście"
        )
        self.wallet, self.cash = self.cash, _ZERO
        self.wallet += self._fill(
            spot=False,
            side=OrderSide.SELL,
            quantity=quantity,
            price=perpetual,
            at=at,
            why="wejście",
        )
        self.spot = self.short = quantity

    def close(self, at: datetime, spot: Decimal, perpetual: Decimal, reason: ExitReason) -> None:
        position = self.position
        if position is None:
            return
        self.cash += self._fill(
            spot=True, side=OrderSide.SELL, quantity=self.spot, price=spot, at=at, why="wyjście"
        )
        if self.short:
            self.wallet += self._fill(
                spot=False,
                side=OrderSide.BUY,
                quantity=self.short,
                price=perpetual,
                at=at,
                why="wyjście",
            )
        self.cash += self.wallet
        self.spot = self.short = self.wallet = _ZERO
        self.trades.append(
            CarryTrade(
                spot=self.instrument.spot,
                opened_at=position.at,
                closed_at=at,
                reason=ExitReason.LIQUIDATED if position.liquidated else reason,
                quantity=position.quantity,
                capital=position.capital,
                profit=self.cash - position.capital,
                funding=position.funding,
                costs=position.costs,
                reductions=position.reductions,
            )
        )
        self.position = None

    def _reduce(self, at: datetime, spot: Decimal, perpetual: Decimal) -> None:
        """Zmniejsza obie nogi o tyle samo i przenosi wpływ ze spotu na depozyt."""
        target = self.rules.target_ratio
        missing = target * self.short * perpetual - self.margin(perpetual)
        if missing <= 0 or self.position is None:
            return
        wanted = ceil_to_step(missing / (perpetual * (1 + target)), self.instrument.lot)
        quantity = min(wanted, self.short)
        self.position.reductions += 1
        self.wallet += self._fill(
            spot=True, side=OrderSide.SELL, quantity=quantity, price=spot, at=at, why="depozyt"
        )
        self.wallet += self._fill(
            spot=False, side=OrderSide.BUY, quantity=quantity, price=perpetual, at=at, why="depozyt"
        )
        self.spot -= quantity
        self.short -= quantity

    # --- przebieg godziny -------------------------------------------------------------

    def open_hour(self, row: int, at: datetime) -> None:
        """Zaległe zlecenia po cenie otwarcia. Bez ceny którejś nogi czekają na następną godzinę."""
        history = self.instrument.history
        spot, perpetual = history.spot_open[row], history.perpetual_open[row]
        if spot is None or perpetual is None:
            return
        if self.pending is not None:
            self.close(at, spot, perpetual, self.pending)
        elif self.entering:
            self._enter(at, spot, perpetual)
        elif self.reducing:
            self._reduce(at, spot, perpetual)
        self.pending, self.entering, self.reducing = None, False, False

    def hold_hour(self, row: int) -> None:
        """Finansowanie, najwyższa cena godziny i depozyt na jej koniec."""
        history = self.instrument.history
        self.spot_price = history.spot_close[row] or self.spot_price
        self.perpetual_price = history.perpetual_close[row] or self.perpetual_price
        if self.position is None:
            return
        self.engaged_hours += 1
        paid = self.short * (history.funding[row] or _ZERO)
        self.wallet += paid
        self.day_funding += paid
        self.position.funding += paid
        high = history.perpetual_high[row]
        if self.short and high and self.margin(high) < self.rules.maintenance * self.short * high:
            self.wallet = self.short = _ZERO
            self.position.liquidated = True
            self.pending = ExitReason.LIQUIDATED
        price = self.perpetual_price
        if self.short and price:
            self.reducing = self.margin(price) < self.rules.rebalance_below * self.short * price

    def decide(self, row: int) -> None:
        """Decyzja o północy, z godzin zakończonych przed ``row``."""
        if self.pending is not None:
            return
        rate = self.rates.before(row)
        wanted = self.strategy.wants_position(rate, holding=self.position is not None)
        if self.position is not None and not wanted:
            self.pending = ExitReason.SIGNAL
        self.entering = self.position is None and wanted

    def close_day(self) -> tuple[Decimal, Decimal, Decimal]:
        """Zajęty kapitał, finansowanie i koszty minionej doby; zeruje liczniki."""
        engaged = self.day_start * self.engaged_hours / HOURS_PER_DAY
        closed = engaged, self.day_funding, self.day_costs
        self.day_start = self.equity
        self.engaged_hours, self.day_funding, self.day_costs = 0, _ZERO, _ZERO
        return closed


@dataclass(slots=True)
class _RollingMean:
    """To samo co ``FundingCarry.annual_rate_pct`` dla każdej godziny, z sum narastających."""

    strategy: FundingCarry
    rates: Hourly
    _sums: list[Decimal] = field(init=False)
    _counts: list[int] = field(init=False)

    def __post_init__(self) -> None:
        total, count = _ZERO, 0
        self._sums, self._counts = [total], [count]
        for rate in self.rates:
            if rate is not None:
                total += rate
                count += 1
            self._sums.append(total)
            self._counts.append(count)

    def before(self, row: int) -> Decimal | None:
        params = self.strategy.params
        first = max(row - params.window_hours, 0)
        known = self._counts[row] - self._counts[first]
        if known * 100 < params.min_coverage_pct * params.window_hours:
            return None
        return (self._sums[row] - self._sums[first]) / known * HOURS_PER_YEAR * _HUNDRED


def _point(ts: datetime, sleeves: Sequence[_Sleeve]) -> CarryPoint:
    days = [s.close_day() for s in sleeves]
    return CarryPoint(
        ts=ts,
        equity=sum((s.equity for s in sleeves), start=_ZERO),
        engaged=sum((d[0] for d in days), start=_ZERO),
        spot_value=sum((s.spot_value for s in sleeves), start=_ZERO),
        funding=sum((d[1] for d in days), start=_ZERO),
        costs=sum((d[2] for d in days), start=_ZERO),
    )


def run_carry_backtest(
    instruments: Sequence[CarryInstrument],
    params: CarryParams,
    rules: MarginRules,
    *,
    capital: Decimal,
    start: datetime,
    end: datetime,
) -> CarryResult:
    """Od północy ``start`` do północy ``end``. Pozycja otwarta na końcu jest zamykana."""
    for item in instruments:
        if item.history.first > start or item.history.end < end:
            msg = f"Historia {item.spot} nie obejmuje całego okresu"
            raise ConfigurationError(msg)
    strategy = FundingCarry(params)
    fills: list[CarryFill] = []
    trades: list[CarryTrade] = []
    share = capital / len(instruments)
    sleeves = [
        _Sleeve(
            instrument=item,
            strategy=strategy,
            rules=rules,
            cash=share,
            rates=_RollingMean(strategy, item.history.relative_funding),
            fills=fills,
            trades=trades,
            day_start=share,
        )
        for item in instruments
    ]
    offsets = [(start - s.instrument.history.first) // _HOUR for s in sleeves]
    points = [CarryPoint(start, capital, _ZERO, _ZERO, _ZERO, _ZERO)]
    peak, halted_at = capital, None
    hours = (end - start) // _HOUR
    for hour in range(hours):
        at = start + hour * _HOUR
        midnight = hour % HOURS_PER_DAY == 0
        if midnight and hour:
            points.append(_point(at, sleeves))
        for sleeve, offset in zip(sleeves, offsets, strict=True):
            sleeve.open_hour(offset + hour, at)
            if midnight and halted_at is None:
                sleeve.decide(offset + hour)
            sleeve.hold_hour(offset + hour)
        equity = sum((s.equity for s in sleeves), start=_ZERO)
        peak = max(peak, equity)
        if halted_at is None and equity <= peak * (1 - rules.max_drawdown):
            halted_at = at + _HOUR
            for sleeve in sleeves:
                sleeve.entering = False
                if sleeve.position is not None:
                    sleeve.pending = sleeve.pending or ExitReason.DRAWDOWN
    for sleeve in sleeves:
        if sleeve.position is not None and sleeve.spot_price and sleeve.perpetual_price:
            sleeve.close(end, sleeve.spot_price, sleeve.perpetual_price, ExitReason.END)
    points.append(_point(end, sleeves))
    trades.sort(key=lambda t: (t.opened_at, t.spot))
    return CarryResult(tuple(points), tuple(trades), tuple(fills), halted_at)


__all__ = [
    "CarryFill",
    "CarryHistory",
    "CarryInstrument",
    "CarryPoint",
    "CarryResult",
    "CarryTrade",
    "ExitReason",
    "MarginRules",
    "run_carry_backtest",
]
