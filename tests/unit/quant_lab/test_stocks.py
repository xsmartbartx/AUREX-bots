"""Symulator akcji: scenariusze policzone ręcznie i zgodność kasy z wynikami transakcji."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, time
from decimal import Decimal
from typing import Any

import numpy as np
import pytest

from aurex_bots.core import ConfigurationError, FeeSchedule, FeeTier, KillSwitchLevel, Lifecycle
from aurex_bots.processing import CostModel
from aurex_bots.processing.stock_panel import StockPanel
from aurex_bots.quant_lab.stocks import (
    StockExecution,
    StockMarket,
    StockResult,
    run_stock_backtest,
    session_time,
    stock_instrument,
)
from aurex_bots.risk import RiskPolicy
from aurex_bots.strategies.stocks import (
    Breakout,
    BreakoutParams,
    StockDecision,
    StockEntry,
    StockHoldings,
    StockSignals,
    StockUniverseRules,
    liquid_universe,
)
from tests import factories as f
from tests.unit.stock_panels import panel

FEE = Decimal("0.001")
#: Opłata 10 bps, spread 5 i poślizg 5; opłata liczy się od ceny z poślizgiem.
BUY = Decimal("0.001") + FEE * Decimal("1.001")
SELL = Decimal("0.001") + FEE * Decimal("0.999")
CAPITAL = Decimal(100_000)
OPEN = time(9, 30)
RULES = StockExecution.model_validate(
    {
        "entry_limit_pct": 1,
        "stop_extra_bps": 100,
        "dividend_tax_pct": 15,
        "delisting": {
            "after_sessions": 2,
            "haircut_pct": 1,
            "failure_drop_pct": 40,
            "failure_window": 5,
            "failure_haircut_pct": 99,
        },
    }
)
COSTS = CostModel.model_validate(
    {
        "instrument_id": "ANY.ALPACA",
        "instrument_type": "spot",
        "fees": FeeSchedule(
            source="test",
            checked_on=date(2026, 12, 23),
            volume_currency="USD",
            tiers=(FeeTier(min_volume=Decimal(0), taker_rate=FEE, maker_rate=FEE),),
        ),
        "volume_30d": "0",
        "half_spread_bps": "5",
        "slippage": {"base_bps": "5", "impact_bps": "0"},
        "latency_ms": 0,
        "funding_rate_per_8h": "0",
    }
)


class Script:
    """Decyzje według numeru sesji, po której zapadają: ``+AAA 0.1`` kupno, ``-AAA`` sprzedaż."""

    def __init__(self, prices: StockPanel, steps: Mapping[int, Sequence[str]]) -> None:
        self.symbols = prices.symbols
        self.steps = steps
        self.seen: dict[int, StockHoldings] = {}

    def decide(self, row: int, holdings: StockHoldings) -> StockDecision:
        self.seen[row] = holdings
        exits, entries = {}, []
        for step in self.steps.get(row, ()):
            symbol, _, stop = step[1:].partition(" ")
            column = self.symbols.index(symbol)
            if step.startswith("+"):
                entries.append(StockEntry(column, float(stop), "scenariusz"))
            else:
                exits[column] = "scenariusz"
        return StockDecision(exits, tuple(entries))


def simulate(
    prices: StockPanel,
    signals: StockSignals,
    *,
    policy: RiskPolicy | None = None,
    first: int = 1,
    costs: CostModel = COSTS,
    rules: StockExecution = RULES,
    **risk: Any,
) -> StockResult:
    limits = {"daily_loss_limit_pct": 5, "max_drawdown_pct": 20, "max_effective_leverage": 1}
    return run_stock_backtest(
        StockMarket(prices, ~np.isnan(prices.close), costs),
        signals,
        bot=f.bot(
            bot_id="stocks-test",
            venue="ALPACA",
            account="paper",
            instruments=[s.replace(".", "/") for s in prices.symbols],
            lifecycle=Lifecycle.BACKTEST,
            risk={"risk_per_trade_pct": "0.5", "max_orders_per_minute": 10, **limits, **risk},
        ),
        policy=policy or stock_policy(),
        rules=rules,
        capital=CAPITAL,
        trade_from=prices.days[first],
        trade_until=date(2030, 1, 1),
    )


def stock_policy(**overrides: Any) -> RiskPolicy:
    limits = {
        "bot_daily_loss_pct": 5,
        "account_daily_loss_pct": 6,
        "bot_max_drawdown_pct": 20,
        "account_max_drawdown_pct": 25,
        "max_effective_leverage": 1,
        "max_instrument_exposure_pct": 10,
        "price_band_pct": 2,
    }
    return f.policy(**{**limits, **overrides})


def run(prices: StockPanel, steps: Mapping[int, Sequence[str]], **options: Any) -> StockResult:
    return simulate(prices, Script(prices, steps), **options)


class TestTrade:
    def test_buys_at_the_next_open_and_sells_at_the_open(self) -> None:
        prices = panel({"AAA": [100, (101, 103, 100, 102), 104, (105, 106, 104, 106)]})

        result = run(prices, {0: ["+AAA 0.2"], 2: ["-AAA"]})

        [item] = result.trades
        trade = item.trade
        # 0,5% z 100 000 to 500 USD; ryzyko na akcję 102,01 - 80,80 i 0,1% opłaty w obie strony.
        # To 23 akcje, mniej niż pozwala limit 10% kapitału na spółkę (97 akcji).
        assert trade.quantity == 23
        assert (trade.entry_price, trade.exit_price) == (101, 105)
        assert trade.exit_kind == "signal"
        costs = 23 * (101 * BUY + 105 * SELL)
        assert trade.costs == costs
        assert trade.net_pnl == 23 * 4 - costs
        assert result.equity[-1].equity == CAPITAL + 23 * 4 - costs
        assert trade.opened_at == datetime(2024, 1, 2, 14, 30, tzinfo=UTC)

    def test_equity_is_marked_at_the_close(self) -> None:
        prices = panel({"AAA": [100, (101, 103, 100, 102), 104]})

        points = run(prices, {0: ["+AAA 0.2"]}).equity

        paid = 23 * 101 * BUY
        assert [p.equity - CAPITAL for p in points] == [0, 23 * 1 - paid, 23 * 3 - paid]
        assert [p.exposure for p in points] == [0, 23 * 102, 23 * 104]
        assert points[0].ts == datetime(2024, 1, 1, 21, 0, tzinfo=UTC)

    def test_company_limit_caps_the_size(self) -> None:
        # Bliski stop pozwalałby na 200+ akcji, a limit 10% kapitału na mniej niż 100.
        [trade] = run(panel({"AAA": [100, 100, 100]}), {0: ["+AAA 0.02"], 1: ["-AAA"]}).trades

        assert trade.trade.quantity == 99

    def test_never_spends_more_than_there_is(self) -> None:
        names = [f"S{i:02d}" for i in range(12)]
        prices = panel({n: [100, 100, 100] for n in names})

        result = run(prices, {0: [f"+{n} 0.01" for n in names]})

        # Dziesięć pełnych pozycji po ok. 10% i jedna przycięta do resztki gotówki.
        assert len(result.open_trades) == 11
        assert result.equity[-1].exposure < result.equity[-1].equity

    def test_no_order_in_a_session_without_trading(self) -> None:
        prices = panel({"AAA": [100, None, 100, 100], "BBB": [100, 100, None, 100]})

        result = run(prices, {0: ["+AAA 0.2", "+BBB 0.2"], 1: ["-BBB"]})

        assert result.trades == ()
        assert [t.symbol for t in result.open_trades] == ["BBB"]


class TestStop:
    def test_gap_below_the_stop_sells_at_the_open(self) -> None:
        prices = panel({"AAA": [100, 100, (80, 85, 79, 84)]})

        [item] = run(prices, {0: ["+AAA 0.1"]}).trades

        assert item.trade.exit_kind == "stop"
        assert item.trade.exit_price == 80 * Decimal("0.99")
        assert item.trade.r_multiple < Decimal("-1.5")

    def test_stop_during_the_session_sells_at_the_stop(self) -> None:
        prices = panel({"AAA": [100, 100, (95, 96, 88, 95)]})

        [item] = run(prices, {0: ["+AAA 0.1"]}).trades

        assert item.trade.exit_price == 90 * Decimal("0.99")

    def test_stop_can_go_on_the_day_of_the_purchase(self) -> None:
        prices = panel({"AAA": [100, (100, 101, 89, 100), 100]})

        [item] = run(prices, {0: ["+AAA 0.1"]}).trades

        assert item.trade.exit_kind == "stop"
        assert item.trade.opened_at.date() == item.trade.closed_at.date()  # type: ignore[union-attr]

    def test_waiting_stop_sells_in_the_next_session(self) -> None:
        waiting = RULES.model_copy(update={"stop_waits_session": True})
        prices = panel({"AAA": [100, 100, 85, None, 95, 95]})
        steps = {0: ["+AAA 0.1"]}

        [item] = run(prices, steps, rules=waiting).trades

        # Przebity przy 85, bez handlu dzień później, sprzedany przy 95, choć to już nad stopem.
        assert item.trade.exit_kind == "stop"
        assert item.trade.exit_price == 95 * Decimal("0.99")
        assert item.trade.closed_at == session_time(prices.days[4], OPEN)
        [now] = run(prices, steps).trades
        assert now.trade.exit_price == 85 * Decimal("0.99")

    def test_price_back_above_the_stop_does_not_cancel_the_sale(self) -> None:
        waiting = RULES.model_copy(update={"stop_waits_session": True})
        prices = panel({"AAA": [100, 100, 85, 120, 130]})

        result = run(prices, {0: ["+AAA 0.1"], 2: ["-AAA"]}, rules=waiting)

        # Sygnał wyjścia z tej samej sesji nie sprzedaje drugi raz.
        [item] = result.trades
        assert item.trade.exit_price == 120 * Decimal("0.99")
        assert result.open_trades == ()

    def test_strategy_hears_about_the_stop_and_the_holding_time(self) -> None:
        prices = panel({"AAA": [100, 100, (95, 96, 88, 95), 95, 95], "BBB": [50] * 5})
        script = Script(prices, {0: ["+AAA 0.1", "+BBB 0.1"]})

        simulate(prices, script)

        assert script.seen[0] == StockHoldings()
        assert script.seen[1] == StockHoldings(held={0: 1, 1: 1})
        assert script.seen[2] == StockHoldings(held={1: 2}, stopped={0: 1})
        assert script.seen[3] == StockHoldings(held={1: 3}, stopped={0: 2})


class TestCorporateActions:
    def test_split_changes_nothing_but_the_units(self) -> None:
        plain = panel({"AAA": [100, 100, 100, 110, 110]})
        split = panel({"AAA": [100, 100, 25, 27.5, 27.5]}, splits={("AAA", 2): 4})
        steps = {0: ["+AAA 0.1"], 3: ["-AAA"]}

        whole, divided = run(plain, steps), run(split, steps)

        assert [p.equity for p in divided.equity] == [p.equity for p in whole.equity]
        assert divided.trades[0].trade.net_pnl == whole.trades[0].trade.net_pnl

    def test_stop_moves_with_the_split(self) -> None:
        prices = panel({"AAA": [100, 100, 25, (24, 24, 22, 23)]}, splits={("AAA", 2): 4})

        [item] = run(prices, {0: ["+AAA 0.1"]}).trades

        # Stop 90 po podziale 4:1 to 22,50; w cenach z dnia zakupu znów 90.
        assert item.trade.exit_price == 90 * Decimal("0.99")

    def test_fraction_left_by_a_split_is_paid_out(self) -> None:
        prices = panel({"AAA": [87, 87, 58, 58]}, splits={("AAA", 2): 1.5})

        result = run(prices, {0: ["+AAA 0.2"], 2: ["-AAA"]})

        [item] = result.trades
        assert item.trade.quantity % 2 == 1  # 1,5 razy tyle to nie jest cała liczba akcji
        assert float(item.trade.exit_price) == pytest.approx(87)  # type: ignore[arg-type]
        assert float(result.equity[-1].equity - CAPITAL) == pytest.approx(float(item.trade.net_pnl))

    def test_dividend_goes_to_cash_after_tax(self) -> None:
        prices = panel({"AAA": [100, 100, 98, 98]}, dividends={("AAA", 1): 5, ("AAA", 2): 2})

        result = run(prices, {0: ["+AAA 0.2"], 2: ["-AAA"]})

        # Dywidenda z dnia zakupu się nie należy, bo akcje kupiono już bez prawa do niej.
        [item] = result.trades
        assert result.dividends == item.trade.quantity * 2 * Decimal("0.85")
        assert item.trade.funding == -result.dividends
        assert item.trade.net_pnl == -item.trade.quantity * 2 * Decimal("0.15") - item.trade.costs

    def test_acquired_company_leaves_near_the_last_price(self) -> None:
        prices = panel({"AAA": [100, 100, 120, None, None, None], "BBB": [10] * 6})

        [item] = run(prices, {0: ["+AAA 0.2"]}).trades

        assert item.trade.exit_kind == "delisted"
        assert item.trade.exit_price == 120 * Decimal("0.99")
        assert item.trade.closed_at == session_time(prices.days[4], OPEN)

    def test_collapsed_company_is_almost_worthless(self) -> None:
        prices = panel({"AAA": [100, 100, 55, None, None], "BBB": [10] * 5})

        [item] = run(prices, {0: ["+AAA 0.5"]}).trades

        assert item.trade.exit_price == 55 * Decimal("0.01")

    def test_short_halt_keeps_the_position(self) -> None:
        prices = panel({"AAA": [100, 100, None, 101, 101], "BBB": [10] * 5})

        result = run(prices, {0: ["+AAA 0.2"]})

        assert result.trades == ()
        assert result.equity[2].exposure == result.equity[1].exposure


class TestLimits:
    def test_order_rate_only_delays_the_rest(self) -> None:
        names = [f"S{i:02d}" for i in range(7)]
        prices = panel({n: [100, 100] for n in names})

        result = run(prices, {0: [f"+{n} 0.2" for n in names]}, max_orders_per_minute=3)

        assert [t.trade.opened_at.minute for t in result.open_trades] == [
            30,
            30,
            30,
            31,
            31,
            31,
            32,
        ]

    def test_account_drawdown_closes_everything_for_good(self) -> None:
        names = [f"S{i:02d}" for i in range(10)]
        crash = [100, 100, 70, 70, 70, 70]
        prices = panel(dict.fromkeys(names, crash))
        steps = {0: [f"+{n} 0.5" for n in names], 3: ["+S00 0.2"]}
        limits = {"bot_max_drawdown_pct": 1, "account_max_drawdown_pct": 1}

        result = run(prices, steps, policy=stock_policy(**limits), max_drawdown_pct=1)

        assert {t.trade.exit_kind for t in result.trades} == {"kill_switch"}
        assert len(result.trades) == 10
        assert result.open_trades == ()
        assert KillSwitchLevel.FLATTEN in {e.level for e in result.kill_switch_events}


class TestSetup:
    def test_needs_an_earlier_session_and_the_backtest_stage(self) -> None:
        prices = panel({"AAA": [100, 100]})
        with pytest.raises(ConfigurationError, match="wcześniejsza"):
            run(prices, {}, first=0)

    def test_symbol_with_a_dot(self) -> None:
        instrument = stock_instrument("BRK.B", FEE)

        assert instrument.instrument_id == "BRK/B.ALPACA"
        [item] = run(panel({"BRK.B": [400, 400, 400]}), {0: ["+BRK.B 0.1"], 1: ["-BRK.B"]}).trades
        assert item.symbol == "BRK/B"

    def test_session_hours_follow_new_york(self) -> None:
        assert session_time(date(2024, 7, 1), OPEN).hour == 13
        assert session_time(date(2024, 1, 2), OPEN).hour == 14


def test_cash_and_trades_agree_on_a_random_market() -> None:
    """Kapitał na końcu to kapitał na starcie plus wynik transakcji i pozycji otwartych."""
    random = np.random.default_rng(11)
    count, names = 300, [f"S{i}" for i in range(12)]
    closes = 50 * np.exp(np.cumsum(random.normal(0.0008, 0.02, size=(count, 12)), axis=0))
    opens = closes * np.exp(random.normal(0, 0.005, size=closes.shape))
    high = np.maximum(opens, closes) * 1.01
    low = np.minimum(opens, closes) * 0.99
    bars: dict[str, list[Any]] = {
        n: list(zip(opens[:, i], high[:, i], low[:, i], closes[:, i], strict=True))
        for i, n in enumerate(names)
    }
    bars["S3"][200:] = [None] * 100
    splits = {("S1", 120): 2.0, ("S2", 150): 1.5, ("S4", 90): 0.5}
    dividends = {(n, r): 0.3 for n in ("S5", "S6", "S1") for r in range(40, count, 60)}
    prices = panel(bars, splits=splits, dividends=dividends)
    rules = StockUniverseRules(size=8, min_price=1, turnover_days=10, min_history_days=30)
    params = BreakoutParams(
        slots=6,
        trend_days=30,
        atr_days=10,
        stop_atr=2.5,
        cooldown_days=3,
        entry_days=20,
        exit_days=10,
    )
    signals = Breakout(params).prepare(prices, liquid_universe(prices, rules))

    first = simulate(prices, signals, first=40, risk_per_trade_pct="0.5")
    second = simulate(prices, signals, first=40, risk_per_trade_pct="0.5")

    assert len(first.trades) > 30
    assert {t.trade.exit_kind for t in first.trades} >= {"stop", "signal"}
    assert first.equity == second.equity
    last = first.equity[-1]
    paid = sum((t.trade.entry_price * t.trade.quantity for t in first.open_trades), Decimal(0))
    open_costs = sum((t.trade.costs for t in first.open_trades), Decimal(0))
    closed = sum((t.trade.net_pnl for t in first.trades), Decimal(0))
    received = first.dividends + sum((t.trade.funding for t in first.trades), Decimal(0))
    expected = CAPITAL + closed + received + last.exposure - paid - open_costs
    assert float(last.equity) == pytest.approx(float(expected), abs=1e-6)
