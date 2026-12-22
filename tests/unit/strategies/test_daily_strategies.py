"""Reguły z trzech kart strategii na koszyku, sprawdzane na krótkich oknach."""

from __future__ import annotations

import random
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from pydantic import ValidationError

from aurex_bots.core import Candle, Direction, IntentAction
from aurex_bots.strategies import (
    DonchianLongShort,
    DonchianParams,
    DonchianTrend,
    Proposal,
    RangeReversion,
    ReversionLongShort,
    ReversionParams,
    SqueezeBreakout,
    SqueezeParams,
    Strategy,
    StrategyContext,
)

FLAT = StrategyContext()
HOLDING = StrategyContext(position_open=True)
STOPPED = StrategyContext(stopped_out=True)


def candle(day: int, close: str | int, spread: str | int = 1, *, interval: int = 86_400) -> Candle:
    price, half = Decimal(close), Decimal(spread)
    return Candle(
        instrument_id="BTC/USD.KRAKEN",
        interval=interval,
        start=datetime(2024, 1, 1, tzinfo=UTC) + timedelta(days=day),
        open=price,
        high=price + half,
        low=price - half,
        close=price,
        volume=Decimal(1),
    )


def feed(
    strategy: Strategy, closes: Sequence[str | int], context: StrategyContext = FLAT
) -> Proposal | None:
    """Podaje rozbieg bez pozycji, a ``context`` dopiero przy ostatniej świecy."""
    for day, close in enumerate(closes[:-1]):
        strategy.on_candle(candle(day, close), FLAT)
    return strategy.on_candle(candle(len(closes) - 1, closes[-1]), context)


def test_base_variants_match_strategy_cards() -> None:
    trend = DonchianTrend()
    assert (trend.params.entry_days, trend.params.exit_days) == (50, 25)
    assert (trend.params.atr_days, trend.params.stop_atr) == (20, Decimal(3))
    assert trend.warmup == 51
    squeeze = SqueezeBreakout()
    assert (squeeze.params.range_days, squeeze.params.squeeze_window) == (20, 180)
    assert (squeeze.params.squeeze_quantile, squeeze.params.exit_days) == (Decimal("0.25"), 10)
    assert squeeze.params.stop_atr == Decimal(2)
    assert squeeze.warmup == 200
    reversion = RangeReversion()
    assert (reversion.params.mean_days, reversion.params.regime_days) == (20, 60)
    assert (reversion.params.max_efficiency, reversion.params.entry_sigma) == (Decimal("0.10"), 2)
    assert (reversion.params.max_holding_days, reversion.params.stop_atr) == (10, 3)
    assert reversion.warmup == 61


@pytest.mark.parametrize("strategy", [DonchianTrend(), SqueezeBreakout(), RangeReversion()])
def test_rejects_wrong_interval_and_order(strategy: Strategy) -> None:
    with pytest.raises(ValueError, match="86400 s"):
        strategy.on_candle(candle(0, 100, interval=3_600), FLAT)
    strategy.on_candle(candle(1, 100), FLAT)
    with pytest.raises(ValueError, match="po kolei"):
        strategy.on_candle(candle(1, 100), FLAT)


# --- donchian_trend -------------------------------------------------------------------------


def donchian() -> DonchianTrend:
    return DonchianTrend(DonchianParams(entry_days=4, atr_days=1, stop_atr=Decimal(2)))


def test_donchian_enters_on_highest_close_of_the_channel() -> None:
    proposal = feed(donchian(), [100, 104, 101, 102, 105])
    assert proposal is not None
    assert proposal.action is IntentAction.OPEN
    # Zakres dnia: od 104 do 106, a od poprzedniego zamknięcia (102) do 106, czyli 4.
    assert proposal.stop_loss == Decimal(105 - 2 * 4)
    # Równe maksimum to jeszcze nie wybicie; maksimum sprzed kanału się nie liczy.
    assert feed(donchian(), [100, 105, 101, 102, 105]) is None
    assert feed(donchian(), [110, 100, 104, 101, 102, 105]) is not None


def test_donchian_needs_full_channel_before_today() -> None:
    assert feed(donchian(), [100, 101, 102, 103]) is None


def test_donchian_exits_below_half_channel() -> None:
    proposal = feed(donchian(), [90, 104, 103, 102, 101], HOLDING)
    assert proposal is not None
    assert proposal.action is IntentAction.CLOSE
    assert feed(donchian(), [90, 104, 103, 102, 102], HOLDING) is None
    # Nowy szczyt przy otwartej pozycji niczego nie dokłada.
    assert feed(donchian(), [90, 104, 103, 102, 110], HOLDING) is None


def test_donchian_channel_must_be_even() -> None:
    with pytest.raises(ValidationError, match="parzyste"):
        DonchianParams(entry_days=5)


# --- squeeze_breakout -----------------------------------------------------------------------


