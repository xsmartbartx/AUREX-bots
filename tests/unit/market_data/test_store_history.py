from __future__ import annotations

import json
import zipfile
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from aurex_bots.core import Candle, ConfigurationError, FixedClock, OrderSide, PublicTrade
from aurex_bots.market_data import (
    MarketStore,
    QualityThresholds,
    backfill_trades,
    build_report,
    import_ohlcvt,
    list_entries,
)
from aurex_bots.market_data.backfill import to_nanos
from aurex_bots.market_data.ohlcvt import parse_name
from aurex_bots.market_data.store import Checkpoint

BTC = "BTC/USD.KRAKEN"
T0 = datetime(2026, 12, 21, 9, 0, tzinfo=UTC)
NOW = datetime(2026, 12, 21, 12, 30, tzinfo=UTC)


def candle(start: datetime, close: str = "100", interval: int = 3600) -> Candle:
    return Candle(
        instrument_id=BTC,
        interval=interval,
        start=start,
        open=Decimal(100),
        high=max(Decimal(110), Decimal(close)),
        low=min(Decimal(90), Decimal(close)),
        close=Decimal(close),
        volume=Decimal("1.5"),
        vwap=Decimal("100.123456789"),
        trades=3,
    )


def trade(trade_id: int, at: datetime, price: str = "100", qty: str = "0.5") -> PublicTrade:
    return PublicTrade(
        instrument_id=BTC,
        trade_id=trade_id,
        price=Decimal(price),
        quantity=Decimal(qty),
        side=OrderSide.SELL if trade_id % 2 else OrderSide.BUY,
        ts=at,
    )


@pytest.fixture
def store() -> MarketStore:
    return MarketStore()


class TestCandles:
    def test_roundtrip_and_overwrite(self, store: MarketStore) -> None:
        first = [candle(T0), candle(T0 + timedelta(hours=1))]
        assert store.upsert_candles(first, source="kraken_rest") == 2
        assert store.candles(BTC, 3600) == first
        # Bez nadpisywania istniejąca świeca zostaje.
        assert (
            store.upsert_candles([candle(T0, close="105")], source="trades", overwrite=False) == 0
        )
        assert store.candles(BTC, 3600)[0].close == Decimal(100)
        store.upsert_candles([candle(T0, close="105")], source="kraken_rest")
        assert store.candles(BTC, 3600, start=T0, end=T0 + timedelta(hours=1))[0].close == 105
        assert store.candle_range(BTC, 3600) == (T0, T0 + timedelta(hours=1))
        assert store.candle_range(BTC, 60) is None
        assert store.sources(BTC, 3600) == {"kraken_rest": 2}
        assert store.upsert_candles([], source="kraken_rest") == 0

    def test_file_database_persists(self, tmp_path: Path) -> None:
        path = tmp_path / "sub" / "market.duckdb"
        with MarketStore(path) as db:
            db.upsert_candles([candle(T0)], source="kraken_rest")
        with MarketStore(path) as db:
            assert db.count_candles(BTC, 3600) == 1

    def test_lists_instruments_and_reads_price_columns(self, store: MarketStore) -> None:
        hours = [candle(T0 + timedelta(hours=n), close=f"10{n}.5") for n in range(3)]
        ether = candle(T0).model_copy(update={"instrument_id": "ETH/USD.KRAKEN"})
        store.upsert_candles([*reversed(hours), ether], source="test")
        store.upsert_candles([candle(T0, interval=60)], source="test")
        assert store.instruments(3600) == [BTC, "ETH/USD.KRAKEN"]
        assert store.instruments(60) == [BTC]
        assert store.instruments(86_400) == []
        columns = store.ohlc_columns(BTC, 3600, end=T0 + timedelta(hours=2))
        assert columns["start"].tolist() == [int(c.start.timestamp()) for c in hours[:2]]
        assert columns["close"].tolist() == [100.5, 101.5]
        assert columns["low"].tolist() == [90.0, 90.0]

    def test_export_parquet(self, store: MarketStore, tmp_path: Path) -> None:
        store.upsert_candles([candle(T0)], source="kraken_rest")
        out = tmp_path / "x" / "btc's.parquet"
        assert store.export_parquet(BTC, 3600, out) == 1
        row = store.connection.execute(
            "SELECT instrument_id, close, source FROM read_parquet($1)", [str(out)]
        ).fetchone()
        assert row == (BTC, Decimal(100), "kraken_rest")


