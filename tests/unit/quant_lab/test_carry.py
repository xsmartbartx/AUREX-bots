from __future__ import annotations

import itertools
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from aurex_bots.core import (
    Candle,
    ConfigurationError,
    FeeSchedule,
    FeeTier,
    InstrumentType,
    Liquidity,
    OrderSide,
)
from aurex_bots.processing import CostModel, SlippageModel
from aurex_bots.quant_lab.carry import (
    CarryHistory,
    CarryInstrument,
    CarryResult,
    ExitReason,
    MarginRules,
    _RollingMean,
    run_carry_backtest,
)
from aurex_bots.quant_lab.turnover import DailyTurnover
from aurex_bots.strategies import CarryParams, FundingCarry

START = datetime(2024, 1, 10, tzinfo=UTC)
WARMUP = 48
HOUR = timedelta(hours=1)
D = Decimal
RULES = MarginRules(
    spot_share=D("0.6"),
    rebalance_below=D("0.3"),
    maintenance=D("0.05"),
    max_drawdown=D("0.10"),
)
PARAMS = CarryParams(window_days=2, enter_annual_pct=D(10), exit_annual_pct=D(0))
#: 0,01% na godzinę, czyli 87,6% rocznie.
HIGH = D("0.0001")

type Prices = Callable[[int], Decimal | None]


def costs(kind: InstrumentType, taker: str, spread: str = "0") -> CostModel:
    return CostModel(
        instrument_id="BTC/USD.KRAKEN",
        instrument_type=kind,
        fees=FeeSchedule(
            source="test",
            checked_on=START.date(),
            volume_currency="USD",
            tiers=(FeeTier(min_volume=D(0), taker_rate=D(taker), maker_rate=D(taker) / 2),),
        ),
        volume_30d=D(0),
        half_spread_bps=D(spread),
        slippage=SlippageModel(base_bps=D(0), impact_bps=D(0)),
        latency_ms=0,
        funding_rate_per_8h=D(0),
    )


def instrument(
    days: int,
    *,
    price: Prices = lambda _: D(100),
    perpetual: Prices | None = None,
    high: Prices | None = None,
    rate: Prices = lambda _: HIGH,
    spot_fee: str = "0",
    futures_fee: str = "0",
    name: str = "BTC",
) -> CarryInstrument:
    """Cena w funkcji godziny badania; godziny ujemne to rozbieg sygnału."""
    hours = range(-WARMUP, days * 24)
    perp = perpetual or price

    def funding(hour: int) -> Decimal | None:
        relative, spot = rate(hour), price(hour)
        return None if relative is None else relative * (spot or D(100))

    first = START - WARMUP * HOUR
    daily = [
        Candle(
            instrument_id=f"{name}/USD.KRAKEN",
            interval=86_400,
            start=START - timedelta(days=5) + timedelta(days=n),
            open=D(100),
            high=D(100),
            low=D(100),
            close=D(100),
            volume=D(1_000_000),
        )
        for n in range(days + 5)
    ]
    return CarryInstrument(
        spot=f"{name}/USD.KRAKEN",
        perpetual=f"{name}/USD-PERP.KRAKEN",
        lot=D("0.001"),
        spot_costs=costs(InstrumentType.SPOT, spot_fee),
        perpetual_costs=costs(InstrumentType.PERPETUAL, futures_fee),
        turnover=DailyTurnover(daily),
        history=CarryHistory(
            first=first,
            spot_open=[price(h) for h in hours],
            spot_close=[price(h) for h in hours],
            perpetual_open=[perp(h) for h in hours],
            perpetual_high=[(high or perp)(h) for h in hours],
            perpetual_close=[perp(h) for h in hours],
            funding=[funding(h) for h in hours],
            relative_funding=[rate(h) for h in hours],
        ),
    )


def run(items: Sequence[CarryInstrument], days: int, params: CarryParams = PARAMS) -> CarryResult:
    return run_carry_backtest(
        items, params, RULES, capital=D(1000), start=START, end=START + timedelta(days=days)
    )


def test_flat_market_earns_exactly_the_funding() -> None:
    result = run([instrument(3)], 3)
    # 600 USD w spocie po 100 USD to 6 sztuk; wejście o 1:00, więc 71 godzin po 0,01 USD od sztuki.
    (trade,) = result.trades
    assert trade.opened_at == START + HOUR
    assert trade.quantity == 6
    assert trade.funding == 71 * 6 * D("0.01")
    assert trade.profit == trade.funding
    assert trade.basis == 0
    assert trade.reason is ExitReason.END
    assert result.points[-1].equity == 1000 + trade.funding


