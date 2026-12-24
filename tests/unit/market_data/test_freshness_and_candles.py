from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from aurex_bots.core import Candle, FixedClock, OrderSide, PublicTrade, Quote
from aurex_bots.market_data import (
    CandleCloser,
    FreshnessMonitor,
    Gap,
    TradeAggregator,
    align,
    find_gaps,
    resample,
)

BTC = "BTC/USD.KRAKEN"
T0 = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)


def quote(at: datetime, bid: str = "100", ask: str = "101") -> Quote:
    return Quote(
        instrument_id=BTC,
        bid=Decimal(bid),
        bid_size=Decimal(1),
        ask=Decimal(ask),
        ask_size=Decimal(1),
        received_at=at,
    )


def candle(start: datetime, *, interval: int = 60, close: str = "100", **kw: str) -> Candle:
    data = {"open": "100", "high": "105", "low": "95", "close": close, "volume": "1"} | kw
    return Candle.model_validate(
        {"instrument_id": BTC, "interval": interval, "start": start, "trades": 1} | data
    )


def trade(trade_id: int, at: datetime, price: str, qty: str = "1") -> PublicTrade:
    return PublicTrade(
        instrument_id=BTC,
        trade_id=trade_id,
        price=Decimal(price),
        quantity=Decimal(qty),
        side=OrderSide.BUY,
        ts=at,
    )


class TestFreshness:
    def test_snapshot_health(self) -> None:
        clock = FixedClock(T0)
        monitor = FreshnessMonitor(clock, max_age=timedelta(seconds=5))
        assert monitor.snapshot(BTC) is None
        assert monitor.age(BTC) is None
        monitor.on_quote(quote(T0))
        snap = monitor.snapshot(BTC)
        assert snap is not None
        assert not snap.stream_healthy  # jeszcze bez połączenia
        monitor.on_connected()
        assert monitor.connected
        assert monitor.is_fresh(BTC)
        clock.advance(timedelta(seconds=6))
        assert not monitor.is_fresh(BTC)
        assert monitor.stale_instruments() == [BTC]
        monitor.on_quote(quote(clock.now(), bid="99"))
        snap = monitor.snapshot(BTC)
        assert snap is not None
        assert snap.stream_healthy
        assert snap.bid == Decimal(99)
        monitor.on_disconnected()
        assert not monitor.is_fresh(BTC)

    def test_older_quote_does_not_replace_newer(self) -> None:
        monitor = FreshnessMonitor(FixedClock(T0))
        monitor.on_quote(quote(T0, bid="99"))
        monitor.on_quote(quote(T0 - timedelta(seconds=1), bid="98"))
        snap = monitor.snapshot(BTC)
        assert snap is not None
        assert snap.bid == Decimal(99)

    def test_rejects_non_positive_max_age(self) -> None:
        with pytest.raises(ValueError, match="max_age"):
            FreshnessMonitor(FixedClock(T0), max_age=timedelta(0))


class TestCandleCloser:
    def test_closes_on_next_interval_and_flush(self) -> None:
        closer = CandleCloser(grace=timedelta(seconds=5))
        assert closer.update(candle(T0, close="101")) == []
        assert closer.update(candle(T0, close="102")) == []
        (closed,) = closer.update(candle(T0 + timedelta(minutes=1)))
        assert closed.close == Decimal(102)
        # Spóźniona aktualizacja zamkniętej świecy jest pomijana.
        assert closer.update(candle(T0, close="103")) == []
        assert closer.late_updates == 1
        assert closer.flush_due(T0 + timedelta(minutes=2, seconds=4)) == []
        (flushed,) = closer.flush_due(T0 + timedelta(minutes=2, seconds=5))
        assert flushed.start == T0 + timedelta(minutes=1)
        assert closer.update(candle(T0 + timedelta(minutes=1))) == []
        assert closer.late_updates == 2

    def test_older_than_open_candle_is_late(self) -> None:
        closer = CandleCloser()
        closer.update(candle(T0 + timedelta(minutes=1)))
        assert closer.update(candle(T0)) == []
        assert closer.late_updates == 1


