"""Silnik ryzyka (moduł krytyczny): jedyna brama na rynek.

Zależy wyłącznie od ``aurex_bots.core`` (kontrakt import-linter w ``pyproject.toml``).
"""

from aurex_bots.risk.engine import DRAWDOWN_REASONS, RiskEngine, max_quantity
from aurex_bots.risk.kill_switch import EXPIRY_REASON, KillSwitch
from aurex_bots.risk.policy import (
    HARD_CEILINGS,
    EffectiveLimits,
    LimitChange,
    RiskLimits,
    RiskPolicy,
    apply_due_changes,
    check_bot_against_policy,
    effective_limits,
    load_bot_config,
    load_policy,
    plan_limit_changes,
)
from aurex_bots.risk.state import (
    AccountRiskState,
    BotRiskState,
    MarketSnapshot,
    OpenOrderState,
    PositionState,
)

__all__ = [
    "DRAWDOWN_REASONS",
    "EXPIRY_REASON",
    "HARD_CEILINGS",
    "AccountRiskState",
    "BotRiskState",
    "EffectiveLimits",
    "KillSwitch",
    "LimitChange",
    "MarketSnapshot",
    "OpenOrderState",
    "PositionState",
    "RiskEngine",
    "RiskLimits",
    "RiskPolicy",
    "apply_due_changes",
    "check_bot_against_policy",
    "effective_limits",
    "load_bot_config",
    "load_policy",
    "max_quantity",
    "plan_limit_changes",
]