def test_costs_of_all_four_orders_are_charged() -> None:
    item = instrument(
        3, rate=lambda h: HIGH if h < 24 else -HIGH * 5, spot_fee="0.008", futures_fee="0.0005"
    )
    result = run([item], 3)
    (trade,) = result.trades
    assert trade.reason is ExitReason.SIGNAL
    # Budżet 600 USD obejmuje opłatę, z zaokrągleniem w dół do 0,001.
    assert trade.quantity == D("5.952")
    value = trade.quantity * 100
    assert trade.costs == 2 * value * D("0.008") + 2 * value * D("0.0005")
    assert trade.profit == trade.funding - trade.costs
    assert [(f.instrument_id, f.side) for f in result.fills] == [
        ("BTC/USD.KRAKEN", OrderSide.BUY),
        ("BTC/USD-PERP.KRAKEN", OrderSide.SELL),
        ("BTC/USD.KRAKEN", OrderSide.SELL),
        ("BTC/USD-PERP.KRAKEN", OrderSide.BUY),
    ]


@pytest.mark.parametrize("slope", ["0.1", "-0.1"])
def test_price_moves_cancel_out(slope: str) -> None:
    item = instrument(5, price=lambda h: D(100) + max(h, 0) * D(slope), rate=lambda _: HIGH)
    (trade,) = run([item], 5).trades
    assert trade.basis == 0
    assert trade.reductions == 0


def test_widening_basis_costs_money_until_it_closes() -> None:
    # Perpetual drożeje o 1 USD ponad spot od drugiego dnia.
    item = instrument(3, perpetual=lambda h: D(100) if h < 24 else D(101))
    result = run([item], 3)
    assert result.trades[0].basis == -6
    day_two = result.points[2]
    assert day_two.equity - result.points[1].equity == day_two.funding - 6


def test_margin_is_topped_up_after_a_rally() -> None:
    item = instrument(4, price=lambda h: D(100) if h < 30 else D(130), rate=lambda _: D("0.00002"))
    result = run([item], 4)
    (trade,) = result.trades
    assert trade.reductions == 1
    sold, bought = result.fills[2:4]
    assert (sold.side, bought.side) == (OrderSide.SELL, OrderSide.BUY)
    assert sold.quantity == bought.quantity
    assert sold.ts == START + 31 * HOUR
    # Po operacji depozyt wraca do 2/3 wartości kontraktów, a wynik ceny dalej się znosi.
    left = trade.quantity - sold.quantity
    funded = sum(
        (6 * D("0.00002") * (D(100) if h < 30 else D(130)) for h in range(1, 31)), start=D(0)
    )
    margin = 400 - 6 * D(30) + funded + sold.quantity * 130
    assert margin / (left * 130) == pytest.approx(D(2) / 3, abs=D("0.0005"))
    assert trade.basis == 0


def test_spike_liquidates_the_short_leg() -> None:
    # Szczyt jednej godziny: 1000 USD kapitału, 6 sztuk; depozyt 400 USD nie wystarcza przy 165.
    item = instrument(3, high=lambda h: D(165) if h == 30 else D(100), rate=lambda _: D("0.00002"))
    result = run([item], 3)
    first = result.trades[0]
    assert first.reason is ExitReason.LIQUIDATED
    assert first.closed_at == START + 31 * HOUR
    assert result.liquidations == 1
    # Został tylko spot: 600 USD z 1000.
    assert first.profit == -400
    assert result.fills[2].side is OrderSide.SELL
    assert result.fills[2].instrument_id == "BTC/USD.KRAKEN"


def test_liquidation_threshold_matches_the_rules() -> None:
    # Depozyt 400 + 600 - 6p = 5% z 6p, więc p = 1000 / 6,3 = 158,73.
    def survives(peak: str) -> bool:
        item = instrument(
            3, high=lambda h: D(peak) if h == 30 else D(100), rate=lambda _: HIGH / 100
        )
        params = CarryParams(window_days=2, enter_annual_pct=D("0.1"), exit_annual_pct=D(0))
        return run([item], 3, params).liquidations == 0

    assert survives("158.7")
    assert not survives("158.8")


