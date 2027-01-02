"""Strategie na akcjach: sygnały policzone ręcznie i brak zaglądania w przyszłość."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from typing import Any, ClassVar

import numpy as np
import pytest

from aurex_bots.processing.stock_panel import BoolArray, FloatArray, StockPanel
from aurex_bots.strategies.stocks import (
    Breakout,
    BreakoutParams,
    EntryScan,
    MomentumRotation,
    MomentumRotationParams,
    Pullback,
    PullbackParams,
    StockEntry,
    StockHoldings,
    StockSignals,
    StockStrategy,
    StockUniverseRules,
    _Base,
    liquid_universe,
)
from tests.unit.stock_panels import panel

COMMON: dict[str, Any] = {
    "slots": 2,
    "trend_days": 3,
    "atr_days": 2,
    "stop_atr": 2,
    "cooldown_days": 2,
}


def momentum(**overrides: Any) -> MomentumRotation:
    data = {**COMMON, "lookback_days": 4, "skip_days": 1, "keep_multiple": 1, **overrides}
    return MomentumRotation(MomentumRotationParams.model_validate(data))


def pullback(**overrides: Any) -> Pullback:
    data = {**COMMON, "rsi_days": 2, "entry_rsi": 20, "exit_mean_days": 2, "max_holding_days": 4}
    return Pullback(PullbackParams.model_validate({**data, **overrides}))


def breakout(**overrides: Any) -> Breakout:
    data = {**COMMON, "entry_days": 3, "exit_days": 2, **overrides}
    return Breakout(BreakoutParams.model_validate(data))


def signals(strategy: StockStrategy, prices: StockPanel) -> StockSignals:
    return strategy.prepare(prices, ~np.isnan(prices.close))


def growing(rate: float, count: int = 6) -> list[float]:
    return [100 * (1 + rate) ** i for i in range(count)]


class TestUniverse:
    RULES = StockUniverseRules(size=2, min_price=5, turnover_days=2, min_history_days=3)

    def test_takes_the_most_traded_with_enough_history(self) -> None:
        prices = panel(
            {
                "BIG": [100, 100, 100, 100],
                "PENNY": [4, 4, 4, 4],
                "NEW": [None, None, 100, 100],
                "MID": [50, 50, 50, 50],
                "SMALL": [10, 10, 10, 10],
            },
            volume={"BIG": 10, "PENNY": 1e9, "NEW": 1e9, "MID": 10, "SMALL": 10},
        )

        members = liquid_universe(prices, self.RULES)

        assert members[1].tolist() == [False] * 5  # za krótka historia
        assert members[3].tolist() == [True, False, False, True, False]

    def test_turnover_from_the_future_does_not_count(self) -> None:
        prices = panel({"AAA": [10, 10, 10, 10], "BBB": [10, 10, 10, 1000]})
        early = panel({"AAA": [10, 10, 10], "BBB": [10, 10, 10]})
        rules = self.RULES.model_copy(update={"size": 1})

        assert (
            liquid_universe(prices, rules)[2].tolist() == liquid_universe(early, rules)[2].tolist()
        )

    def test_never_more_than_there_is(self) -> None:
        rules = self.RULES.model_copy(update={"size": 50})

        assert liquid_universe(panel({"AAA": [10, 10, 10]}), rules)[2].tolist() == [True]


class TestMomentum:
    # Sesja 5 to poniedziałek drugiego tygodnia.
    PRICES = panel(
        {
            "SLOW": growing(0.01),
            "FAST": growing(0.05),
            "MID": growing(0.03),
            "DOWN": growing(-0.02),
        }
    )

    def test_buys_the_strongest_first(self) -> None:
        decision = signals(momentum(), self.PRICES).decide(5, StockHoldings())

        assert [e.column for e in decision.entries] == [1, 2]
        assert decision.exits == {}

    def test_only_on_the_first_session_of_a_week(self) -> None:
        ready = signals(momentum(lookback_days=2, trend_days=2), self.PRICES)

        assert ready.decide(4, StockHoldings()).entries == ()
        assert ready.decide(5, StockHoldings()).entries != ()

    def test_sells_what_left_the_top_and_fills_the_place(self) -> None:
        decision = signals(momentum(), self.PRICES).decide(5, StockHoldings(held={0: 9, 1: 9}))

        assert list(decision.exits) == [0]
        assert [e.column for e in decision.entries] == [2]

    def test_wider_keep_zone_avoids_the_exchange(self) -> None:
        decision = signals(momentum(keep_multiple=2), self.PRICES).decide(
            5, StockHoldings(held={0: 9, 1: 9})
        )

        assert decision.exits == {}
        assert decision.entries == ()

    def test_falling_market_blocks_entries_but_not_exits(self) -> None:
        prices = panel(
            {"UP": growing(0.05), "DOWN": growing(-0.02)}, market=[100, 99, 98, 97, 96, 95]
        )
        decision = signals(momentum(), prices).decide(5, StockHoldings(held={1: 3}))

        assert list(decision.exits) == [1]
        assert decision.entries == ()

    def test_ranking_leaves_out_the_latest_sessions(self) -> None:
        # Skok z ostatniej sesji nie liczy się przy skip_days=1.
        prices = panel({"JUMP": [100, 100, 100, 100, 100.1, 200], "STEADY": growing(0.02)})
        ready = signals(momentum(slots=1), prices)

        assert [e.column for e in ready.decide(5, StockHoldings()).entries] == [1]


class TestPullback:
    # Trend w górę, potem dwa dni spadku; długa średnia wciąż poniżej ceny.
    DIP = (100.0, 110.0, 120.0, 130.0, 129.0, 128.0)

    def test_buys_a_dip_in_a_rising_trend(self) -> None:
        prices = panel({"DIP": self.DIP, "UP": growing(0.03)})
        decision = signals(pullback(trend_days=5), prices).decide(5, StockHoldings())

        assert [e.column for e in decision.entries] == [0]

    def test_ignores_a_dip_below_the_trend(self) -> None:
        prices = panel({"DIP": (100.0, 110.0, 120.0, 130.0, 100.0, 90.0)})

        assert signals(pullback(trend_days=5), prices).decide(5, StockHoldings()).entries == ()

    def test_deeper_dip_for_its_volatility_goes_first(self) -> None:
        shallow = (100.0, 110.0, 120.0, 130.0, 129.9, 129.8)
        prices = panel({"SHALLOW": shallow, "DEEP": self.DIP})
        decision = signals(pullback(trend_days=5, atr_days=4, slots=1), prices).decide(
            5, StockHoldings()
        )

        assert [e.column for e in decision.entries] == [1]

    def test_sells_the_rebound_or_after_the_deadline(self) -> None:
        prices = panel({"UP": growing(0.03), "DOWN": growing(-0.01)})
        ready = signals(pullback(), prices)

        assert list(ready.decide(5, StockHoldings(held={0: 1, 1: 3})).exits) == [0]
        assert list(ready.decide(5, StockHoldings(held={0: 1, 1: 4})).exits) == [0, 1]

    def test_does_not_sell_what_is_not_traded(self) -> None:
        prices = panel({"HALTED": [100, 100, 100, 100, 100, None]})

        assert signals(pullback(), prices).decide(5, StockHoldings(held={0: 99})).exits == {}


class TestBreakout:
    def test_buys_a_new_high_and_ranks_by_strength(self) -> None:
        prices = panel(
            {
                "WEAK": [100, 101, 100, 101, 100, 102],
                "STRONG": [100, 101, 100, 101, 100, 110],
                "FLAT": [100, 101, 100, 101, 100, 101],
            }
        )
        decision = signals(breakout(), prices).decide(5, StockHoldings())

        assert [e.column for e in decision.entries] == [1, 0]

    def test_sells_a_new_low(self) -> None:
        prices = panel({"AAA": [100, 101, 102, 103, 104, 101], "BBB": [100] * 6})
        decision = signals(breakout(), prices).decide(5, StockHoldings(held={0: 5, 1: 5}))

        assert list(decision.exits) == [0]


class TestEntries:
    PRICES = TestMomentum.PRICES

    def test_stopped_out_stock_waits(self) -> None:
        ready = signals(momentum(), self.PRICES)

        waiting = ready.decide(5, StockHoldings(stopped={1: 2}))
        back = ready.decide(5, StockHoldings(stopped={1: 3}))

        assert [e.column for e in waiting.entries] == [2, 0]
        assert [e.column for e in back.entries] == [1, 2]

    def test_outside_the_universe_is_not_bought(self) -> None:
        eligible = ~np.isnan(self.PRICES.close)
        eligible[5, 1] = False

        decision = momentum().prepare(self.PRICES, eligible).decide(5, StockHoldings())

        assert [e.column for e in decision.entries] == [2, 0]

    def test_stop_follows_volatility_within_bounds(self) -> None:
        bars = [(p, p * 1.02, p * 0.98, p) for p in growing(0.03)]
        entry = signals(momentum(), panel({"AAA": bars})).decide(5, StockHoldings()).entries[0]
        # Prawdziwy zakres to 1,02 dzisiejszej ceny minus wczorajsze zamknięcie.
        today = 1.02 - 1 / 1.03
        yesterday = (1.02 - 1 / 1.03) / 1.03

        assert entry.stop_share == pytest.approx(2 * (today + yesterday) / 2)

        calm = signals(momentum(), panel({"AAA": growing(0.0001)}))
        assert calm.decide(5, StockHoldings()).entries[0].stop_share == 0.01


@pytest.mark.parametrize(
    "strategy", [momentum(), pullback(trend_days=15, entry_rsi=45), breakout()]
)
def test_decisions_do_not_use_the_future(strategy: StockStrategy) -> None:
    """Ucięcie danych po sesji ``row`` nie zmienia decyzji z tej sesji."""
    random = np.random.default_rng(7)
    steps = random.normal(0.002, 0.03, size=(60, 8))
    closes = 100 * np.exp(np.cumsum(steps, axis=0))
    names = [f"S{i}" for i in range(8)]
    whole = panel(
        {n: closes[:, i].tolist() for i, n in enumerate(names)},
        market=(100 * np.exp(np.cumsum(random.normal(0.001, 0.01, 60)))).tolist(),
        splits={("S1", 30): 2},
        dividends={("S2", 25): 1},
    )
    rules = StockUniverseRules(size=5, min_price=1, turnover_days=5, min_history_days=10)
    ready = strategy.prepare(whole, liquid_universe(whole, rules))
    holdings = StockHoldings(held={3: 2}, stopped={4: 1})
    traded = 0
    for row in range(strategy.warmup, 59):
        early = whole.until(whole.days[row + 1])
        cut = strategy.prepare(early, liquid_universe(early, rules))
        decision = ready.decide(row, holdings)
        assert cut.decide(row, holdings) == decision
        traded += len(decision.entries)
    assert traded > 0


def _entries_without_scan(
    base: _Base,
    row: int,
    holdings: StockHoldings,
    exits: Mapping[int, str],
    *,
    candidates: BoolArray,
    score: FloatArray,
    rationale: str,
) -> tuple[StockEntry, ...]:
    """Wybór wejść z wersji sprzed ``EntryScan``, przepisany bez zmian."""
    free = base.params.slots - (len(holdings.held) - len(exits))
    if free <= 0 or not base.rising_market[row]:
        return ()
    with np.errstate(invalid="ignore"):
        allowed = candidates & base.eligible[row] & np.isfinite(score) & (base.atr[row] > 0)
    blocked = {c for c, n in holdings.stopped.items() if n <= base.params.cooldown_days}
    allowed[[*holdings.held, *blocked]] = False
    columns = np.flatnonzero(allowed)
    best = columns[np.argsort(-score[columns], kind="stable")][:free]
    return tuple(
        StockEntry(
            column=int(c),
            stop_share=float(np.clip(base.params.stop_atr * base.atr[row, c], 0.01, 0.50)),
            rationale=f"{rationale} {score[c]:.4g}",
        )
        for c in best
    )


@pytest.mark.parametrize(
    "strategy", [momentum(), pullback(trend_days=15, entry_rsi=45), breakout()]
)
def test_counting_signals_does_not_change_the_decision(
    strategy: StockStrategy, monkeypatch: pytest.MonkeyPatch
) -> None:
    checked = Counter[str]()
    decide = _Base.decision

    def both(base: _Base, row: int, holdings: StockHoldings, exits: Any, **rest: Any) -> Any:
        before = _entries_without_scan(base, row, holdings, exits, **rest)
        decision = decide(base, row, holdings, exits, **rest)
        assert (decision.exits, decision.entries) == (exits, before)
        scan = decision.scan
        assert scan is not None
        assert {e.column for e in decision.entries} <= set(scan.signals)
        full = scan.rising_market and len(before) < len(scan.signals)
        checked.update(entered=bool(before), closed=not scan.rising_market, full=full)
        return decision

    monkeypatch.setattr(_Base, "decision", both)
    random = np.random.default_rng(11)
    closes = 100 * np.exp(np.cumsum(random.normal(0.002, 0.03, size=(200, 8)), axis=0))
    prices = panel(
        {f"S{i}": closes[:, i].tolist() for i in range(8)},
        market=(100 * np.exp(np.cumsum(random.normal(0.0, 0.01, 200)))).tolist(),
    )
    rules = StockUniverseRules(size=6, min_price=1, turnover_days=5, min_history_days=10)
    ready = strategy.prepare(prices, liquid_universe(prices, rules))
    for row in range(strategy.warmup, 200):
        columns = [int(c) for c in random.permutation(8)]
        held, stopped = random.integers(0, 4), random.integers(0, 3)
        ready.decide(
            row,
            StockHoldings(
                held=dict.fromkeys(columns[:held], 2),
                stopped={c: int(random.integers(0, 5)) for c in columns[held : held + stopped]},
            ),
        )
    assert min(checked["entered"], checked["closed"], checked["full"]) > 5


class TestScan:
    # Dwa wybicia i jedna spółka bez sygnału.
    PRICES: ClassVar = {
        "WEAK": [100, 101, 100, 101, 100, 102],
        "STRONG": [100, 101, 100, 101, 100, 110],
        "FLAT": [100, 101, 100, 101, 100, 101],
    }

    def scan(self, holdings: StockHoldings, **options: Any) -> tuple[EntryScan | None, int]:
        prices = panel(self.PRICES, **options)
        decision = signals(breakout(slots=1), prices).decide(5, holdings)
        return decision.scan, len(decision.entries)

    def test_counts_signals_above_the_free_places(self) -> None:
        assert self.scan(StockHoldings()) == (EntryScan(True, 3, (0, 1)), 1)
        assert self.scan(StockHoldings(held={2: 3})) == (EntryScan(True, 3, (0, 1)), 0)

    def test_counts_signals_also_in_a_falling_market(self) -> None:
        falling = [100, 99, 98, 97, 96, 95]
        assert self.scan(StockHoldings(), market=falling) == (EntryScan(False, 3, (0, 1)), 0)

    def test_leaves_out_what_is_held_or_was_just_stopped(self) -> None:
        scan, _ = self.scan(StockHoldings(held={1: 1}, stopped={0: 1}))
        assert scan == EntryScan(True, 3, ())

    def test_no_scan_when_the_strategy_does_not_look(self) -> None:
        ready = signals(momentum(lookback_days=2, trend_days=2), TestMomentum.PRICES)
        assert ready.decide(4, StockHoldings()).scan is None


def test_warmup_covers_the_longest_window() -> None:
    assert momentum(lookback_days=250, trend_days=200).warmup == 251
    assert pullback(trend_days=200).warmup == 200
    assert breakout(entry_days=100, trend_days=50).warmup == 101
