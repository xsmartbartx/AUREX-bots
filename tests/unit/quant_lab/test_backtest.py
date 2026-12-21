"""Silnik wykonania na rynku, w którym każdą liczbę da się policzyć ręcznie."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest

from aurex_bots.core import Lifecycle, OrderSide
from aurex_bots.core.errors import ConfigurationError
from aurex_bots.quant_lab.backtest import BacktestSetup, run_backtest
from tests import factories as f
from tests.unit.quant_lab.helpers import (
    COSTS,
    HOUR,
    ScriptedStrategy,
    day,
    hourly_market,
    run,
)

LATENCY = timedelta(milliseconds=500)
#: Opłata 0,4% od ceny z poślizgiem, spread 1 bps i poślizg 4 bps.
BPS = Decimal(10_000)


def cost(side: OrderSide, quantity: Decimal, price: Decimal) -> Decimal:
    direction = 1 if side is OrderSide.BUY else -1
    fill = price * (1 + direction * Decimal(5) / BPS)
    return quantity * fill * Decimal("0.004") + quantity * price * Decimal(5) / BPS


def test_entry_and_exit_fill_at_next_day_open_after_latency() -> None:
    overrides = {
        day(6): ("1002", "1002", "1000", "1000"),
        day(9): ("1100", "1100", "1000", "1000"),
        day(9) - HOUR: ("1000", "1100", "1000", "1100"),
    }
    result, _ = run({5: "900", 8: "close"}, overrides=overrides)
    assert result.problems == ()
    (trade,) = result.trades
    # Limit wejścia to 1000 (zamknięcie doby), otwarcie 1002: zlecenie czeka i wykonuje się,
    # gdy w pierwszej godzinie cena wraca do 1000. Wyjście od razu po otwarciu 1100.
    assert trade.entry_price == Decimal(1000)
    assert day(6) < trade.opened_at <= day(6) + HOUR
    assert trade.exit_price == Decimal(1100)
    assert trade.closed_at == day(9) + LATENCY
    assert trade.exit_kind == "signal"


def test_marketable_entry_pays_open_price_and_full_costs() -> None:
    overrides = {day(6): ("999", "1000", "999", "1000")}
    result, _ = run({5: "900", 8: "close"}, overrides=overrides)
    (trade,) = result.trades
    assert trade.opened_at == day(6) + LATENCY
    assert trade.entry_price == Decimal(999)
    # Ryzyko 0,5% z 10 000 = 50 USD; strata na sztuce: 100 + opłaty od 1000 i 900.
    expected = Decimal(50) / (Decimal(100) + Decimal("0.004") * 1900)
    assert trade.quantity == f.instrument().floor_quantity(expected)
    expected_costs = cost(OrderSide.BUY, trade.quantity, Decimal(999)) + cost(
        OrderSide.SELL, trade.quantity, Decimal(1000)
    )
    assert trade.costs == pytest.approx(expected_costs, abs=Decimal("0.02"))
    assert sum(c.total for c in result.costs) == pytest.approx(expected_costs, abs=Decimal("1e-9"))
    # Kapitał na końcu = początek + wynik netto transakcji.
    # (silnik księguje w centach, więc każde wykonanie może różnić się o pół centa).
    assert result.equity[-1].equity == pytest.approx(
        Decimal(10_000) + trade.net_pnl, abs=Decimal("0.02")
    )
    assert result.equity[-1].exposure == 0


def test_stop_loss_fills_at_trigger_inside_the_hour() -> None:
    crash = day(7) + 5 * HOUR
    result, strategy = run({5: "900"}, overrides={crash: ("1000", "1000", "850", "880")})
    (trade,) = result.trades
    assert trade.exit_kind == "stop"
    assert trade.exit_price == Decimal(900)
    assert trade.closed_at == crash + HOUR
    # Planowana strata to 1 R; poślizg i spread dokładają niewiele ponad to.
    assert Decimal("-1.02") < trade.r_multiple < Decimal(-1)
    assert strategy.contexts[7].stopped_out
    assert not strategy.contexts[7].position_open
    assert not strategy.contexts[8].stopped_out


def test_gap_through_stop_fills_at_the_worse_open() -> None:
    gap = day(7) + 5 * HOUR
    after = {gap + i * HOUR: ("800", "800", "800", "800") for i in range(24 * 5)}
    result, _ = run({5: "900"}, overrides=after)
    (trade,) = result.trades
    assert trade.exit_price == Decimal(800)
    assert trade.r_multiple < Decimal("-1.8")


def test_stop_is_active_already_in_the_entry_hour() -> None:
    result, _ = run({5: "900"}, overrides={day(6): ("1000", "1000", "890", "890")})
    (trade,) = result.trades
    assert trade.exit_kind == "stop"
    assert trade.exit_price == Decimal(900)
    assert trade.closed_at == day(6) + HOUR


def test_stop_is_active_in_the_hour_after_a_delayed_entry() -> None:
    overrides = {
        day(6): ("1002", "1002", "1000", "1000"),
        day(6) + HOUR: ("1000", "1000", "890", "890"),
    }
    result, _ = run({5: "900"}, overrides=overrides)
    (trade,) = result.trades
    assert trade.opened_at == day(6) + HOUR
    assert (trade.exit_kind, trade.exit_price) == ("stop", Decimal(900))
    assert trade.closed_at == day(6) + 2 * HOUR


def test_missed_entry_is_cancelled_at_next_decision() -> None:
    higher = {day(6) + i * HOUR: ("1010", "1010", "1010", "1010") for i in range(24 * 6)}
    result, _ = run({5: "900"}, overrides=higher)
    assert result.trades == ()
    assert result.open_trade is None
    assert len(result.problems) == 1
    assert "niewykonane" in result.problems[0]


def test_nothing_is_traded_before_the_evaluation_window() -> None:
    result, _ = run({3: "900"})
    assert result.decisions == ()
    assert result.trades == ()
    assert [p.ts for p in result.equity] == [day(n) for n in range(5, 13)]


def test_open_position_is_marked_to_market_not_closed() -> None:
    last = {day(11) + i * HOUR: ("1200", "1200", "1200", "1200") for i in range(24)}
    result, _ = run({5: "900"}, overrides=last)
    assert result.trades == ()
    assert result.open_trade is not None
    trade = result.open_trade
    expected = Decimal(10_000) + trade.quantity * 200 - trade.costs
    assert result.equity[-1].equity == pytest.approx(expected, abs=Decimal("0.01"))
    assert result.equity[-1].exposure == trade.quantity * 1200


def test_account_drawdown_flattens_position_within_the_hour() -> None:
    """Zysk urósł ponad kapitał, a potem oddany: limit obsunięcia zamyka pozycję."""
    rally = {
        day(6) + i * HOUR: ("1000", "50000", "1000", "50000") if i == 1 else ("50000",) * 4
        for i in range(1, 24 * 6)
    }
    drop = day(8) + 5 * HOUR
    rally[drop] = ("50000", "50000", "30000", "30000")
    for i in range(1, 24 * 4):
        rally[drop + i * HOUR] = ("30000", "30000", "30000", "30000")
    result, _ = run({5: "900", 9: "20000"}, overrides=rally)
    (trade,) = result.trades
    assert trade.exit_kind == "kill_switch"
    assert trade.exit_price == Decimal(30_000)
    assert trade.closed_at == drop + HOUR + LATENCY
    assert {e.trigger for e in result.kill_switch_events} >= {"obsunięcie konta"}
    # Po poziomie 3 nic nie otwiera kolejnej pozycji.
    assert result.open_trade is None
    assert result.equity[-1].exposure == 0


def test_same_input_gives_identical_result() -> None:
    crash = {day(7) + 5 * HOUR: ("1000", "1000", "850", "880")}
    first, _ = run({5: "900", 8: "850"}, overrides=crash)
    second, _ = run({5: "900", 8: "850"}, overrides=crash)
    assert first.trades == second.trades
    assert first.decisions == second.decisions
    assert first.equity == second.equity


def test_data_after_the_window_never_reaches_the_strategy() -> None:
    candles = hourly_market(20)
    _, strategy = run({}, hourly=candles, days=12)
    assert max(strategy.contexts) == 11


class TestSetup:
    def setup_with(self, **overrides: object) -> BacktestSetup:
        data: dict[str, object] = {
            "bot": f.bot(instruments=["BTC/USD"], lifecycle=Lifecycle.BACKTEST),
            "instrument": f.instrument(
                instrument_id="BTC/USD.KRAKEN", symbol="BTC/USD", taker_fee_rate="0.004"
            ),
            "policy": f.policy(),
            "costs": COSTS,
            "capital": Decimal(10_000),
            "trade_from": day(5),
            "trade_until": day(12),
        }
        data.update(overrides)
        return BacktestSetup(**data)  # type: ignore[arg-type]

    @pytest.mark.parametrize(
        ("overrides", "match"),
        [
            ({"bot": f.bot(lifecycle=Lifecycle.PAPER)}, "etapie backtest"),
            ({"instrument": f.eth_instrument()}, "innego instrumentu"),
            (
                {"instrument": f.instrument(instrument_id="BTC/USD.KRAKEN", symbol="BTC/USD",
                                            taker_fee_rate="0.001")},
                "ta sama",
            ),
            ({"costs": COSTS.model_copy(update={"latency_ms": 0})}, "opóźnienia"),
            ({"trade_until": day(5)}, "przed końcem"),
        ],
    )  # fmt: skip
    def test_rejects_inconsistent_setup(self, overrides: dict[str, object], match: str) -> None:
        with pytest.raises(ConfigurationError, match=match):
            self.setup_with(**overrides)

    def test_requires_warmup_history(self) -> None:
        candles = hourly_market(12)
        with pytest.raises(ValueError, match="Za krótka historia"):
            run({}, hourly=[c for c in candles if c.start >= day(4)])

    def test_strategy_version_must_match_bot(self) -> None:
        strategy = ScriptedStrategy({})
        strategy.version = "0.2.0"
        from aurex_bots.market_data.candles import resample  # noqa: PLC0415

        candles = hourly_market(12)
        with pytest.raises(ConfigurationError, match="wymaga"):
            run_backtest(
                self.setup_with(), strategy, daily=resample(candles, 86_400), hourly=candles
            )
