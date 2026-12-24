from __future__ import annotations

from dataclasses import replace

import numpy as np
import pytest

from aurex_bots.processing.stock_panel import (
    AdjustedPrices,
    atr_share,
    column_index,
    previous_extreme,
    relative_strength,
    rolling_mean,
    shifted,
)
from tests.unit.stock_panels import FIRST, panel

NAN = float("nan")


class TestAdjusted:
    def test_split_does_not_look_like_a_crash(self) -> None:
        # 100 → podział 4:1 → 25, czyli bez zmiany, potem +10%.
        prices = panel({"AAA": [100, 25, 27.5]}, splits={("AAA", 1): 4}).adjusted()

        assert prices.close[:, 0].tolist() == pytest.approx([100, 100, 110])
        assert prices.high[:, 0].tolist() == pytest.approx([100, 100, 110])

    def test_dividend_is_reinvested_at_the_close(self) -> None:
        # Cena spada dokładnie o dywidendę, więc właściciel nic nie traci.
        close = panel({"AAA": [100, 98, 98]}, dividends={("AAA", 1): 2}).adjusted().close[:, 0]

        assert close.tolist() == pytest.approx([100, 100, 100])

    def test_gap_in_trading_keeps_the_factor(self) -> None:
        close = panel({"AAA": [100, 50, None, 55]}, splits={("AAA", 1): 2}).adjusted().close[:, 0]

        assert close.tolist() == pytest.approx([100, 100, NAN, 110], nan_ok=True)

    def test_history_does_not_change_when_the_future_does(self) -> None:
        whole = panel({"AAA": [100, 101, 51, 52]}, splits={("AAA", 2): 2})
        early = whole.until(whole.days[2])

        assert early.days == whole.days[:2]
        assert early.adjusted().close.tolist() == whole.adjusted().close[:2].tolist()


class TestValidation:
    def test_market_needs_a_price_every_session(self) -> None:
        good = panel({"AAA": [1, 1]})
        with pytest.raises(ValueError, match="Indeks rynku"):
            replace(good, market=np.array([1.0, NAN]))

    def test_shapes_must_match(self) -> None:
        with pytest.raises(ValueError, match="kształt"):
            replace(panel({"AAA": [1, 1]}), split=np.ones((1, 1)))

    def test_candle_is_complete_or_absent(self) -> None:
        good = panel({"AAA": [1, 1]})
        with pytest.raises(ValueError, match="komplet"):
            replace(good, volume=np.array([[1.0], [NAN]]))

    def test_split_without_trading_is_refused(self) -> None:
        with pytest.raises(ValueError, match="handlowano"):
            panel({"AAA": [1, None, 1]}, splits={("AAA", 1): 2})

    def test_close_above_high_is_refused(self) -> None:
        with pytest.raises(ValueError, match="Niespójne"):
            panel({"AAA": [(1, 1, 1, 2), 1]})

    def test_days_must_rise_and_symbols_be_unique(self) -> None:
        good = panel({"AAA": [1, 1], "BBB": [1, 1]})
        with pytest.raises(ValueError, match="Sesje"):
            replace(good, days=(FIRST, FIRST))
        with pytest.raises(ValueError, match="powtarzać"):
            replace(good, symbols=("AAA", "AAA"))


class TestIndicators:
    def test_rolling_mean_waits_for_a_full_window(self) -> None:
        values = np.array([[1.0], [2.0], [3.0], [NAN], [5.0], [6.0], [7.0]])

        result = rolling_mean(values, 3)[:, 0].tolist()

        assert result == pytest.approx([NAN, NAN, 2, NAN, NAN, NAN, 6], nan_ok=True)

    def test_rolling_mean_of_short_history_and_bad_window(self) -> None:
        assert np.isnan(rolling_mean(np.array([1.0]), 2)).all()
        with pytest.raises(ValueError, match="Okno"):
            rolling_mean(np.array([1.0]), 0)

    def test_previous_extreme_leaves_out_the_current_session(self) -> None:
        values = np.array([[3.0], [1.0], [2.0], [9.0]])

        highest = previous_extreme(values, 2, highest=True)[:, 0].tolist()
        lowest = previous_extreme(values, 2, highest=False)[:, 0].tolist()

        assert highest == pytest.approx([NAN, NAN, 3, 2], nan_ok=True)
        assert lowest == pytest.approx([NAN, NAN, 1, 1], nan_ok=True)

    def test_atr_counts_the_overnight_gap(self) -> None:
        # Zakres dnia to 2, ale od wczorajszego zamknięcia cena przeszła 11.
        prices = AdjustedPrices(
            high=np.array([[101.0], [111.0]]),
            low=np.array([[99.0], [109.0]]),
            close=np.array([[100.0], [110.0]]),
        )

        assert atr_share(prices, 1)[1, 0] == pytest.approx(11 / 110)

    def test_relative_strength(self) -> None:
        close = np.array([[10.0], [11.0], [10.0], [10.0], [10.0], [12.0]])

        result = relative_strength(close, 2)[:, 0].tolist()

        assert result == pytest.approx([NAN, NAN, 50, 0, 50, 100], nan_ok=True)

    def test_shifted_and_column_index(self) -> None:
        assert shifted(np.array([1.0, 2.0, 3.0]), 1)[1:].tolist() == [1, 2]
        assert column_index(["B", "A"]) == {"B": 0, "A": 1}
