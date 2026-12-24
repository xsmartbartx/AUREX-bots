from datetime import UTC, datetime
from decimal import Decimal

import pytest

from aurex_bots.core import InstrumentStatus, OrderSide
from aurex_bots.integration.kraken.errors import KrakenApiError, KrakenParseError
from aurex_bots.integration.kraken.parsers import (
    decode_json,
    epoch_to_utc,
    parse_altnames,
    parse_asset_pairs,
    parse_ohlc,
    parse_ticker,
    parse_trades,
    unwrap,
)
from aurex_bots.integration.kraken.symbols import (
    instrument_id_for,
    normalize_asset,
    ws_symbol_for,
    ws_symbol_from_wsname,
)
from tests.unit.integration.conftest import FEES, FIXTURES

BTC = "BTC/USD.KRAKEN"
T0 = datetime(2026, 12, 21, 9, 0, tzinfo=UTC)


def result(name: str) -> dict:  # type: ignore[type-arg]
    return unwrap(decode_json((FIXTURES / name).read_bytes()))  # type: ignore[no-any-return]


class TestSymbols:
    def test_aliases(self) -> None:
        assert normalize_asset("xbt") == "BTC"
        assert normalize_asset("XDG") == "DOGE"
        assert normalize_asset("ETH") == "ETH"
        assert ws_symbol_from_wsname("XBT/USD") == "BTC/USD"
        assert instrument_id_for("BTC/USD") == BTC
        assert ws_symbol_for(BTC) == "BTC/USD"

    def test_rejects_bad_input(self) -> None:
        with pytest.raises(ValueError, match="wsname"):
            ws_symbol_from_wsname("XBTUSD")
        with pytest.raises(ValueError, match="Krakena"):
            ws_symbol_for("BTCUSDT.BINANCE")


class TestEnvelope:
    def test_error_list_raises(self) -> None:
        with pytest.raises(KrakenApiError, match="Unknown asset pair") as info:
            unwrap({"error": ["EQuery:Unknown asset pair"], "result": {}})
        assert not info.value.retryable
        assert KrakenApiError(["EAPI:Rate limit exceeded"]).retryable

    @pytest.mark.parametrize("payload", [[], {"error": []}])
    def test_bad_shapes(self, payload: object) -> None:
        with pytest.raises(KrakenParseError):
            unwrap(payload)

    def test_floats_decode_as_decimal(self) -> None:
        assert decode_json('{"a": 0.1}')["a"] == Decimal("0.1")

    def test_epoch_keeps_microseconds(self) -> None:
        assert epoch_to_utc(Decimal("1797843600.1234567")) == datetime(
            2026, 12, 21, 9, 0, 0, 123456, tzinfo=UTC
        )


class TestAssetPairs:
    def test_pairs_parsed_and_dark_pool_skipped(self) -> None:
        pairs = {
            p.instrument.instrument_id: p
            for p in parse_asset_pairs(result("asset_pairs.json"), fees=FEES)
        }
        assert sorted(pairs) == ["BTC/USD.KRAKEN", "DOGE/USD.KRAKEN", "ETH/USD.KRAKEN"]
        btc = pairs[BTC]
        assert btc.altname == "XBTUSD"
        assert btc.rest_name == "XXBTZUSD"
        inst = btc.instrument
        assert inst.symbol == "BTC/USD"
        assert inst.base_currency == "BTC"
        assert inst.price_increment == Decimal("0.1")
        assert inst.size_increment == Decimal("0.00000001")
        assert inst.min_quantity == Decimal("0.00005")
        assert inst.min_notional == Decimal("0.5")
        assert inst.taker_fee_rate == Decimal("0.008")
        assert inst.status is InstrumentStatus.ACTIVE
        assert pairs["DOGE/USD.KRAKEN"].instrument.status is InstrumentStatus.HALTED

    def test_fees_come_from_the_given_schedule(self) -> None:
        # Kraken zwraca puste fees; stawka w instrumencie nie może po cichu być zerem.
        raw = result("asset_pairs.json")
        assert raw["XXBTZUSD"]["fees"] == []
        assert all(
            p.instrument.taker_fee_rate == Decimal("0.008")
            for p in parse_asset_pairs(raw, fees=FEES)
        )

    def test_altnames(self) -> None:
        assert parse_altnames(result("asset_pairs.json")) == {
            "BTC/USD.KRAKEN": "XBTUSD",
            "ETH/USD.KRAKEN": "ETHUSD",
            "DOGE/USD.KRAKEN": "XDGUSD",
        }

    def test_broken_pair_raises(self) -> None:
        data = result("asset_pairs.json")
        del data["XXBTZUSD"]["lot_decimals"]
        with pytest.raises(KrakenParseError, match="XXBTZUSD"):
            parse_asset_pairs(data, fees=FEES)


class TestOhlc:
    def test_last_row_is_partial(self) -> None:
        page = parse_ohlc(result("ohlc_60.json"), BTC, 60)
        assert len(page.candles) == 4
        first = page.candles[0]
        assert first.start == T0
        assert first.interval == 3600
        assert first.open == Decimal("100500.0")
        assert first.vwap == Decimal("100540.0")
        assert first.trades == 340
        assert page.partial is not None
        assert page.partial.vwap is None
        assert page.partial.volume == 0
        assert page.last == 1797843600 + 3 * 3600

    def test_rejects_unknown_interval(self) -> None:
        with pytest.raises(ValueError, match="interwału"):
            parse_ohlc(result("ohlc_60.json"), BTC, 2)

    def test_rejects_short_row_and_extra_series(self) -> None:
        with pytest.raises(KrakenParseError, match="8"):
            parse_ohlc({"XXBTZUSD": [[1, "1", "1", "1", "1"]], "last": 1}, BTC, 1)
        with pytest.raises(KrakenParseError, match="jednej serii"):
            parse_ohlc({"A": [], "B": [], "last": 1}, BTC, 1)


class TestTrades:
    def test_trades(self) -> None:
        page = parse_trades(result("trades.json"), BTC)
        assert [t.trade_id for t in page.trades] == [80000001, 80000002, 80000003]
        first = page.trades[0]
        assert first.side is OrderSide.BUY
        assert first.price == Decimal("100500.10000")
        assert first.ts == datetime(2026, 12, 21, 9, 0, 0, 123400, tzinfo=UTC)
        assert page.trades[1].side is OrderSide.SELL
        assert page.last == str((1797843600 + 3600) * 10**9 + 500_000_000)

    def test_old_format_without_trade_id(self) -> None:
        with pytest.raises(KrakenParseError, match="trade_id"):
            parse_trades({"X": [["1", "1", 1, "b", "m", ""]], "last": "1"}, BTC)

    def test_unknown_side(self) -> None:
        with pytest.raises(KrakenParseError, match="strona"):
            parse_trades({"X": [["1", "1", 1, "x", "m", "", 1]], "last": "1"}, BTC)


class TestTicker:
    def test_ticker(self) -> None:
        quote = parse_ticker(result("ticker.json"), BTC, received_at=T0)
        assert quote.bid == Decimal("100510.00000")
        assert quote.bid_size == Decimal("2.500")
        assert quote.ask == Decimal("100510.10000")
        assert quote.received_at == T0

    def test_incomplete(self) -> None:
        with pytest.raises(KrakenParseError):
            parse_ticker({"X": {"a": ["1"]}}, BTC, received_at=T0)
        with pytest.raises(KrakenParseError):
            parse_ticker({}, BTC, received_at=T0)