def _csv(rows: list[str]) -> str:
    return "\n".join(rows) + "\n"


class TestOhlcvt:
    rows = (
        f"{int(T0.timestamp())},100,110,90,105,1.5,3",
        f"{int(T0.timestamp()) + 3600},105,106,104,104.5,0.5,1",
        f"{int(T0.timestamp()) + 7200},105,104,104,104.5,0.5,1",  # high < close
        f"{int(T0.timestamp()) + 7230},105,106,104,104.5,0.5,1",  # niewyrównany czas
    )

    def test_names(self) -> None:
        assert parse_name("Kraken_OHLCVT/XBTUSD_60.csv") == ("XBTUSD", 60)
        assert parse_name("xbtusd_1440.CSV") == ("XBTUSD", 1440)
        assert parse_name("README.txt") is None

    def test_import_from_zip_dir_and_file(self, store: MarketStore, tmp_path: Path) -> None:
        archive = tmp_path / "Kraken_OHLCVT_Q4.zip"
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("Kraken_OHLCVT/XBTUSD_60.csv", _csv(list(self.rows)))
            zf.writestr("Kraken_OHLCVT/XBTUSD_1.csv", _csv(list(self.rows[:1])))
            zf.writestr("Kraken_OHLCVT/ETHUSD_60.csv", _csv(list(self.rows[:1])))
            zf.writestr("Kraken_OHLCVT/notes.txt", "x")
        assert {e.pair for e in list_entries(archive)} == {"XBTUSD", "ETHUSD"}

        results = import_ohlcvt(
            store, archive, pairs={"xbtusd": BTC}, imported_at=NOW, intervals={60}
        )
        (result,) = results
        assert (result.rows_read, result.rows_written, result.rows_rejected) == (4, 2, 2)
        assert result.file == "Kraken_OHLCVT_Q4.zip:XBTUSD_60.csv"
        stored = store.candles(BTC, 3600)
        assert [c.close for c in stored] == [Decimal(105), Decimal("104.5")]
        assert stored[0].vwap is None
        assert store.rejected_rows(BTC, 3600) == 2

        folder = tmp_path / "dir"
        folder.mkdir()
        (folder / "XBTUSD_60.csv").write_text(_csv(list(self.rows[:1])), encoding="utf-8")
        assert len(import_ohlcvt(store, folder, pairs={"XBTUSD": BTC}, imported_at=NOW)) == 1
        single = folder / "XBTUSD_60.csv"
        assert (
            import_ohlcvt(store, single, pairs={"XBTUSD": BTC}, imported_at=NOW)[0].rows_read == 1
        )
        assert store.count_candles(BTC, 3600) == 2

    def test_rows_with_blank_fields_are_counted_as_rejected(
        self, store: MarketStore, tmp_path: Path
    ) -> None:
        full = [str(int(T0.timestamp())), "100", "110", "90", "105", "1.5", "3"]
        rows = [",".join(full)]
        for column in range(7):
            broken = [str(int(T0.timestamp()) + 3600 * (column + 1)), *full[1:]]
            broken[column] = ""
            rows.append(",".join(broken))
        path = tmp_path / "XBTUSD_60.csv"
        path.write_text(_csv(rows), encoding="utf-8")
        result = store.import_ohlcvt_csv(path, BTC, 3600, imported_at=NOW)
        assert (result.rows_read, result.rows_written, result.rows_rejected) == (8, 1, 7)
        assert store.count_candles(BTC, 3600) == 1

    def test_broken_file_rolls_back(self, store: MarketStore, tmp_path: Path) -> None:
        bad = tmp_path / "XBTUSD_60.csv"
        bad.write_text("not,a,number\n", encoding="utf-8")
        with pytest.raises(Exception, match=r"(?i)conversion|could not|invalid"):
            store.import_ohlcvt_csv(bad, BTC, 3600, imported_at=NOW)
        assert store.count_candles() == 0
        assert store.rejected_rows(BTC, 3600) == 0


