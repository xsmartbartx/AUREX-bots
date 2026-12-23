from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from aurex_bots.core import ConfigurationError, RiskPolicyError
from aurex_bots.core.config import load_yaml
from aurex_bots.risk import (
    HARD_CEILINGS,
    RiskPolicy,
    apply_due_changes,
    check_bot_against_policy,
    effective_limits,
    load_bot_config,
    load_policy,
    plan_limit_changes,
)
from tests import factories as f


class TestLimits:
    def test_defaults_match_documented_policy(self) -> None:
        limits = f.limits()
        assert limits.max_risk_per_trade_pct == Decimal(1)
        assert limits.bot_daily_loss_pct == Decimal(2)
        assert limits.account_daily_loss_pct == Decimal(3)
        assert limits.bot_max_drawdown_pct == Decimal(10)
        assert limits.account_max_drawdown_pct == Decimal(15)
        assert limits.max_effective_leverage == Decimal(2)
        assert limits.max_instrument_exposure_pct == Decimal(25)
        assert limits.correlation_threshold == Decimal("0.7")
        assert limits.price_band_pct == Decimal(1)
        assert limits.max_orders_per_minute == 10
        assert limits.max_data_age_seconds == 5
        assert limits.reconciliation_tolerance_seconds == 60
        assert limits.limit_increase_delay_hours == 24

    @pytest.mark.parametrize("name", sorted(HARD_CEILINGS))
    def test_hard_ceilings_cannot_be_exceeded(self, name: str) -> None:
        too_high = HARD_CEILINGS[name] + Decimal(1)
        value: object = (
            int(too_high) if name.startswith(("max_orders", "max_data", "recon")) else str(too_high)
        )
        if name == "correlation_threshold":
            value = "0.99"
        with pytest.raises((RiskPolicyError, ValidationError)):
            f.limits(**{name: value})

    def test_typo_like_value_rejected(self) -> None:
        with pytest.raises(RiskPolicyError):
            f.limits(risk_per_trade_pct="50", max_risk_per_trade_pct="1")

    def test_per_trade_not_above_its_cap(self) -> None:
        with pytest.raises(ValidationError, match="max_risk_per_trade_pct"):
            f.limits(risk_per_trade_pct="1.5", max_risk_per_trade_pct="1")

    def test_delay_cannot_be_shorter_than_24h(self) -> None:
        with pytest.raises(ValidationError):
            f.limits(limit_increase_delay_hours=1)


class TestPolicy:
    def test_instrument_in_one_group_only(self) -> None:
        with pytest.raises(ValidationError, match="należy do grup"):
            f.policy(groups={"a": [f.BTC], "b": [f.BTC, f.ETH]})

    def test_group_of(self) -> None:
        policy = f.policy(groups={"majors": [f.BTC, f.ETH]})
        assert policy.group_of(f.BTC) == (f.BTC, f.ETH)
        assert policy.group_of("SOLUSD.KRAKEN") == ("SOLUSD.KRAKEN",)

    def test_bot_against_policy(self) -> None:
        assert check_bot_against_policy(f.bot(), f.limits()) == []
        loose = f.bot(
            risk={
                "risk_per_trade_pct": "2",
                "daily_loss_limit_pct": "3",
                "max_drawdown_pct": "10",
                "max_effective_leverage": "3",
                "max_orders_per_minute": 30,
            }
        )
        violations = check_bot_against_policy(loose, f.limits())
        assert len(violations) == 4

    def test_effective_limits_take_minimum(self) -> None:
        eff = effective_limits(f.bot().risk, f.limits(max_effective_leverage="1.5"))
        assert eff.max_effective_leverage == Decimal("1.5")
        assert eff.risk_per_trade_pct == Decimal("0.5")


