"""Trend na branżach: linie i sygnały policzone ręcznie, linia wyjścia, brak przyszłości."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import numpy as np
import pytest

from aurex_bots.processing.stock_panel import StockPanel, exponential_mean, rolling_extreme
from aurex_bots.strategies.industry_trend import IndustryTrend, IndustryTrendParams
from aurex_bots.strategies.stocks import StockHoldings, StockSignals
from tests.unit.stock_panels import panel


def trend(**overrides: Any) -> IndustryTrend:
    data = {"slots": 2, "entry_days": 2, "exit_days": 2, "keltner_multiple": 1, **overrides}
    return IndustryTrend(IndustryTrendParams.model_validate(data))


def signals(strategy: IndustryTrend, prices: StockPanel) -> StockSignals:
    return strategy.prepare(prices, ~np.isnan(prices.close))


def bought(strategy: IndustryTrend, prices: StockPanel, row: int, **held: Any) -> list[str]:
    entries = signals(strategy, prices).decide(row, StockHoldings(**held)).entries
    return [prices.symbols[e.column] for e in entries]


def walk(seed: int, *, sessions: int = 160, count: int = 6) -> StockPanel:
    random = np.random.default_rng(seed)
    closes = 50 * np.exp(np.cumsum(random.normal(0.0005, 0.02, size=(sessions, count)), axis=0))
    return panel({f"S{i}": closes[:, i].tolist() for i in range(count)})


class TestIndicators:
    def test_exponential_mean_by_hand(self) -> None:
        # Waga przy oknie 3 to 1/2: 10, potem (10+20)/2, (15+20)/2.
        values = np.array([[10.0], [20.0], [np.nan], [20.0]])

        mean = exponential_mean(values, 3)[:, 0]

        assert mean[[0, 1, 3]].tolist() == [10, 15, 17.5]
        assert np.isnan(mean[2])

    def test_exponential_mean_starts_with_the_first_price(self) -> None:
        mean = exponential_mean(np.array([[np.nan], [8.0], [4.0]]), 3)[:, 0]

        assert np.isnan(mean[0])
        assert mean[1:].tolist() == [8, 6]

    def test_rolling_extreme_includes_the_current_session(self) -> None:
        values = np.array([[3.0], [1.0], [2.0], [5.0]])

        assert rolling_extreme(values, 2, highest=True)[1:, 0].tolist() == [3, 2, 5]
        assert rolling_extreme(values, 2, highest=False)[1:, 0].tolist() == [1, 1, 2]
        assert np.isnan(rolling_extreme(values, 2, highest=True)[0, 0])
        assert np.isnan(rolling_extreme(values, 9, highest=True)).all()


class TestEntry:
    #: Średnia wykładnicza z 2 sesji ma wagę 2/3: 100, 101.33, 100.44. Średnia zmiana 2 i 2.
    #: W sesji 2 górna linia to min(102, 102.44) = 102, a dolna max(100, 98.44) = 100.
    BASE = (100.0, 102.0, 100.0)

    @pytest.mark.parametrize(("close", "enters"), [(101.99, False), (102.0, True), (105.0, True)])
    def test_close_must_reach_the_line_from_the_day_before(
        self, close: float, *, enters: bool
    ) -> None:
        prices = panel({"AAA": [*self.BASE, close]})

        assert bought(trend(), prices, 3) == (["AAA"] if enters else [])

    def test_keltner_line_counts_when_it_is_lower(self) -> None:
        # Przy mnożniku 0,5 górna linia Keltnera to 100.44 + 0.5 · 2 = 101.44, poniżej szczytu.
        prices = panel({"AAA": [*self.BASE, 101.5]})

        assert bought(trend(keltner_multiple=0.5), prices, 3) == ["AAA"]
        assert bought(trend(keltner_multiple=1), prices, 3) == []

    def test_stop_is_the_distance_to_the_lower_line(self) -> None:
        prices = panel({"AAA": [*self.BASE, 105.0]})

        [entry] = signals(trend(), prices).decide(3, StockHoldings()).entries

        # Dolna linia z dnia sygnału: max(min(100, 105), 103.48 - 3.5) = 100.
        mean = (100 + 2 * 102) / 3
        mean = (mean + 2 * 100) / 3
        mean = (mean + 2 * 105) / 3
        assert mean - 3.5 < 100
        assert entry.stop_share == pytest.approx(1 - 100 / 105)

    @pytest.mark.parametrize(("closes", "share"), [((100, 100.1, 100, 100.2), 0.01)])
    def test_stop_is_never_closer_than_one_percent(
        self, closes: Sequence[float], share: float
    ) -> None:
        [entry] = signals(trend(), panel({"AAA": list(closes)})).decide(3, StockHoldings()).entries

        assert entry.stop_share == share

    def test_stop_is_never_further_than_half_the_price(self) -> None:
        prices = panel({"AAA": [100, 102, 100, 400]})

        [entry] = signals(trend(keltner_multiple=5), prices).decide(3, StockHoldings()).entries

        assert entry.stop_share == 0.5

    def test_no_purchase_when_the_upper_line_is_under_the_lower(self) -> None:
        # Po krachu krótka średnia leży nisko, a dolna linia z długiego okresu jeszcze wysoko.
        falling = [200.0, 200, 200, 200, 200, 120, 90, 80, 78, 190]
        prices = panel({"AAA": falling})
        strategy = trend(entry_days=2, exit_days=5, keltner_multiple=0.1)
        ready = strategy.prepare(prices, ~np.isnan(prices.close))

        assert ready.upper_before[9, 0] < ready.lower_before[9, 0]
        # Pozostałe warunki są spełnione, więc zatrzymuje ją tylko kolejność linii.
        assert falling[9] >= ready.upper_before[9, 0]
        assert falling[9] > ready.lower[9, 0]
        assert ready.decide(9, StockHoldings()).entries == ()

    def test_strongest_breakout_first_and_no_more_than_slots(self) -> None:
        prices = panel(
            {
                "MALE": [*self.BASE, 103.0],
                "DUZE": [*self.BASE, 108.0],
                "SREDNIE": [*self.BASE, 105.0],
            }
        )

        assert bought(trend(), prices, 3) == ["DUZE", "SREDNIE"]
        assert bought(trend(), prices, 3, held={1: 1}) == ["SREDNIE"]
        scan = signals(trend(), prices).decide(3, StockHoldings()).scan
        assert (scan.basket, scan.signals) == (3, (0, 1, 2))

    def test_strength_is_relative_to_volatility(self) -> None:
        # Spokojna branża wybiła się o mniej dolarów, ale o więcej swoich dziennych zmian.
        prices = panel({"DZIKA": [100, 110, 100, 115], "SPOKOJNA": [100, 101, 100, 103]})

        assert bought(trend(slots=1), prices, 3) == ["SPOKOJNA"]

    def test_only_eligible_industries(self) -> None:
        prices = panel({"AAA": [*self.BASE, 105.0]})
        nobody = np.zeros_like(prices.close, dtype=bool)

        assert trend().prepare(prices, nobody).decide(3, StockHoldings()).entries == ()


class TestExit:
    #: Dolna linia przy szerokim Keltnerze to najniższe zamknięcie z 2 sesji.
    WIDE: Mapping[str, Any] = {"keltner_multiple": 50}

    def test_sells_on_the_line_and_not_above_it(self) -> None:
        closes = [100, 102, 104, 106, 105, 104.9]
        prices = panel({"AAA": closes})
        ready = signals(trend(**self.WIDE), prices)

        # Sygnał w sesji 2, kupno w sesji 3. Najniższe z 2 sesji: 102, 104, 105, 104.9.
        assert ready.decide(3, StockHoldings(held={0: 1})).exits == {}
        # Zamknięcie 105 jest najniższe z dwóch, więc leży na linii.
        assert ready.decide(4, StockHoldings(held={0: 2})).exits == {
            0: "cena spadła do linii wyjścia"
        }

    def test_line_never_falls_while_the_position_is_held(self) -> None:
        # Najniższe zamknięcia z 3 sesji: 104, 106, 105.5, 105.5. Linia wyjścia zostaje na 106.
        closes = [100.0, 104, 106, 110, 107, 105.5, 106.5]
        prices = panel({"AAA": closes})
        strategy = trend(exit_days=3, **self.WIDE)
        ready = strategy.prepare(prices, ~np.isnan(prices.close))

        assert ready.lower[3:, 0].tolist() == [104, 106, 105.5, 105.5]
        # Kupiona dawno: linia 106 z sesji 4, więc 105.5 w sesji 5 to wyjście.
        assert ready.decide(5, StockHoldings(held={0: 3})).exits
        # Dzień później dolna linia spadła do 105.5, a linia wyjścia nadal wynosi 106.
        assert ready.decide(6, StockHoldings(held={0: 4})).exits == {}
        lower = panel({"AAA": [*closes[:-1], 105.9]})
        assert signals(strategy, lower).decide(6, StockHoldings(held={0: 4})).exits

    def test_lines_from_before_the_signal_do_not_count(self) -> None:
        # Linia 190 z poprzedniego trendu nie może zamknąć pozycji kupionej później przy 100.
        prices = panel({"AAA": [200, 190, 195, 100, 90, 101, 102, 104]})
        ready = signals(trend(**self.WIDE), prices)

        assert ready.decide(7, StockHoldings(held={0: 2})).exits == {}
        assert ready.decide(7, StockHoldings(held={0: 6})).exits

    def test_session_without_trading_waits(self) -> None:
        prices = panel({"AAA": [100, 102, 104, 106, None, 90]})
        ready = signals(trend(**self.WIDE), prices)

        assert ready.decide(4, StockHoldings(held={0: 2})).exits == {}

    def test_held_industry_is_not_bought_again(self) -> None:
        prices = panel({"AAA": [100, 102, 100, 105]})

        assert bought(trend(), prices, 3, held={0: 1}) == []


class TestNoFuture:
    @pytest.mark.parametrize("seed", [1, 2, 3])
    def test_later_prices_change_nothing(self, seed: int) -> None:
        prices = walk(seed)
        strategy = trend(slots=3, entry_days=5, exit_days=10, keltner_multiple=2)
        whole = signals(strategy, prices)
        held = StockHoldings(held={0: 4, 3: 9})

        decisions = 0
        for row in range(40, 159, 7):
            cut = signals(strategy, prices.until(prices.days[row + 1]))
            assert cut.decide(row, held) == whole.decide(row, held)
            decisions += len(whole.decide(row, held).entries)
        assert decisions > 0

    def test_split_changes_nothing(self) -> None:
        plain = walk(4, count=1)
        closes = plain.close[:, 0]
        halved = [c if i < 100 else c / 2 for i, c in enumerate(closes)]
        split = panel({"S0": halved}, splits={("S0", 100): 2})
        strategy = trend(entry_days=5, exit_days=10, keltner_multiple=2)

        for row in range(95, 130):
            ours, theirs = (
                signals(strategy, p).decide(row, StockHoldings()) for p in (split, plain)
            )
            assert ours.scan == theirs.scan
            assert [e.stop_share for e in ours.entries] == pytest.approx(
                [e.stop_share for e in theirs.entries]
            )


def test_warmup_covers_the_slowest_line() -> None:
    assert trend(entry_days=20, exit_days=80).warmup == 241
    assert trend(entry_days=40, exit_days=20).warmup == 121
