"""Fabryki obiektów testowych. Wartości domyślne opisują zdrowe konto bez pozycji."""

from __future__ import annotations

import itertools
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from aurex_bots.core import (
    BotConfig,
    Direction,
    FixedClock,
    Instrument,
    IntentAction,
    Lifecycle,
    PositionIntent,
)
from aurex_bots.risk import (
    AccountRiskState,
    BotRiskState,
    MarketSnapshot,
    RiskEngine,
    RiskLimits,
    RiskPolicy,
)

NOW = datetime(2026, 12, 21, 12, 0, tzinfo=UTC)
BTC = "BTCUSD.KRAKEN"
ETH = "ETHUSD.KRAKEN"

_ids = itertools.count(1)


def sequential_ids(prefix: str) -> str:
    return f"{prefix}-{next(_ids):06d}"


def instrument(**overrides: Any) -> Instrument:
    data: dict[str, Any] = {
        "instrument_id": BTC,
        "venue": "KRAKEN",
        "symbol": "BTCUSD",
        "type": "spot",
        "base_currency": "BTC",
        "quote_currency": "USD",
        "price_increment": "0.1",
        "size_increment": "0.00001",
        "min_quantity": "0.0001",
        "min_notional": "5",
        "taker_fee_rate": "0.0040",
    }
    data.update(overrides)
    return Instrument.model_validate(data)


def eth_instrument(**overrides: Any) -> Instrument:
    data: dict[str, Any] = {
        "instrument_id": ETH,
        "symbol": "ETHUSD",
        "base_currency": "ETH",
        "price_increment": "0.01",
        "size_increment": "0.0001",
        "min_quantity": "0.001",
    }
    data.update(overrides)
    return instrument(**data)


def bot(**overrides: Any) -> BotConfig:
    data: dict[str, Any] = {
        "bot_id": "trend-btc-01",
        "strategy": "time_series_momentum",
        "strategy_version": "0.1.0",
        "mode": "L1",
        "lifecycle": Lifecycle.PAPER,
        "venue": "KRAKEN",
        "account": "sub-trend-01",
        "instruments": ["BTCUSD", "ETHUSD"],
        "risk": {
            "risk_per_trade_pct": "0.5",
            "daily_loss_limit_pct": "2",
            "max_drawdown_pct": "10",
            "max_effective_leverage": "2",
            "max_orders_per_minute": 10,
        },
    }
    data.update(overrides)
    return BotConfig.model_validate(data)


def limits(**overrides: Any) -> RiskLimits:
    data: dict[str, Any] = {"max_order_notional": "100000"}
    data.update(overrides)
    return RiskLimits.model_validate(data)


def policy(groups: dict[str, list[str]] | None = None, **limit_overrides: Any) -> RiskPolicy:
    return RiskPolicy(
        version="test-1",
        effective_from=NOW - timedelta(days=1),
        limits=limits(**limit_overrides),
        correlation_groups={k: tuple(v) for k, v in (groups or {}).items()},
    )


def market(
    bid: str = "100000", ask: str = "100010", ts: datetime = NOW, **overrides: Any
) -> MarketSnapshot:
    data: dict[str, Any] = {"instrument_id": BTC, "bid": bid, "ask": ask, "ts": ts}
    data.update(overrides)
    return MarketSnapshot.model_validate(data)


def account(equity: str = "10000", **overrides: Any) -> AccountRiskState:
    data: dict[str, Any] = {
        "account_id": "sub-trend-01",
        "equity": equity,
        "day_start_equity": equity,
        "peak_equity": equity,
    }
    data.update(overrides)
    return AccountRiskState.model_validate(data)


def bot_state(equity: str = "10000", **overrides: Any) -> BotRiskState:
    data: dict[str, Any] = {
        "bot_id": "trend-btc-01",
        "equity": equity,
        "day_start_equity": equity,
        "peak_equity": equity,
    }
    data.update(overrides)
    return BotRiskState.model_validate(data)


def open_intent(**overrides: Any) -> PositionIntent:
    data: dict[str, Any] = {
        "intent_id": f"int-{next(_ids):06d}",
        "bot_id": "trend-btc-01",
        "instrument_id": BTC,
        "created_at": NOW,
        "action": IntentAction.OPEN,
        "direction": Direction.LONG,
        "stop_loss": "98000",
        "rationale": "test",
    }
    data.update(overrides)
    return PositionIntent.model_validate(data)


def close_intent(**overrides: Any) -> PositionIntent:
    data: dict[str, Any] = {
        "action": IntentAction.CLOSE,
        "stop_loss": None,
    }
    data.update(overrides)
    return open_intent(**data)


def engine(pol: RiskPolicy | None = None, now: datetime = NOW) -> RiskEngine:
    return RiskEngine(pol or policy(), FixedClock(now), id_factory=sequential_ids)


def d(value: str | int) -> Decimal:
    return Decimal(value)
