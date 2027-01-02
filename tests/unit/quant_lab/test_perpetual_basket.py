"""Symulator koszyka na perpetualach: pozycje krótkie i finansowanie policzone ręcznie."""

from __future__ import annotations

import csv
import io
import random
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from aurex_bots.core import Candle, ConfigurationError, Direction, FundingRate, InstrumentType
from aurex_bots.quant_lab.basket import (
    BasketMarket,
    BasketResult,
    HourlyBars,
    HourlyFunding,
)
from aurex_bots.quant_lab.basket_report import render_basket_report, write_trades
from aurex_bots.quant_lab.basket_study import conclude, fingerprint, refuse_frozen, run_variant
from tests import factories as f
from tests.unit.quant_lab.helpers import FEE, HOUR, START, day, hourly_market
from tests.unit.quant_lab.test_basket import Ohlc, basket_market, cost, flat, simulate
from tests.unit.quant_lab.test_basket_study import DAYS, NOW, config, wave

BTC = "BTC/USD-PERP.KRAKEN"
ETH = "ETH/USD-PERP.KRAKEN"
CAPITAL = Decimal(10_000)


def rates(
    instrument_id: str, days: int, rate: str = "0", changed: Mapping[datetime, str] | None = None
) -> list[FundingRate]:
    return [
        FundingRate(
            instrument_id=instrument_id,
            start=start,
            rate=Decimal((changed or {}).get(start, rate)),
            relative_rate=Decimal(0),
        )
        for start in (START + n * HOUR for n in range(days * 24))
    ]


def perpetual_market(
    hourly: Mapping[str, Sequence[Candle]], funding: Mapping[str, Sequence[FundingRate]]
) -> BasketMarket:
    spot = basket_market(hourly)
    kind = {"type": InstrumentType.PERPETUAL}
    return replace(
        spot,
        instruments={i: x.model_copy(update=kind) for i, x in spot.instruments.items()},
        costs={
            i: c.model_copy(update={"instrument_type": InstrumentType.PERPETUAL})
            for i, c in spot.costs.items()
        },
        funding={i: HourlyFunding.from_rates(r) for i, r in funding.items()},
    )


def play(
    script: Mapping[int, str],
    overrides: Mapping[datetime, Ohlc] | None = None,
    *,
    rate: str = "0",
    changed: Mapping[datetime, str] | None = None,
    skip: frozenset[datetime] = frozenset(),
    days: int = 12,
) -> BasketResult:
    hourly = [c for c in hourly_market(days, overrides) if c.start not in skip]
    market = perpetual_market({BTC: hourly}, {BTC: rates(BTC, days, rate, changed)})
    return simulate({BTC: script}, market=market, days=days)


def test_short_earns_on_a_fall_and_receives_funding() -> None:
    fallen = {day(8) + 23 * HOUR: ("1000", "1000", "900", "900"), day(9): flat("890")}
    # Stawka 0,01 USD na sztukę co godzinę, a w jednej godzinie ujemna: wtedy krótka płaci.
    result = play({5: "short 1100", 8: "close"}, fallen, rate="0.01", changed={day(7): "-0.05"})
    (item,) = result.trades
    trade = item.trade
    assert trade.direction is Direction.SHORT
    assert (trade.opened_at, trade.closed_at) == (day(6), day(9))
    assert (trade.entry_price, trade.exit_price, trade.exit_kind) == (1000, 890, "signal")
    # Ryzyko od ceny granicznej 995 do stop-lossa 1100, z opłatą od obu cen.
    loss = Decimal(105) + FEE * 2095
    assert trade.quantity == f.instrument().floor_quantity(Decimal(50) / loss)
    assert trade.planned_risk == trade.quantity * loss
    # 72 godziny: 71 po 0,01 dla krótkiej i jedna, w której płaci 0,05.
    assert trade.funding == -trade.quantity * (71 * Decimal("0.01") - Decimal("0.05"))
    assert result.funding == trade.funding
    assert result.funding_gaps == 0
    paid = cost(trade.quantity, Decimal(1000), buy=False) + cost(
        trade.quantity, Decimal(890), buy=True
    )
    assert trade.costs == paid
    assert trade.net_pnl == trade.quantity * 110 - paid - trade.funding
    assert result.equity[-1].equity == CAPITAL + trade.net_pnl
    # W dniu decyzji pozycji jeszcze nie ma, potem ekspozycja jest dodatnia.
    assert [p.exposure > 0 for p in result.equity[:3]] == [False, False, True]


