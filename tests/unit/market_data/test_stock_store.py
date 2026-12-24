"""Magazyn historii akcji: partie, wznawianie, koszyk najpłynniejszych, powtórzone historie."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

import duckdb
import numpy as np
import pytest

from aurex_bots.market_data.stock_store import LiquidityRule, StockAsset, StockStore
from aurex_bots.strategies.stocks import StockUniverseRules, liquid_universe
from tests.unit.stock_panels import panel, sessions

DAYS = sessions(60)
FIRST, LAST = DAYS[0], DAYS[-1]


@dataclass(frozen=True)
class Bar:
    symbol: str
    day: date
    close: float
    volume: float = 1_000_000.0

    @property
    def open(self) -> float:
        return self.close

    @property
    def high(self) -> float:
        return self.close + 1

    @property
    def low(self) -> float:
        return self.close - 0.5


def save(store: StockStore, bars: Sequence[Bar], symbols: Sequence[str] | None = None) -> int:
    names = symbols or sorted({b.symbol for b in bars})
    return store.save_batch(names, "raw", [bars], first=FIRST, last=LAST)


def flat(
    symbol: str, close: float = 50, volume: float = 1e6, days: Sequence[date] = DAYS
) -> list[Bar]:
    return [Bar(symbol, d, close, volume) for d in days]


class TestBatches:
    def test_study_opens_the_history_without_writing(self, tmp_path: Path) -> None:
        path = tmp_path / "history.duckdb"
        with StockStore(path) as store:
            save(store, flat("AAA"))
        before = path.read_bytes()
        with StockStore(path, read_only=True) as store:
            assert store.missing(["AAA"], "raw", first=FIRST, last=LAST) == []
            with pytest.raises(duckdb.InvalidInputException, match="read-only"):
                save(store, flat("BBB"))
        assert path.read_bytes() == before

    def test_saved_batch_is_not_fetched_again(self, tmp_path: Path) -> None:
        path = tmp_path / "sub" / "history.duckdb"
        with StockStore(path) as store:
            assert save(store, flat("AAA"), ["AAA", "EMPTY"]) == 60
        with StockStore(path) as store:
            todo = store.missing(["AAA", "BBB", "EMPTY"], "raw", first=FIRST, last=LAST)
            # Spółka bez świec w tym zakresie też jest już sprawdzona.
            assert todo == ["BBB"]
            assert store.missing(["AAA"], "split", first=FIRST, last=LAST) == ["AAA"]
            longer = LAST + timedelta(days=1)
            assert store.missing(["AAA"], "raw", first=FIRST, last=longer) == ["AAA"]

    def test_repeating_a_batch_does_not_double_it(self) -> None:
        with StockStore() as store:
            save(store, flat("AAA"))
            save(store, flat("AAA"))

            assert store.sessions("AAA") == DAYS

    def test_broken_batch_leaves_nothing(self) -> None:
        def pages() -> Iterator[list[Bar]]:
            yield flat("AAA")
            raise ConnectionError

        with StockStore() as store:
            with pytest.raises(ConnectionError):
                store.save_batch(["AAA"], "raw", pages(), first=FIRST, last=LAST)

            assert store.sessions("AAA") == ()
            assert store.missing(["AAA"], "raw", first=FIRST, last=LAST) == ["AAA"]

    @pytest.mark.parametrize(
        "bar", [Bar("AAA", LAST + timedelta(days=1), 50), Bar("ZZZ", FIRST, 50)]
    )
    def test_bar_nobody_asked_for_is_refused(self, bar: Bar) -> None:
        with StockStore() as store, pytest.raises(ValueError, match="spoza zamówionego"):
            save(store, [bar], ["AAA"])

    def test_active_company_wins_over_an_old_one_with_the_same_symbol(self) -> None:
        now = StockAsset("AAA", "Dzisiejsza", "NYSE", active=True)
        old = StockAsset("AAA", "Dawna", "NYSE", active=False)
        with StockStore() as store:
            for order in ([now, old], [old, now]):
                assert store.replace_assets(order) == 1
                assert store.assets() == (now,)


class TestLiquid:
    def test_agrees_with_the_basket_rule_of_the_study(self) -> None:
        random = np.random.default_rng(3)
        names = [f"S{i:02d}" for i in range(15)]
        closes = 20 * np.exp(np.cumsum(random.normal(0, 0.04, size=(60, 15)), axis=0))
        volumes = random.lognormal(12, 1, size=(60, 15))
        gone = random.random((60, 15)) < 0.01
        gone[40:, 3] = True
        closes[gone] = np.nan
        prices = panel(
            {n: [None if np.isnan(v) else v for v in closes[:, i]] for i, n in enumerate(names)}
        )
        prices.volume[:] = np.where(gone, np.nan, volumes)
        bars = [
            Bar(n, DAYS[r], closes[r, i], volumes[r, i])
            for i, n in enumerate(names)
            for r in range(60)
            if not gone[r, i]
        ]
        for size, min_price in ((3, 1.0), (5, 18.0)):
            rules = StockUniverseRules(
                size=size, min_price=min_price, turnover_days=5, min_history_days=12
            )
            expected = [
                n
                for n, ever in zip(names, liquid_universe(prices, rules).any(axis=0), strict=True)
                if ever
            ]
            with StockStore() as store:
                save(store, [*bars, *flat("SPY")])
                rule = LiquidityRule(size, min_price, turnover_days=5, min_history_days=12)

                assert list(store.liquid(names, rule, calendar="SPY")) == expected
            assert 0 < len(expected) < len(names)

    def test_only_listed_companies_take_part(self) -> None:
        rule = LiquidityRule(1, 1, turnover_days=5, min_history_days=5)
        with StockStore() as store:
            save(store, [*flat("SPY"), *flat("FUND", volume=9e9), *flat("AAA")])

            assert store.liquid(["AAA"], rule, calendar="SPY") == ("AAA",)


class TestRepeated:
    def test_old_symbol_repeats_the_history_of_the_new_one(self) -> None:
        meta = [Bar("META", d, 100 + i, 1e6 + i) for i, d in enumerate(DAYS)]
        old = [Bar("FB", b.day, b.close, b.volume) for b in meta[:40]]
        other = [Bar("XYZ", b.day, b.close, b.volume + 7) for b in meta]
        with StockStore() as store:
            save(store, [*meta, *old, *other])

            assert store.repeated(["FB", "META", "XYZ"]) == {"FB": "META"}

    def test_of_two_identical_histories_the_active_symbol_stays(self) -> None:
        with StockStore() as store:
            store.replace_assets(
                [
                    StockAsset("AAA", "", "NYSE", active=False),
                    StockAsset("BBB", "", "NYSE", active=True),
                ]
            )
            save(store, [*flat("AAA"), *flat("BBB")])

            assert store.repeated(["AAA", "BBB"]) == {"AAA": "BBB"}


def test_matrices_put_missing_days_as_nan() -> None:
    with StockStore() as store:
        save(store, [*flat("AAA"), *flat("BBB", 20, days=DAYS[2:])])

        found = store.matrices(["BBB", "AAA"], DAYS[:4], "raw")

    assert found["close"].shape == (4, 2)
    assert np.isnan(found["close"][:2, 0]).all()
    assert found["close"][2:, 0].tolist() == [20, 20]
    assert found["high"][:, 1].tolist() == [51] * 4
