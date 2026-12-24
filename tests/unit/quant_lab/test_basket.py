"""Symulator koszyka: scenariusze policzone ręcznie i zgodność z silnikiem NautilusTrader."""

from __future__ import annotations

import random
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from aurex_bots.core import Candle, ConfigurationError, KillSwitchLevel, Lifecycle
from aurex_bots.market_data.candles import resample
from aurex_bots.quant_lab.backtest import BacktestSetup, run_backtest
from aurex_bots.quant_lab.basket import (
    BasketMarket,
    BasketResult,
    ExecutionRules,
    HourlyBars,
    run_basket_backtest,
)
from aurex_bots.quant_lab.trades import Trade
from aurex_bots.quant_lab.universe import month_starts
from aurex_bots.strategies import DonchianParams, DonchianTrend, MomentumParams, TimeSeriesMomentum
from aurex_bots.strategy_runtime.basket import BasketSettings
from tests import factories as f
from tests.unit.quant_lab.helpers import (
    BTC,
    COSTS,
    FEE,
    HOUR,
    START,
    ScriptedStrategy,
    day,
    hourly_market,
)

ETH = "ETH/USD.KRAKEN"
Ohlc = tuple[str, str, str, str]
#: Koszt poza opłatą: spread 1 bps i poślizg 4 bps, a opłata liczy się od ceny z poślizgiem.
EXTRA = Decimal("0.0005")
RULES = ExecutionRules(
    host=BasketSettings(entry_limit_pct=Decimal("0.5"), trim_above=Decimal("1.2")),
    stop_extra_bps=Decimal(50),
    delisted_after_days=3,
    delisted_haircut_pct=Decimal(10),
)
#: Te same reguły wykonania co w silniku jednego instrumentu.
PLAIN = ExecutionRules(
    host=BasketSettings(entry_limit_pct=Decimal(0), trim_above=Decimal(1000)),
    stop_extra_bps=Decimal(0),
    delisted_after_days=3,
    delisted_haircut_pct=Decimal(10),
)


def flat(price: str) -> Ohlc:
    return (price, price, price, price)


def bars(candles: Sequence[Candle]) -> HourlyBars:
    columns = [[float(getattr(c, k)) for c in candles] for k in ("open", "high", "low", "close")]
    starts = [int(c.start.timestamp()) for c in candles]
    return HourlyBars.from_columns(starts, *columns)  # type: ignore[arg-type]


def basket_market(hourly: Mapping[str, Sequence[Candle]]) -> BasketMarket:
    ids = sorted(hourly)
    moved = {
        i: [c.model_copy(update={"instrument_id": i}) for c in candles]
        for i, candles in hourly.items()
    }
    return BasketMarket(
        instruments={
            i: f.instrument(
                instrument_id=i,
                symbol=i.partition(".")[0],
                base_currency=i.partition("/")[0],
                taker_fee_rate=str(FEE),
            )
            for i in ids
        },
        costs={i: COSTS.model_copy(update={"instrument_id": i}) for i in ids},
        daily={i: resample(moved[i], 86_400) for i in ids},
        hourly={i: bars(moved[i]) for i in ids},
        baskets=dict.fromkeys(month_starts(START.date(), day(500).date()), tuple(ids)),
    )


def simulate(
    scripts: Mapping[str, Mapping[int, str]],
    *,
    overrides: Mapping[str, Mapping[datetime, Ohlc]] | None = None,
    market: BasketMarket | None = None,
    days: int = 12,
    rules: ExecutionRules = RULES,
    **bot_overrides: Any,
) -> BasketResult:
    """Każda para ma własny scenariusz; decyzje od dnia 5, jak w testach silnika."""
    if market is None:
        market = basket_market({i: hourly_market(days, (overrides or {}).get(i)) for i in scripts})
    strategies = iter([ScriptedStrategy(scripts.get(i, {})) for i in market.instruments])
    return run_basket_backtest(
        market,
        bot=f.bot(
            instruments=[i.partition(".")[0] for i in market.instruments],
            lifecycle=Lifecycle.BACKTEST,
            **bot_overrides,
        ),
        policy=f.policy({"basket": list(market.instruments)}),
        rules=rules,
        capital=Decimal(10_000),
        trade_from=day(5).date(),
        trade_until=day(days).date(),
        new_strategy=lambda: next(strategies),
    )


def cost(quantity: Decimal, price: Decimal, *, buy: bool) -> Decimal:
    fill = price * (1 + EXTRA if buy else 1 - EXTRA)
    return quantity * (fill * FEE + price * EXTRA)