def test_drawdown_limit_closes_everything_for_good() -> None:
    crash = instrument(6, high=lambda h: D(165) if h == 30 else D(100))
    calm = instrument(6, name="ETH")
    result = run([crash, calm], 6)
    # Strata 200 USD z 1000: likwidacja jednej monety zatrzymuje cały bot.
    assert result.halted_at == START + 31 * HOUR
    assert {t.reason for t in result.trades} == {ExitReason.LIQUIDATED, ExitReason.DRAWDOWN}
    assert all(t.closed_at == START + 31 * HOUR for t in result.trades)
    assert result.points[-1].engaged == 0


def test_orders_wait_for_both_prices() -> None:
    item = instrument(3, perpetual=lambda h: None if h in {1, 2} else D(100))
    result = run([item], 3)
    assert {f.ts for f in result.fills[:2]} == {START + 3 * HOUR}


def test_missing_rate_pays_nothing() -> None:
    item = instrument(3, rate=lambda h: None if h == 40 else HIGH)
    assert run([item], 3).trades[0].funding == 70 * 6 * D("0.01")


def test_decision_ignores_the_future() -> None:
    known = instrument(4)
    changed = instrument(4, rate=lambda h: HIGH if h < 48 else -HIGH * 5)
    before, after = run([known], 4), run([changed], 4)
    assert before.points[:3] == after.points[:3]
    assert before.fills[:2] == after.fills[:2]
    # Fatalne stawki zaczynają się o północy, więc wyjście najwcześniej po następnej decyzji.
    assert after.trades[0].closed_at == START + timedelta(days=3, hours=1)


def test_books_balance() -> None:
    def price(hour: int) -> Decimal:
        return D(100) + (max(hour, 0) % 50)

    def rate(hour: int) -> Decimal:
        return HIGH if (hour // 72) % 2 == 0 else -HIGH

    items = [
        instrument(20, price=price, rate=rate, spot_fee="0.008", futures_fee="0.0005", name=name)
        for name in ("BTC", "ETH")
    ]
    result = run(items, 20)
    assert len(result.trades) > 4
    profit = sum((t.profit for t in result.trades), start=D(0))
    assert result.points[-1].equity == pytest.approx(1000 + profit)
    for name in ("funding", "costs"):
        by_day = sum((getattr(p, name) for p in result.points), start=D(0))
        by_trade = sum((getattr(t, name) for t in result.trades), start=D(0))
        assert by_day == pytest.approx(by_trade)
    assert all(p.engaged <= a.equity for a, p in itertools.pairwise(result.points))
    starts = [p.ts for p in result.points]
    assert starts == [START + timedelta(days=n) for n in range(21)]


def test_maker_orders_apply_to_spot_only() -> None:
    item = instrument(3, spot_fee="0.008", futures_fee="0.0005")
    item = type(item)(
        **{**{n: getattr(item, n) for n in item.__slots__}, "spot_liquidity": Liquidity.MAKER}
    )
    spot, perpetual = run([item], 3).fills[:2]
    assert spot.cost.fee / spot.cost.notional == D("0.004")
    assert perpetual.cost.fee / perpetual.cost.notional == D("0.0005")


def test_running_mean_matches_the_strategy() -> None:
    strategy = FundingCarry(PARAMS)
    rates = [None if n % 37 == 5 else D(n % 11 - 4) / 100_000 for n in range(300)]
    running = _RollingMean(strategy, rates)
    for row in range(301):
        expected, found = strategy.annual_rate_pct(rates[:row]), running.before(row)
        assert (found is None) == (expected is None)
        if expected is not None:
            assert found == pytest.approx(expected)


def test_capital_too_small_for_one_lot_stays_in_cash() -> None:
    item = instrument(3, price=lambda _: D(10_000_000))
    result = run([item], 3)
    assert not result.trades
    assert result.points[-1].equity == 1000


def test_history_must_cover_the_period() -> None:
    with pytest.raises(ConfigurationError, match="nie obejmuje"):
        run([instrument(3)], 4)


def test_uneven_columns_are_refused() -> None:
    history = instrument(3).history
    values = {n: getattr(history, n) for n in history.__slots__}
    with pytest.raises(ValueError, match="równą długość"):
        CarryHistory(**{**values, "funding": history.funding[:-1]})


def test_margin_rules_must_be_ordered() -> None:
    with pytest.raises(ValueError, match="podtrzymujący"):
        MarginRules(D("0.6"), D("0.8"), D("0.05"), D("0.1"))