class TestAsymmetry:
    def test_decrease_is_immediate_increase_waits_24h(self) -> None:
        current = f.limits()
        proposed = f.limits(bot_daily_loss_pct="1.5", max_effective_leverage="3")
        changes = {c.field: c for c in plan_limit_changes(current, proposed, requested_at=f.NOW)}
        assert set(changes) == {"bot_daily_loss_pct", "max_effective_leverage"}
        assert not changes["bot_daily_loss_pct"].increases_risk
        assert changes["bot_daily_loss_pct"].effective_at == f.NOW
        assert changes["max_effective_leverage"].increases_risk
        assert changes["max_effective_leverage"].effective_at == f.NOW + timedelta(hours=24)

    def test_longer_delay_reduces_risk(self) -> None:
        changes = plan_limit_changes(
            f.limits(), f.limits(limit_increase_delay_hours=48), requested_at=f.NOW
        )
        assert len(changes) == 1
        assert not changes[0].increases_risk

    def test_shorter_delay_is_increase(self) -> None:
        current = f.limits(limit_increase_delay_hours=48)
        changes = plan_limit_changes(current, f.limits(), requested_at=f.NOW)
        assert changes[0].increases_risk
        # Karencja liczona z obecnej polityki (48 h), nie z proponowanej.
        assert changes[0].effective_at == f.NOW + timedelta(hours=48)

    def test_apply_due_changes(self) -> None:
        current = f.limits()
        proposed = f.limits(bot_daily_loss_pct="1.5", max_orders_per_minute=20)
        changes = plan_limit_changes(current, proposed, requested_at=f.NOW)

        now_limits = apply_due_changes(current, changes, now=f.NOW)
        assert now_limits.bot_daily_loss_pct == Decimal("1.5")
        assert now_limits.max_orders_per_minute == 10

        later = apply_due_changes(current, changes, now=f.NOW + timedelta(hours=24))
        assert later.max_orders_per_minute == 20
        assert apply_due_changes(current, (), now=f.NOW) is current

    def test_superseded_increase_does_not_override_later_reduction(self) -> None:
        current = f.limits()
        increase = plan_limit_changes(
            current, f.limits(max_effective_leverage="3"), requested_at=f.NOW
        )
        reduction = plan_limit_changes(
            current,
            f.limits(max_effective_leverage="1.5"),
            requested_at=f.NOW + timedelta(hours=1),
        )
        reduced = apply_due_changes(current, reduction, now=f.NOW + timedelta(hours=1))
        assert reduced.max_effective_leverage == Decimal("1.5")
        # Po 24 h starsza podwyżka nie może nadpisać późniejszego obniżenia.
        later = f.NOW + timedelta(hours=30)
        assert apply_due_changes(reduced, increase, now=later).max_effective_leverage == Decimal(
            "1.5"
        )
        both = increase + reduction
        assert apply_due_changes(reduced, both, now=later).max_effective_leverage == Decimal("1.5")

    def test_due_reduction_applies_while_newer_increase_waits(self) -> None:
        base = f.limits()
        hour = timedelta(hours=1)
        reduction = plan_limit_changes(
            base, f.limits(max_effective_leverage="1.5"), requested_at=f.NOW
        )
        increase = plan_limit_changes(
            base, f.limits(max_effective_leverage="3"), requested_at=f.NOW + hour
        )
        both = reduction + increase
        waiting = apply_due_changes(base, both, now=f.NOW + hour)
        assert waiting.max_effective_leverage == Decimal("1.5")
        # Podwyższenie planowano od wartości 2, a obowiązuje już 1,5: nie wchodzi w życie.
        after = apply_due_changes(waiting, both, now=f.NOW + 26 * hour)
        assert after.max_effective_leverage == Decimal("1.5")

    def test_increase_replaced_by_waiting_change_is_not_applied(self) -> None:
        base = f.limits()
        hour = timedelta(hours=1)
        first = plan_limit_changes(base, f.limits(max_effective_leverage="3"), requested_at=f.NOW)
        second = plan_limit_changes(
            base, f.limits(max_effective_leverage="2.5"), requested_at=f.NOW + hour
        )
        both = first + second
        assert apply_due_changes(base, both, now=f.NOW + 24 * hour) is base
        later = apply_due_changes(base, both, now=f.NOW + 25 * hour)
        assert later.max_effective_leverage == Decimal("2.5")

    def test_reductions_from_the_same_baseline_do_not_get_lost(self) -> None:
        base = f.limits()
        hour = timedelta(hours=1)
        middle = f.limits(max_effective_leverage="1.5")
        first = plan_limit_changes(base, middle, requested_at=f.NOW)
        second = plan_limit_changes(
            middle, f.limits(max_effective_leverage="1.2"), requested_at=f.NOW + hour
        )
        result = apply_due_changes(base, first + second, now=f.NOW + hour)
        assert result.max_effective_leverage == Decimal("1.2")
        assert apply_due_changes(result, first + second, now=f.NOW + 2 * hour) is result

    def test_increase_that_cannot_apply_does_not_hide_an_earlier_reduction(self) -> None:
        base = f.limits()  # ryzyko 0,5% i pułap 1%
        hour = timedelta(hours=1)
        tight = f.limits(risk_per_trade_pct="0.2", max_risk_per_trade_pct="0.8")
        first = plan_limit_changes(base, tight, requested_at=f.NOW)
        second = plan_limit_changes(
            tight,
            f.limits(risk_per_trade_pct="0.3", max_risk_per_trade_pct="0.4"),
            requested_at=f.NOW + hour,
        )
        # Podwyższenie do 0,3 planowano od 0,2, a obowiązuje jeszcze 0,5. Bez obniżenia do 0,2
        # ryzyko na transakcję przekroczyłoby nowy pułap 0,4 i limity byłyby niepoprawne.
        result = apply_due_changes(base, first + second, now=f.NOW + 26 * hour)
        assert result.risk_per_trade_pct == Decimal("0.2")
        assert result.max_risk_per_trade_pct == Decimal("0.4")


class TestLoading:
    root = Path(__file__).resolve().parents[3]

    def test_repository_policy_is_valid(self) -> None:
        policy = load_policy(self.root / "config" / "risk-policy.yaml")
        assert isinstance(policy, RiskPolicy)
        assert policy.limits.max_risk_per_trade_pct == Decimal("1.0")
        assert policy.limits.correlation_threshold == Decimal("0.7")

    def test_example_bots_are_valid_and_within_policy(self) -> None:
        # Akcje mają osobną politykę; bot krypto nie może się na nią powołać i odwrotnie.
        policies = {"KRAKEN": "risk-policy.yaml", "ALPACA": "risk-policy-stocks.yaml"}
        bots = sorted((self.root / "config" / "bots").glob("*.example.yaml"))
        assert bots
        for path in bots:
            bot = load_bot_config(path)
            policy = load_policy(self.root / "config" / policies[bot.venue])
            assert check_bot_against_policy(bot, policy.limits) == [], path.name

    def test_decimals_are_read_exactly_as_written(self, tmp_path: Path) -> None:
        path = tmp_path / "amounts.yaml"
        path.write_text("a: 0.12345678901234567890\nb: [1.10, 5]\n", encoding="utf-8")
        assert load_yaml(path, what="kwot") == {"a": "0.12345678901234567890", "b": ["1.10", 5]}

    def test_missing_or_broken_file(self, tmp_path: Path) -> None:
        with pytest.raises(ConfigurationError):
            load_policy(tmp_path / "missing.yaml")
        broken = tmp_path / "broken.yaml"
        broken.write_text("limits: [unclosed", encoding="utf-8")
        with pytest.raises(ConfigurationError):
            load_policy(broken)
        with pytest.raises(ConfigurationError):
            load_bot_config(broken)