def test_long_pays_funding_also_in_hours_without_trades() -> None:
    quiet = frozenset({day(6) + 5 * HOUR, day(6) + 6 * HOUR})
    result = play({5: "900", 8: "close"}, rate="0.01", skip=quiet)
    (item,) = result.trades
    assert item.trade.direction is Direction.LONG
    assert item.trade.funding == item.trade.quantity * 72 * Decimal("0.01")
    assert result.equity[-1].equity == CAPITAL + item.trade.net_pnl


def test_missing_rate_counts_as_zero_and_is_reported() -> None:
    market = perpetual_market(
        {BTC: hourly_market(12)},
        {BTC: [r for r in rates(BTC, 12, "0.01") if r.start != day(7)]},
    )
    result = simulate({BTC: {5: "short 1100", 8: "close"}}, market=market)
    (item,) = result.trades
    assert result.funding_gaps == 1
    assert item.trade.funding == -item.trade.quantity * 71 * Decimal("0.01")


def test_funding_of_an_open_position_is_in_equity() -> None:
    result = play({5: "short 1100"}, rate="0.02")
    (item,) = result.open_trades
    entry = cost(item.trade.quantity, Decimal(1000), buy=False)
    assert result.funding == -item.trade.quantity * 6 * 24 * Decimal("0.02")
    assert result.equity[-1].equity == CAPITAL - entry - result.funding


@pytest.mark.parametrize(
    ("spike", "expected"),
    [
        (("1000", "1150", "1000", "1120"), Decimal(1100)),
        (("1200", "1210", "1180", "1190"), Decimal(1200)),
        (("1000", "1100", "1000", "1010"), Decimal(1100)),
    ],
)
def test_short_stop_fills_at_trigger_or_worse_open(spike: Ohlc, expected: Decimal) -> None:
    result = play({5: "short 1100"}, {day(7) + 5 * HOUR: spike})
    (item,) = result.trades
    assert item.trade.exit_kind == "stop"
    assert item.trade.exit_price == expected * Decimal("1.005")
    assert item.trade.closed_at == day(7) + 5 * HOUR
    assert item.trade.net_pnl < 0


def test_short_entry_waits_for_the_price_to_come_back_to_the_limit() -> None:
    lower = {
        day(6): ("990", "994", "990", "992"),
        day(6) + HOUR: ("992", "995", "992", "994"),  # sam dotyk limitu to za mało
        day(6) + 2 * HOUR: ("994", "999", "994", "998"),
    }
    (item,) = play({5: "short 1100", 8: "close"}, lower).trades
    assert item.trade.opened_at == day(6) + 2 * HOUR
    assert item.trade.entry_price == Decimal(995)


def test_withdrawn_contract_is_bought_back_above_the_last_price() -> None:
    last = day(8)
    hourly = {
        BTC: [c for c in hourly_market(12, {day(7): flat("950")}) if c.start < last],
        ETH: hourly_market(12),
    }
    market = perpetual_market(hourly, {i: rates(i, 12) for i in hourly})
    result = simulate({BTC: {5: "short 1100"}, ETH: {}}, market=market)
    (item,) = result.trades
    assert (item.trade.exit_kind, item.trade.exit_price) == ("delisted", 1100)
    assert item.trade.closed_at == last + timedelta(days=3)


def test_exposure_adds_up_and_a_jump_through_the_stop_costs_the_whole_gap() -> None:
    hourly = {
        BTC: hourly_market(12, {day(7) + n * HOUR: flat("1090") for n in range(24 * 5)}),
        ETH: hourly_market(12),
    }
    market = perpetual_market(hourly, {i: rates(i, 12) for i in hourly})
    scripts = {BTC: {5: "short 1100"}, ETH: {5: "990"}}
    result = simulate(scripts, market=market)
    short, long = (t.trade.direction for t in result.open_trades)
    assert (short, long) == (Direction.SHORT, Direction.LONG)
    point = result.equity[-1]
    sizes = {t.instrument_id: t.trade.quantity for t in result.open_trades}
    assert point.exposure == sizes[BTC] * 1090 + sizes[ETH] * 1000

    crash = {day(7) + n * HOUR: flat("3000") for n in range(24 * 5)}
    market = perpetual_market(
        {BTC: hourly_market(12, crash), ETH: hourly_market(12)}, {i: rates(i, 12) for i in hourly}
    )
    result = simulate(scripts, market=market)
    first = result.trades[0]
    assert (first.instrument_id, first.trade.exit_kind) == (BTC, "stop")
    assert first.trade.exit_price == 3000 * Decimal("1.005")


