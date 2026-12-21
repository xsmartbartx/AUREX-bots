"""Polityka ryzyka: limity, twarde pułapy i zasada asymetrii zmian.

Wartości domyślne pochodzą z tabeli limitów w ``docs/risk-policy.md``. Plik
``config/risk-policy.yaml`` jest źródłem prawdy w działającym systemie.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Self

import yaml
from pydantic import Field, model_validator

from aurex_bots.core.errors import ConfigurationError, RiskPolicyError
from aurex_bots.core.models import BotConfig, BotRiskConfig, DomainModel
from aurex_bots.core.types import Fraction, InstrumentId, Percent, PositiveAmount, UtcDatetime

#: Twarde pułapy w kodzie. Polityki nie da się ustawić powyżej nich bez zmiany kodu,
#: przeglądu i nowego wydania. Chronią przed literówką w konfiguracji (np. 50 zamiast 0.5).
HARD_CEILINGS: dict[str, Decimal] = {
    "risk_per_trade_pct": Decimal(2),
    "max_risk_per_trade_pct": Decimal(2),
    "bot_daily_loss_pct": Decimal(5),
    "account_daily_loss_pct": Decimal(10),
    "bot_max_drawdown_pct": Decimal(25),
    "account_max_drawdown_pct": Decimal(35),
    "max_effective_leverage": Decimal(5),
    "max_instrument_exposure_pct": Decimal(50),
    "correlation_threshold": Decimal("0.95"),
    "price_band_pct": Decimal(3),
    "max_orders_per_minute": Decimal(60),
    "max_data_age_seconds": Decimal(30),
    "reconciliation_tolerance_seconds": Decimal(300),
}

#: Pola, dla których MNIEJSZA wartość oznacza większe ryzyko (krótsza karencja).
_LOWER_IS_RISKIER = frozenset({"limit_increase_delay_hours"})
_MIN_DELAY_HOURS = 24


class RiskLimits(DomainModel):
    """Limity konta i domyślne limity botów (tabela „Zarządzanie ryzykiem”)."""

    risk_per_trade_pct: Percent = Decimal("0.5")
    max_risk_per_trade_pct: Percent = Decimal(1)
    bot_daily_loss_pct: Percent = Decimal(2)
    account_daily_loss_pct: Percent = Decimal(3)
    bot_max_drawdown_pct: Percent = Decimal(10)
    account_max_drawdown_pct: Percent = Decimal(15)
    max_effective_leverage: PositiveAmount = Decimal(2)
    max_instrument_exposure_pct: Percent = Decimal(25)
    correlation_threshold: Fraction = Decimal("0.7")
    price_band_pct: Percent = Decimal(1)
    max_order_notional: PositiveAmount
    max_orders_per_minute: int = Field(default=10, gt=0)
    max_data_age_seconds: int = Field(default=5, gt=0)
    reconciliation_tolerance_seconds: int = Field(default=60, gt=0)
    limit_increase_delay_hours: int = Field(default=24, ge=_MIN_DELAY_HOURS)

    @model_validator(mode="after")
    def _check(self) -> Self:
        for name, ceiling in HARD_CEILINGS.items():
            value = Decimal(getattr(self, name))
            if value > ceiling:
                msg = f"{name}={value} przekracza twardy pułap {ceiling}"
                raise RiskPolicyError(msg)
        if self.risk_per_trade_pct > self.max_risk_per_trade_pct:
            msg = "risk_per_trade_pct nie może przekraczać max_risk_per_trade_pct"
            raise ValueError(msg)
        return self

    def numeric(self, name: str) -> Decimal:
        return Decimal(getattr(self, name))


class RiskPolicy(DomainModel):
    version: str = Field(min_length=1, max_length=32)
    effective_from: UtcDatetime
    limits: RiskLimits
    #: Grupy instrumentów o korelacji powyżej progu; grupa liczona jak jedna pozycja.
    correlation_groups: dict[str, tuple[InstrumentId, ...]] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _check_groups(self) -> Self:
        seen: dict[str, str] = {}
        for group, members in self.correlation_groups.items():
            for instrument_id in members:
                if instrument_id in seen:
                    msg = f"{instrument_id} należy do grup {seen[instrument_id]} i {group}"
                    raise ValueError(msg)
                seen[instrument_id] = group
        return self

    def group_of(self, instrument_id: str) -> tuple[str, ...]:
        """Instrumenty liczone razem z ``instrument_id`` (z nim włącznie)."""
        for members in self.correlation_groups.values():
            if instrument_id in members:
                return members
        return (instrument_id,)


class EffectiveLimits(DomainModel):
    """Limity obowiązujące konkretnego bota: minimum z polityki i konfiguracji bota."""

    risk_per_trade_pct: Percent
    bot_daily_loss_pct: Percent
    bot_max_drawdown_pct: Percent
    max_effective_leverage: PositiveAmount
    max_orders_per_minute: int


def check_bot_against_policy(bot: BotConfig, limits: RiskLimits) -> list[str]:
    """Lista naruszeń: limity bota nie mogą być luźniejsze niż polityka."""
    pairs = {
        "risk_per_trade_pct": limits.max_risk_per_trade_pct,
        "daily_loss_limit_pct": limits.bot_daily_loss_pct,
        "max_drawdown_pct": limits.bot_max_drawdown_pct,
        "max_effective_leverage": limits.max_effective_leverage,
        "max_orders_per_minute": Decimal(limits.max_orders_per_minute),
    }
    violations = []
    for name, policy_value in pairs.items():
        bot_value = Decimal(getattr(bot.risk, name))
        if bot_value > policy_value:
            violations.append(f"{bot.bot_id}: {name}={bot_value} > polityka {policy_value}")
    return violations


def effective_limits(bot_risk: BotRiskConfig, limits: RiskLimits) -> EffectiveLimits:
    return EffectiveLimits(
        risk_per_trade_pct=min(bot_risk.risk_per_trade_pct, limits.max_risk_per_trade_pct),
        bot_daily_loss_pct=min(bot_risk.daily_loss_limit_pct, limits.bot_daily_loss_pct),
        bot_max_drawdown_pct=min(bot_risk.max_drawdown_pct, limits.bot_max_drawdown_pct),
        max_effective_leverage=min(bot_risk.max_effective_leverage, limits.max_effective_leverage),
        max_orders_per_minute=min(bot_risk.max_orders_per_minute, limits.max_orders_per_minute),
    )


# --- Zasada asymetrii --------------------------------------------------------


class LimitChange(DomainModel):
    field: str
    old: Decimal
    new: Decimal
    increases_risk: bool
    requested_at: UtcDatetime
    effective_at: UtcDatetime


def plan_limit_changes(
    current: RiskLimits, proposed: RiskLimits, *, requested_at: UtcDatetime
) -> tuple[LimitChange, ...]:
    """Planuje zmiany limitów.

    Zmniejszenie ryzyka obowiązuje od razu. Zwiększenie ryzyka obowiązuje po
    karencji ``limit_increase_delay_hours`` z polityki obecnej (nie proponowanej),
    więc karencji nie da się skrócić tą samą zmianą.
    """
    delay = timedelta(hours=current.limit_increase_delay_hours)
    changes = []
    for name in RiskLimits.model_fields:
        old, new = current.numeric(name), proposed.numeric(name)
        if old == new:
            continue
        riskier = new < old if name in _LOWER_IS_RISKIER else new > old
        changes.append(
            LimitChange(
                field=name,
                old=old,
                new=new,
                increases_risk=riskier,
                requested_at=requested_at,
                effective_at=requested_at + delay if riskier else requested_at,
            )
        )
    return tuple(changes)


def apply_due_changes(
    current: RiskLimits, changes: tuple[LimitChange, ...], *, now: UtcDatetime
) -> RiskLimits:
    """Zwraca limity z zastosowanymi zmianami, których czas wejścia minął.

    Dla każdego pola liczy się tylko najnowsza zaplanowana zmiana, a stosuje się ją
    wyłącznie wtedy, gdy obecna wartość nadal równa się wartości sprzed zmiany.
    Starsze podwyższenie limitu nie nadpisze więc późniejszego obniżenia.
    """
    latest: dict[str, LimitChange] = {}
    for change in changes:
        known = latest.get(change.field)
        if known is None or change.requested_at >= known.requested_at:
            latest[change.field] = change
    due = {
        name: change.new
        for name, change in latest.items()
        if change.effective_at <= now and current.numeric(name) == change.old
    }
    if not due:
        return current
    data = current.model_dump()
    for name, value in due.items():
        default = RiskLimits.model_fields[name].default
        data[name] = int(value) if isinstance(default, int) else value
    return RiskLimits.model_validate(data)


# --- Wczytywanie -------------------------------------------------------------


def load_policy(path: Path) -> RiskPolicy:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        msg = f"Nie można wczytać polityki ryzyka z {path}: {exc}"
        raise ConfigurationError(msg) from exc
    return RiskPolicy.model_validate(_stringify_numbers(raw))


def load_bot_config(path: Path) -> BotConfig:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        msg = f"Nie można wczytać konfiguracji bota z {path}: {exc}"
        raise ConfigurationError(msg) from exc
    return BotConfig.model_validate(_stringify_numbers(raw))


def _stringify_numbers(value: object) -> object:
    """YAML zamienia ``0.25`` na float; kwoty przekazujemy dalej jako tekst."""
    if isinstance(value, float):
        return repr(value)
    if isinstance(value, dict):
        return {k: _stringify_numbers(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_stringify_numbers(v) for v in value]
    return value
