"""Syntetyczny rynek i strategia ze scenariusza: wynik da się policzyć ręcznie."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from aurex_bots.core import Candle, Direction, FeeSchedule, FeeTier, IntentAction, Lifecycle
from aurex_bots.market_data.candles import resample
from aurex_bots.processing import CostModel
from aurex_bots.quant_lab.backtest import BacktestResult, BacktestSetup, run_backtest
from aurex_bots.strategies import Proposal, StrategyContext
from tests import factories as f

BTC = "BTC/USD.KRAKEN"
START = datetime(2024, 1, 1, tzinfo=UTC)
DAY = timedelta(days=1)
HOUR = timedelta(hours=1)
FEE = Decimal("0.004")

COSTS = CostModel.model_validate(
    {
        "instrument_id": BTC,
        "instrument_type": "spot",
        "fees": FeeSchedule(
            source="test",
            checked_on=date(2026, 12, 21),
            volume_currency="USD",
            tiers=(FeeTier(min_volume=Decimal(0), taker_rate=FEE, maker_rate=FEE),),
        ),
        "volume_30d": "0",
        "half_spread_bps": "1",
        "slippage": {"base_bps": "4", "impact_bps": "0"},
        "latency_ms": 500,
        "funding_rate_per_8h": "0",
    }
)


def day(number: int) -> datetime:
    return START + number * DAY


def hourly_market(
    days: int, overrides: Mapping[datetime, tuple[str, str, str, str]] | None = None
) -> list[Candle]:
    """Płaski rynek po 1000 USD; ``overrides`` podmienia OHLC wybranych godzin."""
    flat = ("1000", "1000", "1000", "1000")
    candles = []
    for index in range(days * 24):
        start = START + index * HOUR
        o, h, low, c = (overrides or {}).get(start, flat)
        candles.append(
            Candle(
                instrument_id=BTC,
                interval=3600,
                start=start,
                open=Decimal(o),
                high=Decimal(h),
                low=Decimal(low),
                close=Decimal(c),
                volume=Decimal(100),
                trades=10,
            )
        )
    return candles


class ScriptedStrategy:
    """Robi dokładnie to, co w scenariuszu: klucz to numer dnia, po którym zapada decyzja.

    ``900`` otwiera długą pozycję ze stop-lossem 900, ``short 1100`` krótką, ``close`` zamyka.
    """

    name = "time_series_momentum"
    version = "0.1.0"
    interval = 86_400
    warmup = 2

    def __init__(self, script: Mapping[int, str]) -> None:
        self.script = script
        self.contexts: dict[int, StrategyContext] = {}

    def on_candle(self, candle: Candle, context: StrategyContext) -> Proposal | None:
        number = (candle.start - START).days
        self.contexts[number] = context
        step = self.script.get(number)
        if step is None:
            return None
        if step == "close":
            return Proposal(action=IntentAction.CLOSE, rationale="scenariusz")
        side, _, stop = step.rpartition(" ")
        return Proposal(
            action=IntentAction.OPEN,
            rationale="scenariusz",
            stop_loss=Decimal(stop),
            direction=Direction.SHORT if side == "short" else Direction.LONG,
        )


def run(
    script: Mapping[int, str],
    *,
    days: int = 12,
    overrides: Mapping[datetime, tuple[str, str, str, str]] | None = None,
    trade_from: int = 5,
    hourly: Sequence[Candle] | None = None,
) -> tuple[BacktestResult, ScriptedStrategy]:
    candles = list(hourly) if hourly is not None else hourly_market(days, overrides)
    strategy = ScriptedStrategy(script)
    setup = BacktestSetup(
        bot=f.bot(instruments=["BTC/USD"], lifecycle=Lifecycle.BACKTEST),
        instrument=f.instrument(instrument_id=BTC, symbol="BTC/USD", taker_fee_rate=str(FEE)),
        policy=f.policy(),
        costs=COSTS,
        capital=Decimal(10_000),
        trade_from=day(trade_from),
        trade_until=day(days),
    )
    result = run_backtest(setup, strategy, daily=resample(candles, 86_400), hourly=candles)
    return result, strategy