@dataclass(frozen=True)
class Page:
    trades: tuple[PublicTrade, ...]
    last: str


class FakeSource:
    def __init__(self, pages: list[Page]) -> None:
        self.pages = pages
        self.calls: list[str | None] = []

    def trades(self, instrument_id: str, since: str | None = None, count: int = 1000) -> Page:
        self.calls.append(since)
        return self.pages[len(self.calls) - 1]


class TestBackfill:
    pages = (
        Page((trade(1, T0), trade(2, T0 + timedelta(minutes=10), "102")), "c1"),
        Page((trade(3, T0 + timedelta(minutes=50), "98", "1"),), "c2"),
        Page((trade(4, T0 + timedelta(hours=1, minutes=5), "101"),), "c3"),
        Page((), "c3"),
    )

    def test_resumes_from_checkpoint(self, store: MarketStore) -> None:
        clock = FixedClock(NOW)
        first = FakeSource(list(self.pages))
        seen: list[int] = []
        result = backfill_trades(
            first, store, BTC, since=T0, until=NOW, clock=clock, max_pages=2,
            on_page=lambda n, _: seen.append(n),
        )  # fmt: skip
        assert first.calls == [to_nanos(T0), "c1"]
        assert (result.pages, result.trades_saved, result.finished) == (2, 3, False)
        assert seen == [1, 2]
        assert store.get_checkpoint(f"trades:{BTC}") == Checkpoint("c2", covered_from=T0)

        second = FakeSource(list(self.pages[2:]))
        result = backfill_trades(second, store, BTC, since=T0, until=NOW, clock=clock)
        assert second.calls == ["c2", "c3"]
        assert result.finished
        assert result.last_trade_at == T0 + timedelta(hours=1, minutes=5)
        assert store.count_trades(BTC) == 4
        assert [t.trade_id for t in store.trades(BTC, start=T0, end=NOW)] == [1, 2, 3, 4]

        store.clear_checkpoint(f"trades:{BTC}")
        assert store.get_checkpoint(f"trades:{BTC}") is None

    def test_stops_at_until_and_builds_candles(self, store: MarketStore) -> None:
        source = FakeSource(list(self.pages))
        result = backfill_trades(
            source, store, BTC, since=T0, until=T0 + timedelta(minutes=30), clock=FixedClock(NOW)
        )
        assert result.pages == 2  # druga strona przekracza until
        assert result.finished
        backfill_trades(FakeSource(list(self.pages[2:])), store, BTC, since=T0, until=NOW,
                        clock=FixedClock(NOW))  # fmt: skip
        store.upsert_candles([candle(T0 + timedelta(hours=1), close="77")], source="kraken_ohlcvt")
        built = store.build_candles_from_trades(BTC, 3600, start=T0, end=NOW)
        assert built == 1  # świeca z 10:00 już była z pliku i zostaje
        first, second = store.candles(BTC, 3600)
        assert (first.open, first.high, first.low, first.close) == (
            Decimal(100), Decimal(102), Decimal(98), Decimal(98),
        )  # fmt: skip
        assert first.volume == Decimal(2)
        assert first.vwap == Decimal("99.5")
        assert first.trades == 3
        assert second.close == Decimal(77)
        assert store.sources(BTC, 3600) == {"kraken_ohlcvt": 1, "trades": 1}

    def test_interrupted_backfill_never_leaves_cut_candles(self, store: MarketStore) -> None:
        clock = FixedClock(NOW)
        part = backfill_trades(
            FakeSource(list(self.pages)), store, BTC, since=T0, until=NOW, clock=clock, max_pages=1
        )
        assert part.complete_until == T0 + timedelta(minutes=10)
        # Godzina 9:00 jest pobrana tylko do 9:10, więc świeca nie powstaje.
        assert store.build_candles_from_trades(BTC, 3600, start=T0, end=part.complete_until) == 0
        rest = backfill_trades(
            FakeSource(list(self.pages[1:])), store, BTC, since=T0, until=NOW, clock=clock
        )
        assert rest.finished
        assert rest.complete_until == NOW
        store.build_candles_from_trades(BTC, 3600, start=T0, end=rest.complete_until)
        assert store.candles(BTC, 3600)[0].trades == 3
        # Początek w środku godziny też nie daje niepełnej świecy.
        fresh = MarketStore()
        late = trade(1, T0 + timedelta(minutes=40))
        fresh.save_trades_page([late], job="j", cursor="c", at=NOW, covered_from=T0)
        assert (
            fresh.build_candles_from_trades(BTC, 3600, start=T0 + timedelta(minutes=30), end=NOW)
            == 0
        )

    def test_resume_needs_the_requested_start_to_be_covered(self, store: MarketStore) -> None:
        clock = FixedClock(NOW)
        later = T0 + timedelta(minutes=30)
        backfill_trades(
            FakeSource([self.pages[1], self.pages[3]]),
            store,
            BTC,
            since=later,
            until=NOW,
            clock=clock,
        )
        # Wcześniejszy początek: dalsze pobieranie pominęłoby 9:00-9:30 i ucięło świecę 9:00.
        with pytest.raises(ConfigurationError, match="--restart"):
            backfill_trades(FakeSource([]), store, BTC, since=T0, until=NOW, clock=clock)
        # Późniejszy początek mieści się w tym, co już mamy.
        again = FakeSource([self.pages[3]])
        backfill_trades(again, store, BTC, since=NOW, until=NOW, clock=clock)
        assert again.calls == ["c3"]
        assert store.get_checkpoint(f"trades:{BTC}") == Checkpoint("c3", covered_from=later)
        # Baza sprzed zapisywania początku zakresu: nie zgadujemy.
        store.connection.execute("UPDATE checkpoints SET covered_from = NULL")
        with pytest.raises(ConfigurationError, match="nieznanej chwili"):
            backfill_trades(FakeSource([]), store, BTC, since=later, until=NOW, clock=clock)

    def test_future_until_is_complete_only_up_to_the_request(self, store: MarketStore) -> None:
        asked = T0 + timedelta(hours=1, minutes=30)
        result = backfill_trades(
            FakeSource(list(self.pages)), store, BTC,
            since=T0, until=NOW + timedelta(days=1), clock=FixedClock(asked),
        )  # fmt: skip
        assert not result.finished
        assert result.complete_until == asked
        # Świeca z 10:00 trwa do 11:00, więc o 10:30 nie wolno jej zapisać jako zamkniętej.
        assert store.build_candles_from_trades(BTC, 3600, start=T0, end=result.complete_until) == 1

    def test_candles_from_trades_are_rebuilt_when_more_trades_arrive(
        self, store: MarketStore
    ) -> None:
        end = T0 + timedelta(hours=1)
        page = {"job": "j", "at": NOW, "covered_from": T0}
        store.save_trades_page([trade(1, T0)], cursor="a", **page)
        store.build_candles_from_trades(BTC, 3600, start=T0, end=end)
        store.save_trades_page([trade(2, T0 + timedelta(minutes=1), "105")], cursor="b", **page)
        store.build_candles_from_trades(BTC, 3600, start=T0, end=end)
        (rebuilt,) = store.candles(BTC, 3600)
        assert rebuilt.close == Decimal(105)
        assert rebuilt.trades == 2