def test_funding_must_match_the_market() -> None:
    market = perpetual_market({BTC: hourly_market(12)}, {BTC: rates(BTC, 12)})
    with pytest.raises(ConfigurationError, match="każdy perpetual"):
        replace(market, funding={})
    spot = basket_market({BTC: hourly_market(12)})
    with pytest.raises(ConfigurationError, match="każdy perpetual"):
        replace(spot, funding=market.funding)
    with pytest.raises(ValueError, match="Brak stawek"):
        HourlyFunding.from_rates([])


def test_bars_from_candles_skip_hours_without_turnover() -> None:
    candles = hourly_market(1)
    candles[3] = candles[3].model_copy(update={"volume": Decimal(0)})
    hours = HourlyBars.from_candles(candles)
    assert hours.at(START + 3 * HOUR) is None
    assert hours.at(START + 4 * HOUR) == (1000.0, 1000.0, 1000.0, 1000.0)


# --- badanie --------------------------------------------------------------------------------


def study_config(**overrides: Any) -> Any:
    base = config().model_dump(mode="json")
    trend, reversion = base["strategies"]
    base["strategies"] = [
        trend | {"name": "donchian_long_short"},
        reversion | {"name": "reversion_long_short"},
    ]
    return config(**(base | {"market": "perpetual"} | overrides))


def noisy_rates(instrument_id: str, seed: int) -> list[FundingRate]:
    generator = random.Random(seed)  # noqa: S311 - powtarzalne dane testowe
    changed = {START + n * HOUR: f"{generator.gauss(0.02, 0.05):.6f}" for n in range(DAYS * 24)}
    return rates(instrument_id, DAYS, changed=changed)


def test_study_reconciles_and_reports_both_directions() -> None:
    settings = study_config()
    market = perpetual_market(
        {BTC: wave(0.0), ETH: wave(0.3)}, {BTC: noisy_rates(BTC, 1), ETH: noisy_rates(ETH, 2)}
    )
    refuse_frozen(settings, market)
    results = {
        plan.name: [run_variant(settings, market, f.policy(), plan, p) for p in plan.variants()]
        for plan in settings.strategies
    }
    for variants in results.values():
        for variant in variants:
            result = variant.result
            assert {t.trade.direction for t in result.trades} == {Direction.LONG, Direction.SHORT}
            # Kapitał = start + zamknięte transakcje + wycena i koszty otwartych.
            expected = CAPITAL + sum(t.trade.net_pnl for t in result.trades)
            expected -= result.funding - sum(t.trade.funding for t in result.trades)
            if result.trims:
                continue
            for item in result.open_trades:
                t = item.trade
                close = market.daily[item.instrument_id][-1].close
                sign = 1 if t.direction is Direction.LONG else -1
                expected += sign * (close - t.entry_price) * t.quantity - t.costs
            assert result.equity[-1].equity == expected

    study = conclude(settings, market, results)
    text = render_basket_report(study, market, f.policy(), generated_at=NOW)
    assert "strategii na koszyku kontraktów perpetual" in text
    assert "## Pozycje długie i krótkie" in text
    assert "`donchian_long_short`, krótkie" in text
    assert "Zapłacone finansowanie" in text
    assert "Trzymanie BTC (bez finansowania)" in text
    out = io.StringIO()
    write_trades(study, out)
    rows = list(csv.DictReader(io.StringIO(out.getvalue())))
    assert {r["kierunek"] for r in rows} == {"długa", "krótka"}
    base = study.strategies[0].base.result
    exported = sum(
        float(r["finansowanie_usd"]) for r in rows if r["strategia"] == "donchian_long_short"
    )
    assert exported == pytest.approx(
        float(sum(t.trade.funding for t in base.trades)), abs=0.01 * len(rows)
    )


def test_funding_counts_as_data_of_the_study() -> None:
    hourly = {BTC: hourly_market(DAYS)}
    market = perpetual_market(hourly, {BTC: rates(BTC, DAYS)})
    other = perpetual_market(hourly, {BTC: rates(BTC, DAYS, "0.01")})
    assert fingerprint(market) != fingerprint(other)
    longer = perpetual_market(hourly, {BTC: rates(BTC, DAYS + 1)})
    with pytest.raises(ConfigurationError, match="nietykalny"):
        refuse_frozen(study_config(), longer)
