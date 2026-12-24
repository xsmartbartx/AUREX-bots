from datetime import UTC, date, datetime
from decimal import Decimal
from itertools import pairwise
from pathlib import Path

import pytest
from pydantic import ValidationError

from aurex_bots.core import (
    ConfigurationError,
    FeeSchedule,
    FeeTier,
    InstrumentType,
    Liquidity,
    OrderSide,
    Quote,
    load_fee_schedule,
)
from aurex_bots.processing import (
    CostModel,
    SlippageModel,
    build_cost_model,
    calibrate_half_spread_bps,
    load_cost_assumptions,
)

BTC = "BTC/USD.KRAKEN"
ROOT = Path(__file__).resolve().parents[3]
CONFIG = ROOT / "config" / "costs" / "kraken-spot.example.yaml"

FEES = FeeSchedule(
    source="test",
    checked_on=date(2026, 12, 21),
    volume_currency="USD",
    tiers=(
        FeeTier(min_volume=Decimal(0), taker_rate=Decimal("0.004"), maker_rate=Decimal("0.0025")),
        FeeTier(
            min_volume=Decimal(10_000), taker_rate=Decimal("0.0035"), maker_rate=Decimal("0.002")
        ),
    ),
)


def model(**overrides: object) -> CostModel:
    data: dict[str, object] = {
        "instrument_id": BTC,
        "instrument_type": "spot",
        "fees": FEES,
        "volume_30d": "0",
        "half_spread_bps": "1",
        "slippage": {"base_bps": "2", "impact_bps": "100"},
        "latency_ms": 250,
        "funding_rate_per_8h": "0",
    }
    data.update(overrides)
    return CostModel.model_validate(data)


class TestFeeSchedule:
    def test_tier_selection(self) -> None:
        assert FEES.tier_for(Decimal(9_999)).taker_rate == Decimal("0.004")
        assert FEES.tier_for(Decimal(10_000)).taker_rate == Decimal("0.0035")
        with pytest.raises(ValueError, match="ujemny"):
            FEES.tier_for(Decimal(-1))

    @pytest.mark.parametrize(
        ("tiers", "match"),
        [
            ([("5", "0.001", "0.001")], "od wolumenu 0"),
            ([("0", "0.001", "0.001"), ("0", "0.001", "0.001")], "rosnąć"),
            ([("0", "0.4", "0.25")], "ułamek"),
        ],
    )
    def test_validation(self, tiers: list[tuple[str, str, str]], match: str) -> None:
        with pytest.raises(ValidationError, match=match):
            FeeSchedule(
                source="test",
                checked_on=date(2026, 12, 21),
                volume_currency="USD",
                tiers=tuple(
                    FeeTier(min_volume=Decimal(v), taker_rate=Decimal(t), maker_rate=Decimal(m))
                    for v, t, m in tiers
                ),
            )