def test_entry_and_exit_fill_at_the_next_open_with_full_costs() -> None:
    overrides = {
        BTC: {
            day(6): ("1004", "1004", "1000", "1000"),
            day(8) + 23 * HOUR: ("1000", "1100", "1000", "1100"),
            day(9): ("1090", "1090", "1000", "1000"),
        }
    }
    result = simulate({BTC: {5: "900", 8: "close"}}, overrides=overrides)
    (item,) = result.trades
    trade = item.trade
    assert (trade.opened_at, trade.closed_at) == (day(6), day(9))
    assert (trade.entry_price, trade.exit_price) == (Decimal(1004), Decimal(1090))
    assert trade.exit_kind == "signal"
    # 0,5% z 10 000 USD; ryzyko liczone od ceny granicznej 1005, a nie od ceny wykonania.
    loss = Decimal(105) + FEE * 1905
    assert trade.quantity == f.instrument().floor_quantity(Decimal(50) / loss)
    assert trade.planned_risk == trade.quantity * loss
    expected = cost(trade.quantity, Decimal(1004), buy=True)
    expected += cost(trade.quantity, Decimal(1090), buy=False)
    assert trade.costs == expected
    assert result.equity[-1].equity == Decimal(10_000) + trade.net_pnl
    assert [p.ts for p in result.equity] == [day(n) for n in range(5, 13)]


def test_entry_above_the_limit_waits_for_the_price_to_come_back() -> None:
    overrides = {
        BTC: {
            day(6): ("1010", "1010", "1006", "1008"),
            day(6) + HOUR: ("1008", "1008", "1005", "1006"),  # sam dotyk limitu to za mało
            day(6) + 2 * HOUR: ("1006", "1006", "1001", "1002"),
        }
    }
    result = simulate({BTC: {5: "900", 8: "close"}}, overrides=overrides)
    (item,) = result.trades
    assert item.trade.opened_at == day(6) + 2 * HOUR
    assert item.trade.entry_price == Decimal(1005)


def test_missed_entry_is_cancelled_at_the_next_decision() -> None:
    higher = {day(6) + n * HOUR: flat("1010") for n in range(24)}
    result = simulate({BTC: {5: "900"}}, overrides={BTC: higher})
    assert result.missed_entries == 1
    assert result.trades == result.open_trades == ()
    assert result.equity[-1].equity == Decimal(10_000)


@pytest.mark.parametrize(
    ("crash", "expected"),
    [
        (("1000", "1000", "850", "880"), Decimal(900)),
        (("800", "820", "790", "810"), Decimal(800)),
        (("1000", "1000", "900", "990"), Decimal(900)),
    ],
)
def test_stop_fills_at_trigger_or_worse_open(crash: Ohlc, expected: Decimal) -> None:
    result = simulate({BTC: {5: "900"}}, overrides={BTC: {day(7) + 5 * HOUR: crash}})
    (item,) = result.trades
    assert item.trade.exit_kind == "stop"
    assert item.trade.exit_price == expected * Decimal("0.995")
    assert item.trade.closed_at == day(7) + 5 * HOUR


def test_stop_works_already_in_the_entry_hour() -> None:
    result = simulate({BTC: {5: "900"}}, overrides={BTC: {day(6): ("1000", "1000", "890", "950")}})
    (item,) = result.trades
    assert item.trade.exit_kind == "stop"
    assert item.trade.opened_at == item.trade.closed_at == day(6)


def test_entry_after_a_gap_below_its_stop_is_a_loss_not_a_bargain() -> None:
    # Pierwsza transakcja po luce jest daleko pod stop-lossem, a potem cena wraca.
    result = simulate({BTC: {5: "900"}}, overrides={BTC: {day(6): ("10", "1000", "10", "1000")}})
    (item,) = result.trades
    assert item.trade.entry_price == Decimal(10)
    assert item.trade.exit_price == Decimal("9.95")
    assert item.trade.net_pnl < 0
    assert Decimal("-0.01") < item.trade.r_multiple < 0


def test_hour_without_trades_blocks_the_order_as_stale() -> None:
    candles = [c for c in hourly_market(12) if c.start != day(6) - HOUR]
    result = simulate({BTC: {5: "900", 6: "900"}}, market=basket_market({BTC: candles}))
    rejected, approved = result.decisions
    assert not rejected.approved
    assert [c.name for c in rejected.checks if not c.passed] == ["data_freshness"]
    assert approved.approved
    assert result.open_trades[0].trade.opened_at == day(7)