def squeeze(quantile: str = "0.4") -> SqueezeBreakout:
    return SqueezeBreakout(
        SqueezeParams(
            range_days=2,
            squeeze_quantile=Decimal(quantile),
            squeeze_window=3,
            exit_days=2,
            atr_days=1,
            stop_atr=Decimal(1),
        )
    )


def run_squeeze(
    strategy: SqueezeBreakout,
    days: Sequence[tuple[int, int]],
    context: StrategyContext = FLAT,
) -> Proposal | None:
    """``days`` to zamknięcie i połowa rozpiętości dnia."""
    result = None
    for number, (close, half) in enumerate(days):
        last = number == len(days) - 1
        result = strategy.on_candle(candle(number, close, half), context if last else FLAT)
    return result


def test_squeeze_enters_on_breakout_from_the_narrowest_range() -> None:
    # Szerokości zakresu dwóch dni: 20, 20, potem 4 z dni o rozpiętości 2.
    calm = [(100, 10), (100, 10), (100, 2), (100, 2)]
    proposal = run_squeeze(squeeze(), [*calm, (103, 2)])
    assert proposal is not None
    assert proposal.action is IntentAction.OPEN
    # Zakres dnia: 101-105, od poprzedniego zamknięcia 100-105.
    assert proposal.stop_loss == Decimal(103 - 5)
    # Zamknięcie dokładnie na szczycie zakresu (102) to nie wybicie.
    assert run_squeeze(squeeze(), [*calm, (102, 2)]) is None


def test_squeeze_ignores_breakout_from_a_wide_range() -> None:
    wide = [(100, 2), (100, 2), (100, 2), (100, 10)]
    assert run_squeeze(squeeze(), [*wide, (111, 2)]) is None


def test_squeeze_threshold_is_the_share_of_narrower_days() -> None:
    # Szerokości 4, 20, 20: najnowsza (20) ma jedną węższą, czyli 1/3 okna.
    days = [(100, 2), (100, 2), (100, 10), (100, 10), (111, 2)]
    assert run_squeeze(squeeze("0.33"), days) is None
    assert run_squeeze(squeeze("0.34"), days) is not None


def test_squeeze_does_not_judge_by_the_breakout_day_itself() -> None:
    calm = [(100, 10), (100, 10), (100, 2), (100, 2)]
    assert run_squeeze(squeeze(), [*calm, (130, 25)]) is not None


def test_squeeze_exits_below_recent_lows() -> None:
    calm = [(100, 10), (100, 10), (100, 2), (100, 2)]
    proposal = run_squeeze(squeeze(), [*calm, (97, 1)], HOLDING)
    assert proposal is not None
    assert proposal.action is IntentAction.CLOSE
    assert run_squeeze(squeeze(), [*calm, (98, 1)], HOLDING) is None


# --- range_reversion ------------------------------------------------------------------------


def reversion(efficiency: str = "0.5", holding: int = 2) -> RangeReversion:
    return RangeReversion(
        ReversionParams(
            mean_days=4,
            regime_days=4,
            max_efficiency=Decimal(efficiency),
            entry_sigma=Decimal(1),
            max_holding_days=holding,
            atr_days=1,
            stop_atr=Decimal(1),
        )
    )


#: Średnia z 4 dni to 99, odchylenie 2,16, więc 96 leży 1,39 odchylenia niżej.
DIP = [100, 101, 99, 100, 96]


def test_reversion_buys_a_dip_in_a_sideways_market() -> None:
    proposal = feed(reversion(), DIP)
    assert proposal is not None
    assert proposal.action is IntentAction.OPEN
    assert proposal.stop_loss == Decimal(96 - 5)  # zakres od zamknięcia 100 do minimum 95


def test_reversion_ignores_dips_in_a_trend_and_small_dips() -> None:
    # Zmiana 4 na drodze 1 + 2 + 1 + 4 = 8: efektywność dokładnie 0,5.
    assert feed(reversion("0.5"), DIP) is not None
    assert feed(reversion("0.49"), DIP) is None
    assert feed(reversion(), [100, 101, 99, 100, 99]) is None
    assert feed(reversion(), [100, 100, 100, 100, 100]) is None


def test_reversion_exits_at_the_mean() -> None:
    # Średnia z 98, 99, 100 i 99 to 99, czyli dokładnie zamknięcie.
    proposal = feed(reversion(), [100, 98, 99, 100, 99], HOLDING)
    assert proposal is not None
    assert proposal.action is IntentAction.CLOSE
    assert "średniej" in proposal.rationale
    assert feed(reversion(), [100, 98, 99, 100, 98], HOLDING) is None


def test_reversion_exits_after_the_longest_holding_time() -> None:
    strategy = reversion(holding=2)
    feed(strategy, DIP)
    assert strategy.on_candle(candle(5, 95), HOLDING) is None
    proposal = strategy.on_candle(candle(6, 94), HOLDING)
    assert proposal is not None
    assert "przez 2 dni" in proposal.rationale
    # Następna pozycja liczy dni od nowa.
    strategy.on_candle(candle(7, 93), FLAT)
    assert strategy.on_candle(candle(8, 92), HOLDING) is None


