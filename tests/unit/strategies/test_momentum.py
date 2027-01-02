"""Reguły z karty strategii, sprawdzane na krótkich horyzontach (1, 2 i 3 dni)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from pydantic import ValidationError

from aurex_bots.core import Candle, IntentAction
from aurex_bots.strategies import (
    MomentumParams,
    Proposal,
    StrategyContext,
    TimeSeriesMomentum,
)

FLAT = StrategyContext()
HOLDING = StrategyContext(position_open=True)
STOPPED = StrategyContext(stopped_out=True)
PARAMS = MomentumParams(horizons_days=(1, 2, 3), atr_days=1, stop_atr=Decimal(2))


def candle(day: int, close: int, *, interval: int = 86_400) -> Candle:
    return Candle(
        instrument_id="BTC/USD.KRAKEN",
        interval=interval,
        start=datetime(2024, 1, 1, tzinfo=UTC) + timedelta(days=day),
        open=Decimal(close),
        high=Decimal(close + 1),
        low=Decimal(close - 1),
        close=Decimal(close),
        volume=Decimal(1),
    )


def feed(
    strategy: TimeSeriesMomentum, closes: Sequence[int], context: StrategyContext = FLAT
) -> Proposal | None:
    """Podaje rozbieg bez pozycji, a ``context`` dopiero przy ostatniej świecy."""
    for day, close in enumerate(closes[:-1]):
        strategy.on_candle(candle(day, close), FLAT)
    return strategy.on_candle(candle(len(closes) - 1, closes[-1]), context)


def test_base_variant_matches_strategy_card() -> None:
    params = TimeSeriesMomentum().params
    assert params.horizons_days == (30, 90, 180)
    assert (params.enter_votes, params.exit_votes) == (3, 1)
    assert (params.atr_days, params.stop_atr) == (20, Decimal(3))
    assert TimeSeriesMomentum().warmup == 181


def test_enters_when_all_horizons_agree() -> None:
    proposal = feed(TimeSeriesMomentum(PARAMS), [100, 101, 102, 103])
    assert proposal is not None
    assert proposal.action is IntentAction.OPEN
    # ATR(1) = max(104-102, |104-102|, |102-102|) = 2; stop 103 - 2·2
    assert proposal.stop_loss == Decimal(99)
    assert "3 z 3" in proposal.rationale


def test_no_decision_before_warmup() -> None:
    assert feed(TimeSeriesMomentum(PARAMS), [100, 101, 102]) is None


@pytest.mark.parametrize("closes", [[100, 101, 104, 103], [100, 100, 100, 100]])
def test_no_entry_without_full_agreement(closes: list[int]) -> None:
    assert feed(TimeSeriesMomentum(PARAMS), closes) is None


def test_holds_with_two_votes_and_exits_with_one() -> None:
    assert feed(TimeSeriesMomentum(PARAMS), [100, 101, 104, 103], HOLDING) is None
    proposal = feed(TimeSeriesMomentum(PARAMS), [100, 105, 104, 103], HOLDING)
    assert proposal is not None
    assert proposal.action is IntentAction.CLOSE
    assert proposal.stop_loss is None


def test_does_not_add_to_open_position() -> None:
    assert feed(TimeSeriesMomentum(PARAMS), [100, 101, 102, 103], HOLDING) is None


def test_reentry_after_stop_waits_for_a_day_without_full_agreement() -> None:
    strategy = TimeSeriesMomentum(PARAMS)
    assert feed(strategy, [100, 101, 102, 103], STOPPED) is None
    assert strategy.on_candle(candle(4, 104), FLAT) is None  # nadal 3 z 3
    assert strategy.on_candle(candle(5, 103), FLAT) is None  # 2 z 3: blokada znika
    assert strategy.on_candle(candle(6, 105), FLAT) is not None


def test_stop_on_a_day_without_agreement_does_not_block() -> None:
    strategy = TimeSeriesMomentum(PARAMS)
    assert feed(strategy, [100, 101, 104, 103], STOPPED) is None
    assert strategy.on_candle(candle(4, 105), FLAT) is not None


def test_no_entry_when_stop_would_be_below_zero() -> None:
    params = PARAMS.model_copy(update={"stop_atr": Decimal(100)})
    assert feed(TimeSeriesMomentum(params), [100, 101, 102, 103]) is None


def test_rejects_wrong_interval_and_order() -> None:
    strategy = TimeSeriesMomentum(PARAMS)
    with pytest.raises(ValueError, match="86400"):
        strategy.on_candle(candle(0, 100, interval=3600), FLAT)
    strategy.on_candle(candle(1, 100), FLAT)
    with pytest.raises(ValueError, match="po kolei"):
        strategy.on_candle(candle(1, 100), FLAT)


@pytest.mark.parametrize(
    "bad",
    [
        {"horizons_days": (0, 1, 2)},
        {"horizons_days": (1, 1, 2)},
        {"enter_votes": 4},
        {"enter_votes": 1, "exit_votes": 1},
    ],
)
def test_params_validation(bad: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        MomentumParams.model_validate(bad)


def test_proposal_requires_stop_only_for_entries() -> None:
    with pytest.raises(ValueError, match="Stop-loss"):
        Proposal(action=IntentAction.OPEN, rationale="x")
    with pytest.raises(ValueError, match="Stop-loss"):
        Proposal(action=IntentAction.CLOSE, rationale="x", stop_loss=Decimal(1))