def test_waits_for_the_first_trade_after_a_quiet_hour() -> None:
    candles = [c for c in hourly_market(12) if c.start not in {day(6), day(6) + HOUR}]
    result = simulate({BTC: {5: "900"}}, market=basket_market({BTC: candles}))
    assert result.open_trades[0].trade.opened_at == day(6) + 2 * HOUR


def test_withdrawn_pair_is_sold_below_the_last_price() -> None:
    last = day(8)
    candles = [c for c in hourly_market(12, {day(7): flat("950")}) if c.start < last]
    market = basket_market({BTC: candles, ETH: hourly_market(12)})
    result = simulate({BTC: {5: "900"}, ETH: {}}, market=market)
    (item,) = result.trades
    assert item.trade.exit_kind == "delisted"
    assert item.trade.closed_at == last + timedelta(days=3)
    assert item.trade.exit_price == Decimal(900)
    assert result.equity[-1].equity == Decimal(10_000) + item.trade.net_pnl


def test_shared_capital_limits_the_sum_of_positions() -> None:
    # Ciasny stop: BTC bierze ok. 2180 USD, a dla ETH zostaje reszta limitu 2500 USD.
    result = simulate({BTC: {5: "990"}, ETH: {5: "990"}})
    first, second = (t.trade.quantity for t in result.open_trades)
    loss = Decimal(15) + FEE * 1995
    assert first == f.instrument().floor_quantity(Decimal(50) / loss)
    # Wejście w BTC kosztowało trochę kapitału, więc limit dla ETH liczy się od reszty.
    capital = Decimal(10_000) - cost(first, Decimal(1000), buy=True)
    room = capital / 4 - first * 1000
    assert second == f.instrument().floor_quantity(room / 1005)


def test_trimming_brings_exposure_back_to_the_limit() -> None:
    risen = {day(7) + n * HOUR: flat("1500") for n in range(24 * 5)}
    scripts = {BTC: {5: "990"}, ETH: {5: "990"}}
    result = simulate(scripts, overrides={BTC: risen, ETH: risen})
    assert result.trims == 2
    before, after = result.equity[3], result.equity[4]
    assert before.exposure > Decimal("0.3") * before.equity
    # Limit liczony od kapitału sprzed przycięcia, ilości zaokrąglone w dół.
    assert after.exposure == pytest.approx(before.equity / 4, abs=Decimal("0.05"))
    assert after.equity == before.equity - sum(c.total for c in result.costs[2:])
    untouched = simulate(
        scripts, overrides={BTC: risen, ETH: risen}, rules=replace(RULES, host=PLAIN.host)
    )
    assert untouched.trims == 0


def test_account_drawdown_sells_the_whole_basket() -> None:
    crash = day(7) + 5 * HOUR
    fallen = {crash + n * HOUR: flat("300") for n in range(24 * 5)}
    result = simulate({BTC: {5: "990", 9: "250"}, ETH: {5: "990"}}, overrides={BTC: fallen})
    stopped, sold = result.trades
    assert (stopped.instrument_id, stopped.trade.exit_kind) == (BTC, "stop")
    # Strata na luce przekracza 15% konta, więc godzinę później znika także ETH.
    assert (sold.instrument_id, sold.trade.exit_kind) == (ETH, "kill_switch")
    assert sold.trade.closed_at == crash + HOUR
    assert KillSwitchLevel.FLATTEN in {e.level for e in result.kill_switch_events}
    assert result.open_trades == ()


def test_same_input_gives_the_same_result() -> None:
    scripts = {BTC: {5: "900", 8: "close"}, ETH: {6: "950"}}
    assert simulate(scripts) == simulate(scripts)


def test_rejects_inconsistent_data() -> None:
    market = basket_market({BTC: hourly_market(12)})
    with pytest.raises(ConfigurationError, match="Każda para"):
        replace(market, hourly={})
    with pytest.raises(ConfigurationError, match="bez danych"):
        replace(market, baskets={START.date(): (ETH,)})
    cheaper = market.instruments[BTC].model_copy(update={"taker_fee_rate": Decimal("0.001")})
    with pytest.raises(ConfigurationError, match="opłata"):
        replace(market, instruments={BTC: cheaper})
    with pytest.raises(ConfigurationError, match="etapie backtest"):
        run_basket_backtest(
            market,
            bot=f.bot(instruments=["BTC/USD"]),
            policy=f.policy({"basket": [BTC]}),
            rules=RULES,
            capital=Decimal(10_000),
            trade_from=day(5).date(),
            trade_until=day(12).date(),
            new_strategy=lambda: ScriptedStrategy({}),
        )
    late = basket_market({BTC: hourly_market(12)[24 * 7 :]})
    with pytest.raises(ValueError, match="po początku okresu"):
        simulate({BTC: {}}, market=late)