class TestCostModel:
    def test_taker_buy(self) -> None:
        cost = model().estimate(
            OrderSide.BUY,
            Decimal("0.1"),
            Decimal(100_000),
            liquidity=Liquidity.TAKER,
            adv_notional=Decimal(100_000_000),
        )
        # nominał 10 000; poślizg 2 + 100 * sqrt(1e-4) = 3 bps; spread 1 bps.
        assert cost.notional == Decimal(10_000)
        assert cost.spread == Decimal(1)
        assert cost.slippage == Decimal(3)
        assert cost.fill_price == Decimal(100_040)
        assert cost.fee == Decimal("40.016")
        assert cost.funding == 0
        assert cost.total == Decimal("44.016")
        assert cost.total_bps == Decimal("44.016")

    def test_maker_sell_pays_only_fee_and_higher_tier(self) -> None:
        cost = model(volume_30d="20000").estimate(
            OrderSide.SELL,
            Decimal(1),
            Decimal(100),
            liquidity=Liquidity.MAKER,
            adv_notional=Decimal(1),
        )
        assert cost.fill_price == Decimal(100)
        assert cost.fee == Decimal("0.2")
        assert cost.spread == cost.slippage == 0

    def test_perpetual_funding_sign(self) -> None:
        perp = model(instrument_type="perpetual", funding_rate_per_8h="0.0001")
        args = (Decimal(1), Decimal(1000))
        kw = {
            "liquidity": Liquidity.MAKER,
            "adv_notional": Decimal(1),
            "holding_hours": Decimal(16),
        }
        assert perp.estimate(OrderSide.BUY, *args, **kw).funding == Decimal("0.2")  # type: ignore[arg-type]
        assert perp.estimate(OrderSide.SELL, *args, **kw).funding == Decimal("-0.2")  # type: ignore[arg-type]

    def test_round_trip(self) -> None:
        bps = model(slippage={"base_bps": "0", "impact_bps": "0"}).round_trip_bps(
            Decimal(1000), adv_notional=Decimal(1)
        )
        # 2 x (1 bps spreadu + ok. 40 bps opłaty)
        assert Decimal(81) < bps < Decimal(83)

    def test_validation(self) -> None:
        with pytest.raises(ValidationError, match="spot"):
            model(funding_rate_per_8h="0.0001")
        with pytest.raises(ValidationError, match="latency_ms"):
            CostModel.model_validate(
                {k: v for k, v in model().model_dump().items() if k != "latency_ms"}
            )
        m = model()
        with pytest.raises(ValueError, match="dodatnie"):
            m.estimate(OrderSide.BUY, Decimal(0), Decimal(1), liquidity=Liquidity.TAKER,
                       adv_notional=Decimal(1))  # fmt: skip
        with pytest.raises(ValueError, match="ujemny"):
            m.estimate(OrderSide.BUY, Decimal(1), Decimal(1), liquidity=Liquidity.TAKER,
                       adv_notional=Decimal(1), holding_hours=Decimal(-1))  # fmt: skip
        with pytest.raises(ValueError, match="obrót"):
            SlippageModel(base_bps=Decimal(0), impact_bps=Decimal(1)).bps(Decimal(1), Decimal(0))


def test_kraken_fee_file() -> None:
    fees = load_fee_schedule(ROOT / "config" / "fees" / "kraken-spot.yaml")
    assert fees.tiers[0].taker_rate == Decimal("0.008")
    assert fees.tiers[0].maker_rate == Decimal("0.004")
    assert fees.tier_for(Decimal(60_000)).taker_rate == Decimal("0.003")
    assert fees.source.startswith("https://www.kraken.com/")
    # Wyższy wolumen nigdy nie jest droższy: wychwytuje literówki w cenniku.
    for lower, higher in pairwise(fees.tiers):
        assert higher.taker_rate <= lower.taker_rate
        assert higher.maker_rate <= lower.maker_rate


def test_calibrate_half_spread() -> None:
    at = datetime(2026, 12, 21, tzinfo=UTC)
    quotes = [
        Quote(
            instrument_id=BTC,
            bid=Decimal(bid),
            bid_size=Decimal(1),
            ask=Decimal(ask),
            ask_size=Decimal(1),
            received_at=at,
        )
        for bid, ask in [("99.99", "100.01"), ("99.98", "100.02"), ("90", "110")]
    ]
    assert calibrate_half_spread_bps(quotes) == Decimal(2)
    with pytest.raises(ValueError, match="kwotowania"):
        calibrate_half_spread_bps([])


def test_example_assumptions_load(tmp_path: Path) -> None:
    (assumption,) = [a for a in load_cost_assumptions(CONFIG) if a.instrument_id == BTC]
    assert assumption.instrument_type is InstrumentType.SPOT
    cost_model = build_cost_model(assumption, FEES)
    assert cost_model.latency_ms == assumption.latency_ms
    assert isinstance(cost_model.half_spread_bps, Decimal)

    empty = tmp_path / "empty.yaml"
    empty.write_text("instruments: []\n", encoding="utf-8")
    with pytest.raises(ConfigurationError, match="instruments"):
        load_cost_assumptions(empty)
    with pytest.raises(ConfigurationError, match="założeń"):
        load_cost_assumptions(tmp_path / "missing.yaml")