class TestQuality:
    def test_report_flags_gaps_history_and_outliers(self, store: MarketStore) -> None:
        start = datetime(2026, 12, 1, tzinfo=UTC)
        closes = ["100"] * 200
        closes[150] = "300"  # skok do sprawdzenia
        candles = [
            candle(start + timedelta(hours=h), close=c)
            for h, c in enumerate(closes)
            if h not in {20, 21, 22}
        ]
        for i, c in enumerate(candles):
            if i % 2 and c.close == 100:
                candles[i] = c.model_copy(update={"close": Decimal("100.5")})
        store.upsert_candles(candles, source="kraken_ohlcvt")
        now = start + timedelta(hours=200, minutes=10)
        thresholds = QualityThresholds(min_days=8, outlier_mad_k=8, max_listed=5)
        report = build_report(store, BTC, 3600, now=now, thresholds=thresholds)
        assert report.window_end == start + timedelta(hours=200)
        assert report.expected == 8 * 24
        assert report.gap_count == 1
        assert report.missing_total == 3
        assert report.largest_gaps[0].start == start + timedelta(hours=20)
        assert report.history_days == 8
        assert report.coverage_pct == Decimal("98.43")
        assert not report.passed
        assert any("Pokrycie" in f for f in report.failures)
        assert report.outliers
        assert report.outliers[0].start in {start + timedelta(hours=h) for h in (150, 151)}
        assert report.sources == {"kraken_ohlcvt": 197}

        md = report.to_markdown()
        assert "NIEZALICZONY" in md
        assert "Największe luki" in md
        data = json.loads(report.to_json())
        assert data["coverage_pct"] == "98.43"
        assert data["passed"] is False

    def test_empty_store_and_passing_report(self, store: MarketStore) -> None:
        now = T0
        empty = build_report(store, BTC, 3600, now=now, thresholds=QualityThresholds(min_days=1))
        assert empty.present == 0
        assert empty.history_days == 0
        assert len(empty.failures) == 2
        assert "Brak najnowszych" in empty.to_markdown()

        start = now - timedelta(days=2)
        store.upsert_candles(
            [candle(start + timedelta(hours=h)) for h in range(48)], source="kraken_rest"
        )
        report = build_report(store, BTC, 3600, now=now, thresholds=QualityThresholds(min_days=2))
        assert report.passed
        assert report.coverage_pct == Decimal("100.00")
        assert "ZALICZONY" in report.to_markdown()
        assert report.outliers == ()

    def test_coverage_threshold_is_not_rounded_up(self, store: MarketStore) -> None:
        start = T0 - timedelta(days=730)
        needed = 17_345  # 99% z 17 520 godzin to 17 344,8
        hours = [candle(start + timedelta(hours=h)) for h in range(needed)]
        store.upsert_candles(hours[:-1], source="kraken_ohlcvt")
        report = build_report(store, BTC, 3600, now=T0)
        assert report.coverage_pct == Decimal("98.99")
        assert any("Pokrycie" in f for f in report.failures)
        store.upsert_candles(hours[-1:], source="kraken_ohlcvt")
        report = build_report(store, BTC, 3600, now=T0)
        assert report.coverage_pct == Decimal("99.00")
        assert not any("Pokrycie" in f for f in report.failures)

    def test_single_jump_on_a_flat_market_is_an_outlier(self, store: MarketStore) -> None:
        start = T0 - timedelta(days=10)
        closes = ["100"] * 240
        closes[100:] = ["130"] * 140  # MAD zwrotów wynosi zero
        store.upsert_candles(
            [candle(start + timedelta(hours=h), close=c) for h, c in enumerate(closes)],
            source="kraken_ohlcvt",
        )
        report = build_report(store, BTC, 3600, now=T0, thresholds=QualityThresholds(min_days=10))
        assert [o.start for o in report.outliers] == [start + timedelta(hours=100)]
