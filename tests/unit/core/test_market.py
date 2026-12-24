from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from pydantic import ValidationError

from aurex_bots.core import OrderSide
from aurex_bots.core.market import Candle, MarketSnapshot, PublicTrade, Quote

INSTRUMENT = "BTC/USD.KRAKEN"
START = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)


def candle(**overrides: object) -> Candle:
    data: dict[str, object] = {
        "instrument_id": INSTRUMENT,
        "interval": 3600,
        "start": START,
        "open": "100",
        "high": "110",
        "low": "95",
        "close": "105",
        "volume": "2.5",
    }
    data.update(overrides)
    return Candle.model_validate(data)


class TestSnapshotAndQuote:
    def test_mid(self) -> None:
        snap = MarketSnapshot(instrument_id=INSTRUMENT, bid="99", ask="101", ts=START)  # type: ignore[arg-type]
        assert snap.mid == Decimal(100)

    @pytest.mark.parametrize("model", [MarketSnapshot, Quote])
    def test_crossed_book_rejected(self, model: type[MarketSnapshot] | type[Quote]) -> None:
        data = {"instrument_id": INSTRUMENT, "bid": "101", "ask": "100", "ts": START}
        if model is Quote:
            data = {
                "instrument_id": INSTRUMENT,
                "bid": "101",
                "bid_size": "1",
                "ask": "100",
                "ask_size": "1",
                "received_at": START,
            }
        with pytest.raises(ValidationError, match="bid"):
            model.model_validate(data)

    def test_quote_half_spread(self) -> None:
        quote = Quote(
            instrument_id=INSTRUMENT,
            bid=Decimal(99),
            bid_size=Decimal(1),
            ask=Decimal(101),
            ask_size=Decimal(2),
            received_at=START,
        )
        assert quote.mid == Decimal(100)
        assert quote.half_spread_bps == Decimal(100)

    def test_quote_rejects_float(self) -> None:
        with pytest.raises(ValidationError):
            Quote.model_validate(
                {
                    "instrument_id": INSTRUMENT,
                    "bid": 99.5,
                    "bid_size": "1",
                    "ask": "100",
                    "ask_size": "1",
                    "received_at": START,
                }
            )


class TestCandle:
    def test_valid_candle_end(self) -> None:
        assert candle().end == START + timedelta(hours=1)

    @pytest.mark.parametrize(
        "overrides",
        [{"high": "104"}, {"low": "101"}, {"open": "111"}, {"close": "94"}],
    )
    def test_inconsistent_ohlc_rejected(self, overrides: dict[str, str]) -> None:
        with pytest.raises(ValidationError, match="Niespójna"):
            candle(**overrides)

    def test_misaligned_start_rejected(self) -> None:
        with pytest.raises(ValidationError, match="wyrównany"):
            candle(start=START + timedelta(minutes=1))

    def test_requires_utc(self) -> None:
        with pytest.raises(ValidationError):
            candle(start=START.replace(tzinfo=None))


def test_public_trade() -> None:
    trade = PublicTrade(
        instrument_id=INSTRUMENT,
        trade_id=1,
        price=Decimal(100),
        quantity=Decimal("0.1"),
        side=OrderSide.BUY,
        ts=START,
    )
    assert trade.side is OrderSide.BUY
    with pytest.raises(ValidationError):
        PublicTrade.model_validate({**trade.model_dump(), "quantity": "0"})