def test_hourly_bars_mark_missing_hours() -> None:
    candles = [c for c in hourly_market(1) if c.start.hour != 3]
    hours = bars(candles)
    assert hours.at(START + 3 * HOUR) is None
    assert hours.at(START - HOUR) is None
    assert hours.at(START + 24 * HOUR) is None
    assert hours.at(START + 4 * HOUR) == (1000.0, 1000.0, 1000.0, 1000.0)
    assert hours.end == START + 24 * HOUR
    empty: list[float] = []
    for starts in ([], [1], [7200, 3600]):
        with pytest.raises(ValueError, match="uporządkowane"):
            HourlyBars.from_columns(starts, empty, empty, empty, empty)  # type: ignore[arg-type]


# --- zgodność z NautilusTrader --------------------------------------------------------------


def random_walk(seed: int, days: int, *, gap_every: int) -> list[Candle]:
    """Ciągłe ceny co godzinę: otwarcie równe poprzedniemu zamknięciu, zmienność ok. 1%."""
    generator = random.Random(seed)  # noqa: S311 - powtarzalne dane testowe
    price = 1000.0
    overrides = {}
    for index in range(days * 24):
        close = max(price * (1 + generator.gauss(0.0004, 0.011)), 50.0)
        high = max(price, close) * (1 + abs(generator.gauss(0, 0.004)))
        low = min(price, close) * (1 - abs(generator.gauss(0, 0.004)))
        o, h, low_text, c = (f"{v:.1f}" for v in (price, high, low, close))
        overrides[START + index * HOUR] = (o, h, low_text, c)
        price = float(c)
    candles = hourly_market(days, overrides)
    return [c for n, c in enumerate(candles) if n % gap_every != gap_every - 1]


def comparable(trades: Sequence[Trade]) -> list[tuple[object, ...]]:
    return [(t.entry_price, t.exit_price, t.exit_kind) for t in trades]


@pytest.mark.parametrize("seed", [1, 2, 3])
@pytest.mark.parametrize("name", ["momentum", "donchian"])
def test_matches_the_single_instrument_engine(name: str, seed: int) -> None:
    """Ta sama strategia i dane w obu silnikach dają te same transakcje i kapitał."""
    days = 420
    hourly = random_walk(seed, days, gap_every=101)
    daily = resample(hourly, 86_400)

    def strategy() -> TimeSeriesMomentum | DonchianTrend:
        if name == "momentum":
            return TimeSeriesMomentum(
                MomentumParams(horizons_days=(5, 10, 20), atr_days=5, stop_atr=Decimal(2))
            )
        return DonchianTrend(DonchianParams(entry_days=10, atr_days=5, stop_atr=Decimal(2)))

    bot = f.bot(instruments=["BTC/USD"], lifecycle=Lifecycle.BACKTEST, strategy=strategy().name)
    market = basket_market({BTC: hourly})
    reference = run_backtest(
        BacktestSetup(
            bot=bot,
            instrument=market.instruments[BTC],
            policy=f.policy(),
            costs=COSTS,
            capital=Decimal(10_000),
            trade_from=day(60),
            trade_until=day(days),
        ),
        strategy(),
        daily=daily,
        hourly=hourly,
    )
    result = run_basket_backtest(
        market,
        bot=bot,
        policy=f.policy({"basket": [BTC]}),
        rules=PLAIN,
        capital=Decimal(10_000),
        trade_from=day(60).date(),
        trade_until=day(days).date(),
        new_strategy=strategy,
    )
    assert len(result.trades) >= 5
    assert comparable([t.trade for t in result.trades]) == comparable(reference.trades)
    assert result.missed_entries == len(reference.problems)
    for ours, theirs in zip(result.equity, reference.equity, strict=True):
        assert ours.ts == theirs.ts
        # Silnik księguje w centach, a ilości zaokrągla się od minimalnie innego kapitału.
        assert ours.equity == pytest.approx(theirs.equity, abs=Decimal("0.5"))