def test_reversion_waits_for_the_mean_after_a_stop() -> None:
    strategy = reversion()
    feed(strategy, DIP[:-1])
    assert strategy.on_candle(candle(4, 96), STOPPED) is None
    for number, close in enumerate([100, 99, 101], start=5):
        assert strategy.on_candle(candle(number, close), FLAT) is None
    assert strategy.on_candle(candle(8, 96), FLAT) is not None

    for context, opens in ((STOPPED, False), (FLAT, True)):
        falling = reversion()
        feed(falling, [100, 101, 99, 100, 97, 98, 98, 97], context)
        assert (falling.on_candle(candle(8, 95), FLAT) is not None) is opens


# --- pozycje krótkie ------------------------------------------------------------------------


def play(strategy: Strategy, candles: Sequence[Candle]) -> list[tuple[int, str, Decimal | None]]:
    """Prowadzi pozycję po decyzjach strategii; stop-loss działa na cenach z dnia."""
    log: list[tuple[int, str, Decimal | None]] = []
    held: Direction | None = None
    stop = Decimal(0)
    for number, item in enumerate(candles):
        hit = held is not None and (
            item.low <= stop if held is Direction.LONG else item.high >= stop
        )
        context = StrategyContext(
            position_open=held is not None and not hit,
            stopped_out=hit,
            direction=held or Direction.LONG,
        )
        if hit:
            log.append((number, "stop", None))
            held = None
        proposal = strategy.on_candle(item, context)
        if proposal is None:
            continue
        if proposal.stop_loss is None:
            held = None
            log.append((number, "close", None))
        else:
            held, stop = proposal.direction, proposal.stop_loss
            log.append((number, held.value, stop))
    return log


def walk(seed: int, *, mirrored: bool) -> list[Candle]:
    generator = random.Random(seed)  # noqa: S311 - powtarzalne dane testowe
    level, candles = 1000, []
    for number in range(400):
        level += generator.randint(-30, 30) + (1000 - level) // 40
        spread = generator.randint(1, 15)
        candles.append(candle(number, 2000 - level if mirrored else level, spread))
    return candles


@pytest.mark.parametrize("seed", [1, 2, 3])
@pytest.mark.parametrize(
    "make",
    [
        lambda: DonchianLongShort(DonchianParams(entry_days=10, atr_days=5, stop_atr=Decimal(2))),
        lambda: ReversionLongShort(
            ReversionParams(mean_days=10, regime_days=15, max_efficiency=Decimal("0.4"), atr_days=5)
        ),
    ],
)
def test_short_rules_are_the_exact_mirror_of_long_rules(
    make: Callable[[], Strategy], seed: int
) -> None:
    """Na cenach odbitych wokół 1000 strategia robi to samo w przeciwną stronę."""
    original = play(make(), walk(seed, mirrored=False))
    mirrored = play(make(), walk(seed, mirrored=True))
    swap = {"long": "short", "short": "long"}
    assert mirrored == [
        (number, swap.get(what, what), None if stop is None else 2000 - stop)
        for number, what, stop in original
    ]
    kinds = {what for _, what, _ in original}
    assert {"long", "short", "close", "stop"} <= kinds


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_long_only_strategies_never_go_short(seed: int) -> None:
    trend = DonchianTrend(DonchianParams(entry_days=10, atr_days=5, stop_atr=Decimal(2)))
    dips = RangeReversion(
        ReversionParams(mean_days=10, regime_days=15, max_efficiency=Decimal("0.4"), atr_days=5)
    )
    for strategy in (trend, dips):
        kinds = {what for _, what, _ in play(strategy, walk(seed, mirrored=False))}
        assert "long" in kinds
        assert "short" not in kinds


def test_after_a_stopped_short_reversion_waits_for_the_mean() -> None:
    strategy = ReversionLongShort(reversion().params)
    spike = [100, 99, 101, 100, 104]
    proposal = feed(strategy, spike)
    assert proposal is not None
    assert proposal.direction is Direction.SHORT
    assert proposal.stop_loss == Decimal(104 + 5)  # zakres od zamknięcia 100 do maksimum 105
    stopped = StrategyContext(stopped_out=True, direction=Direction.SHORT)
    blocked = ReversionLongShort(reversion().params)
    assert feed(blocked, spike, stopped) is None


def test_reversal_needs_a_new_signal_after_the_exit() -> None:
    strategy = DonchianLongShort(DonchianParams(entry_days=4, atr_days=1, stop_atr=Decimal(2)))
    # 95 jest najniżej od 4 dni, ale najpierw trzeba wyjść z długiej pozycji.
    proposal = feed(strategy, [100, 101, 102, 103, 95], HOLDING)
    assert proposal is not None
    assert proposal.action is IntentAction.CLOSE
    assert strategy.on_candle(candle(5, 95), FLAT) is None
    lower = strategy.on_candle(candle(6, 94), FLAT)
    assert lower is not None
    assert lower.direction is Direction.SHORT