class TestTradeAggregator:
    def test_builds_candles(self) -> None:
        agg = TradeAggregator(BTC, 60)
        assert agg.add(trade(1, T0 + timedelta(seconds=1), "100", "1")) == []
        agg.add(trade(2, T0 + timedelta(seconds=30), "104", "1"))
        agg.add(trade(3, T0 + timedelta(seconds=59), "98", "2"))
        (closed,) = agg.add_many([trade(4, T0 + timedelta(minutes=2), "101")])
        assert (closed.open, closed.high, closed.low, closed.close) == (
            Decimal(100),
            Decimal(104),
            Decimal(98),
            Decimal(98),
        )
        assert closed.volume == Decimal(4)
        assert closed.vwap == Decimal(100)
        assert closed.trades == 3
        last = agg.flush()
        assert last is not None
        assert last.start == T0 + timedelta(minutes=2)
        assert agg.flush() is None

    def test_rejects_out_of_order_and_other_instrument(self) -> None:
        agg = TradeAggregator(BTC, 60)
        agg.add(trade(2, T0, "100"))
        with pytest.raises(ValueError, match="kolejnością"):
            agg.add(trade(1, T0, "100"))
        other = trade(3, T0, "100").model_copy(update={"instrument_id": "ETH/USD.KRAKEN"})
        with pytest.raises(ValueError, match="agregatorze"):
            agg.add(other)
        with pytest.raises(ValueError, match="dodatni"):
            TradeAggregator(BTC, 0)


class TestResampleAndGaps:
    def test_resample_minutes_to_hour(self) -> None:
        minutes = [
            candle(T0, open="100", high="101", low="99", close="100.5", vwap="100"),
            candle(T0 + timedelta(minutes=1), open="100.5", high="103", low="100", close="102",
                   vwap="102", volume="3"),
            candle(T0 + timedelta(hours=1), open="102", high="102", low="102", close="102"),
        ]  # fmt: skip
        hour, next_hour = resample(minutes, 3600)
        assert hour.start == T0
        assert hour.interval == 3600
        assert (hour.open, hour.high, hour.low, hour.close) == (
            Decimal(100),
            Decimal(103),
            Decimal(99),
            Decimal("102"),
        )
        assert hour.volume == Decimal(4)
        assert hour.vwap == Decimal("101.5")
        assert hour.trades == 2
        assert next_hour.vwap is None
        assert resample([], 3600) == []

    def test_resample_validation(self) -> None:
        with pytest.raises(ValueError, match="wielokrotnością"):
            resample([candle(T0)], 90)
        with pytest.raises(ValueError, match="posortowane"):
            resample([candle(T0 + timedelta(minutes=1)), candle(T0)], 3600)
        with pytest.raises(ValueError, match="jednego instrumentu"):
            resample([candle(T0), candle(T0 + timedelta(minutes=5), interval=300)], 3600)

    def test_find_gaps(self) -> None:
        hour = 3600
        starts = [T0 + timedelta(hours=h) for h in (0, 1, 4, 5)]
        gaps = find_gaps(starts, hour, start=T0, end=T0 + timedelta(hours=8))
        assert gaps == [
            Gap(T0 + timedelta(hours=2), T0 + timedelta(hours=4), 2),
            Gap(T0 + timedelta(hours=6), T0 + timedelta(hours=8), 2),
        ]
        # Start w środku interwału: liczymy od następnego pełnego.
        assert (
            find_gaps(
                starts[:2], hour, start=T0 + timedelta(minutes=30), end=T0 + timedelta(hours=2)
            )
            == []
        )
        assert find_gaps([], hour, start=T0, end=T0 + timedelta(minutes=90)) == [
            Gap(T0, T0 + timedelta(hours=2), 2)
        ]
        # Świece spoza zakresu są ignorowane.
        outside = [T0 - timedelta(hours=1), T0, T0 + timedelta(hours=3)]
        assert find_gaps(outside, hour, start=T0, end=T0 + timedelta(hours=1)) == []

    def test_align(self) -> None:
        assert align(T0 + timedelta(minutes=59, seconds=59), 3600) == T0
