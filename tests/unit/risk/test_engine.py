from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from aurex_bots.core import (
    ConfigurationError,
    Direction,
    FixedClock,
    KillSwitchLevel,
    Lifecycle,
    OrderSide,
    RiskDecision,
    RiskOutcome,
)
from aurex_bots.risk import KillSwitch, RiskEngine, max_quantity
from tests import factories as f


def evaluate(
    intent=None,
    *,
    engine=None,
    bot=None,
    instrument=None,
    market=None,
    account=None,
    bot_state=None,
) -> RiskDecision:
    return (engine or f.engine()).evaluate(
        intent or f.open_intent(),
        bot=bot or f.bot(),
        instrument=instrument or f.instrument(),
        market=market or f.market(),
        account=account or f.account(),
        bot_state=bot_state or f.bot_state(),
    )


def failed(decision: RiskDecision) -> set[str]:
    return {c.name for c in decision.checks if not c.passed}


class TestOpenSizing:
    def test_accepts_and_sizes_by_risk_per_trade(self) -> None:
        decision = evaluate()
        assert decision.outcome is RiskOutcome.ACCEPTED
        assert decision.side is OrderSide.BUY
        assert decision.limit_price == Decimal("100010.0")
        assert decision.stop_loss == Decimal("98000.0")
        # Budżet 0,5% z 10 000 = 50 USD; ryzyko na 1 BTC = 2010 + prowizje 792,04.
        assert decision.quantity == Decimal("0.01784")
        assert decision.quantity * Decimal("2802.04") <= Decimal(50)
        assert not decision.reduce_only
        assert decision.policy_version == "test-1"

    def test_confidence_scales_size(self) -> None:
        full = evaluate()
        half = evaluate(f.open_intent(confidence="0.5"))
        assert half.quantity == Decimal("0.00892")
        assert half.quantity < full.quantity

    def test_short_uses_bid_and_stop_above(self) -> None:
        intent = f.open_intent(direction=Direction.SHORT, stop_loss="102000.05")
        decision = evaluate(intent, instrument=f.instrument(type="perpetual"))
        assert decision.outcome is RiskOutcome.ACCEPTED
        assert decision.side is OrderSide.SELL
        assert decision.limit_price == Decimal("100000.0")
        # Stop zaokrąglony w stronę wejścia (w dół dla pozycji krótkiej).
        assert decision.stop_loss == Decimal("102000.0")
        # Na spocie nie da się sprzedać tego, czego się nie ma.
        assert failed(evaluate(intent)) == {"short_allowed"}

    def test_uses_bot_limit_when_stricter_than_policy(self) -> None:
        strict_bot = f.bot(
            risk={
                "risk_per_trade_pct": "0.25",
                "daily_loss_limit_pct": "2",
                "max_drawdown_pct": "10",
                "max_effective_leverage": "2",
                "max_orders_per_minute": 10,
            }
        )
        assert evaluate(bot=strict_bot).quantity == Decimal("0.00892")

    def test_explicit_entry_price_inside_band(self) -> None:
        decision = evaluate(f.open_intent(entry_price="99900.04"))
        assert decision.limit_price == Decimal("99900.0")


class TestCaps:
    def test_reduced_by_instrument_exposure(self) -> None:
        account = f.account(
            positions=[{"instrument_id": f.BTC, "quantity": "0.015", "mark_price": "100005"}]
        )
        decision = evaluate(account=account)
        assert decision.outcome is RiskOutcome.REDUCED
        assert decision.quantity == Decimal("0.00999")
        assert "przycięto" in next(
            c.detail for c in decision.checks if c.name == "instrument_exposure"
        )

    def test_open_orders_count_towards_exposure(self) -> None:
        account = f.account(
            open_orders=[
                {
                    "bot_id": "other",
                    "instrument_id": f.BTC,
                    "side": "buy",
                    "price": "99000",
                    "quantity": "0.02",
                }
            ]
        )
        decision = evaluate(account=account)
        assert decision.outcome is RiskOutcome.REDUCED
        assert decision.quantity * Decimal("100010") <= Decimal(2500) - Decimal(1980)

    def test_reduced_by_correlated_group(self) -> None:
        engine = f.engine(f.policy(groups={"majors": [f.BTC, f.ETH]}))
        account = f.account(
            positions=[{"instrument_id": f.ETH, "quantity": "0.5", "mark_price": "4000"}]
        )
        decision = evaluate(engine=engine, account=account)
        assert decision.outcome is RiskOutcome.REDUCED
        assert decision.quantity == Decimal("0.00499")

    def test_reduced_by_leverage(self) -> None:
        engine = f.engine(f.policy(max_instrument_exposure_pct="50"))
        account = f.account(
            positions=[{"instrument_id": f.ETH, "quantity": "4.9", "mark_price": "4000"}]
        )
        decision = evaluate(engine=engine, account=account)
        assert decision.outcome is RiskOutcome.REDUCED
        assert decision.quantity * Decimal("100010") <= Decimal(20000) - Decimal(19600)

    def test_reduced_by_max_order_notional(self) -> None:
        decision = evaluate(engine=f.engine(f.policy(max_order_notional="1000")))
        assert decision.outcome is RiskOutcome.REDUCED
        assert decision.quantity == Decimal("0.00999")

    def test_rejected_when_too_small_for_exchange(self) -> None:
        decision = evaluate(bot_state=f.bot_state(equity="50"))
        assert decision.outcome is RiskOutcome.REJECTED
        assert "minimum_size" in failed(decision)


class TestGates:
    def test_stale_market_data(self) -> None:
        decision = evaluate(market=f.market(ts=f.NOW - timedelta(seconds=6)))
        assert decision.outcome is RiskOutcome.REJECTED
        assert failed(decision) == {"data_freshness"}

    def test_stream_without_heartbeat(self) -> None:
        decision = evaluate(market=f.market(stream_healthy=False))
        assert failed(decision) == {"data_freshness"}

    def test_market_timestamp_from_future(self) -> None:
        decision = evaluate(market=f.market(ts=f.NOW + timedelta(seconds=3)))
        assert failed(decision) == {"data_freshness"}

    def test_price_outside_band(self) -> None:
        decision = evaluate(f.open_intent(entry_price="98500", stop_loss="97000"))
        assert failed(decision) == {"price_band"}

    def test_wide_spread_rejected(self) -> None:
        decision = evaluate(market=f.market(bid="99000", ask="101100"))
        assert "price_band" in failed(decision)

    def test_stop_must_be_below_limit_price_for_long(self) -> None:
        decision = evaluate(f.open_intent(stop_loss="100020"))
        assert failed(decision) == {"stop_loss_side"}

    @pytest.mark.parametrize("level", [KillSwitchLevel.PAUSE_ACCOUNT, KillSwitchLevel.FLATTEN])
    def test_account_kill_switch_blocks_open(self, level: KillSwitchLevel) -> None:
        decision = evaluate(account=f.account(kill_level=level))
        assert failed(decision) == {"kill_switch"}

    def test_paused_bot_blocks_open(self) -> None:
        decision = evaluate(bot_state=f.bot_state(paused=True))
        assert failed(decision) == {"kill_switch"}

    def test_reconciliation_mismatch_pauses_account(self) -> None:
        account = f.account(reconciliation_mismatch_since=f.NOW - timedelta(seconds=61))
        decision = evaluate(account=account)
        assert failed(decision) == {"reconciliation"}
        assert decision.kill_switch_triggers[0].level is KillSwitchLevel.PAUSE_ACCOUNT

    def test_short_reconciliation_mismatch_tolerated(self) -> None:
        account = f.account(reconciliation_mismatch_since=f.NOW - timedelta(seconds=30))
        assert evaluate(account=account).approved

    def test_order_rate_pauses_bot(self) -> None:
        times = [f.NOW - timedelta(seconds=s) for s in range(1, 11)]
        decision = evaluate(bot_state=f.bot_state(recent_order_times=times))
        assert failed(decision) == {"order_rate"}
        assert decision.kill_switch_triggers[0].level is KillSwitchLevel.PAUSE_BOT

    def test_old_orders_do_not_count(self) -> None:
        times = [f.NOW - timedelta(seconds=61 + s) for s in range(20)]
        assert evaluate(bot_state=f.bot_state(recent_order_times=times)).approved

    def test_bot_daily_loss_pauses_bot_until_utc_midnight(self) -> None:
        state = f.bot_state(equity="9800", day_start_equity="10000", peak_equity="10000")
        decision = evaluate(bot_state=state)
        assert failed(decision) == {"bot_daily_loss"}
        (trigger,) = decision.kill_switch_triggers
        assert trigger.level is KillSwitchLevel.PAUSE_BOT
        assert trigger.expires_at == datetime(2026, 12, 22, tzinfo=UTC)

    def test_account_daily_loss_pauses_account_until_midnight(self) -> None:
        account = f.account(equity="9700", day_start_equity="10000", peak_equity="10000")
        decision = evaluate(account=account)
        assert failed(decision) == {"account_daily_loss"}
        (trigger,) = decision.kill_switch_triggers
        assert trigger.level is KillSwitchLevel.PAUSE_ACCOUNT
        assert trigger.expires_at == datetime(2026, 12, 22, tzinfo=UTC)

    def test_daily_pause_outlives_recovery_via_kill_switch(self) -> None:
        clock = FixedClock(f.NOW)
        ks = KillSwitch(clock, id_factory=f.sequential_ids)
        losing = f.bot_state(equity="9800", day_start_equity="10000", peak_equity="10000")
        decision = evaluate(bot_state=losing)
        ks.apply_triggers(decision.kill_switch_triggers, bot_id=decision.bot_id)

        clock.advance(timedelta(hours=2))
        recovered = f.bot_state(
            equity="9950",
            day_start_equity="10000",
            peak_equity="10000",
            paused=ks.is_bot_paused("trend-btc-01"),
        )
        assert failed(
            evaluate(
                engine=f.engine(now=clock.now()),
                bot_state=recovered,
                market=f.market(ts=clock.now()),
            )
        ) == {"kill_switch"}

        clock.set(datetime(2026, 12, 22, 0, 0, 1, tzinfo=UTC))
        assert not ks.is_bot_paused("trend-btc-01")

    def test_account_mismatch_is_rejected(self) -> None:
        decision = evaluate(account=f.account(account_id="other-account"))
        assert failed(decision) == {"consistency"}

    def test_stale_data_still_reports_account_drawdown(self) -> None:
        account = f.account(equity="8000", day_start_equity="8000", peak_equity="10000")
        decision = evaluate(account=account, market=f.market(ts=f.NOW - timedelta(seconds=30)))
        assert failed(decision) == {"data_freshness", "account_drawdown"}
        assert decision.kill_switch_triggers[0].level is KillSwitchLevel.FLATTEN

    def test_stale_data_still_reports_daily_losses(self) -> None:
        account = f.account(equity="9600", day_start_equity="10000", peak_equity="10000")
        state = f.bot_state(equity="9700", day_start_equity="10000", peak_equity="10000")
        stale = f.market(ts=f.NOW - timedelta(seconds=30))
        decision = evaluate(account=account, bot_state=state, market=stale)
        assert failed(decision) == {"data_freshness", "bot_daily_loss", "account_daily_loss"}
        assert {t.level for t in decision.kill_switch_triggers} == {
            KillSwitchLevel.PAUSE_BOT,
            KillSwitchLevel.PAUSE_ACCOUNT,
        }
        assert all(t.expires_at is not None for t in decision.kill_switch_triggers)

    def test_mismatched_account_state_does_not_trigger_kill_switch(self) -> None:
        account = f.account(account_id="other", equity="5000", peak_equity="10000")
        decision = evaluate(account=account)
        assert "consistency" in failed(decision)
        assert decision.kill_switch_triggers == ()

    def test_monitor_reports_losses_without_an_intent(self) -> None:
        triggers = f.engine().monitor(
            bot=f.bot(),
            account=f.account("8400", peak_equity="10000", day_start_equity="8400"),
            bot_state=f.bot_state("8900", peak_equity="10000", day_start_equity="8900"),
        )
        assert [(t.level, t.scope, t.reason) for t in triggers] == [
            (KillSwitchLevel.PAUSE_BOT, "bot", "obsunięcie bota"),
            (KillSwitchLevel.FLATTEN, "account", "obsunięcie konta"),
        ]

    def test_monitor_reports_a_lasting_mismatch_with_the_exchange(self) -> None:
        def check(seconds: int) -> list[str]:
            since = f.NOW - timedelta(seconds=seconds)
            account = f.account(reconciliation_mismatch_since=since)
            found = f.engine().monitor(bot=f.bot(), account=account, bot_state=f.bot_state())
            return [t.reason for t in found]

        assert check(5) == []
        assert check(3600) == ["rekonsyliacja"]

    def test_daily_pause_ends_at_the_midnight_after_the_evaluated_moment(self) -> None:
        class TickingClock:
            """Każdy odczyt jest późniejszy; drugi wypada już po północy."""

            def __init__(self) -> None:
                self._next = datetime(2026, 12, 21, 23, 59, 59, tzinfo=UTC)

            def now(self) -> datetime:
                current, self._next = self._next, self._next + timedelta(seconds=2)
                return current

        engine = RiskEngine(f.policy(), TickingClock())
        market = f.market(ts=datetime(2026, 12, 21, 23, 59, 59, tzinfo=UTC))
        losing = f.bot_state(equity="9700", day_start_equity="10000", peak_equity="10000")
        decision = evaluate(engine=engine, market=market, bot_state=losing)
        (trigger,) = decision.kill_switch_triggers
        assert trigger.expires_at == datetime(2026, 12, 22, tzinfo=UTC)

    def test_monitor_is_silent_within_limits(self) -> None:
        healthy = {"bot": f.bot(), "account": f.account(), "bot_state": f.bot_state()}
        assert f.engine().monitor(**healthy) == ()  # type: ignore[arg-type]

    def test_monitor_rejects_state_of_another_bot(self) -> None:
        with pytest.raises(ConfigurationError, match="nie należy"):
            f.engine().monitor(
                bot=f.bot(), account=f.account(), bot_state=f.bot_state(bot_id="inny-bot")
            )

    def test_bot_drawdown_pauses_bot(self) -> None:
        state = f.bot_state(equity="9000", day_start_equity="9000", peak_equity="10000")
        decision = evaluate(bot_state=state)
        assert failed(decision) == {"bot_drawdown"}
        assert decision.kill_switch_triggers[0].level is KillSwitchLevel.PAUSE_BOT

    def test_account_drawdown_flattens(self) -> None:
        account = f.account(equity="8500", day_start_equity="8500", peak_equity="10000")
        decision = evaluate(account=account)
        assert failed(decision) == {"account_drawdown"}
        assert decision.kill_switch_triggers[0].level is KillSwitchLevel.FLATTEN

    @pytest.mark.parametrize("lifecycle", [Lifecycle.DRAFT, Lifecycle.PAUSED, Lifecycle.RETIRED])
    def test_lifecycle_must_allow_trading(self, lifecycle: Lifecycle) -> None:
        assert failed(evaluate(bot=f.bot(lifecycle=lifecycle))) == {"lifecycle"}

    def test_alert_only_mode(self) -> None:
        assert failed(evaluate(bot=f.bot(mode="L0"))) == {"mode"}

    def test_halted_instrument(self) -> None:
        decision = evaluate(instrument=f.instrument(status="halted"))
        assert failed(decision) == {"instrument_status"}

    def test_opposite_position_must_be_closed_first(self) -> None:
        account = f.account(
            positions=[{"instrument_id": f.BTC, "quantity": "-0.01", "mark_price": "100005"}]
        )
        assert "no_opposite_position" in failed(evaluate(account=account))

    def test_self_trade_prevention(self) -> None:
        account = f.account(
            open_orders=[
                {
                    "bot_id": "mean-rev-01",
                    "instrument_id": f.BTC,
                    "side": "sell",
                    "price": "100005",
                    "quantity": "0.01",
                }
            ]
        )
        decision = evaluate(account=account)
        assert failed(decision) == {"self_trade_prevention"}
        assert "mean-rev-01" in decision.reasons[0]

    def test_bot_config_looser_than_policy(self) -> None:
        loose = f.bot(
            risk={
                "risk_per_trade_pct": "1.5",
                "daily_loss_limit_pct": "2",
                "max_drawdown_pct": "10",
                "max_effective_leverage": "2",
                "max_orders_per_minute": 10,
            }
        )
        decision = evaluate(bot=loose)
        assert failed(decision) == {"bot_within_policy"}

    def test_instrument_outside_bot_list(self) -> None:
        bot = f.bot(instruments=["ETHUSD"])
        assert failed(evaluate(bot=bot)) == {"instrument_allowed"}

    def test_inconsistent_inputs(self) -> None:
        decision = evaluate(bot_state=f.bot_state(bot_id="someone-else"))
        assert "consistency" in failed(decision)

    def test_all_failures_reported_together(self) -> None:
        decision = evaluate(
            bot=f.bot(lifecycle=Lifecycle.DRAFT),
            instrument=f.instrument(status="halted"),
        )
        assert failed(decision) == {"lifecycle", "instrument_status"}
        assert len(decision.reasons) == 2


class TestClose:
    long_position = ({"instrument_id": f.BTC, "quantity": "0.03", "mark_price": "100005"},)

    def test_closes_whole_position_at_band_edge(self) -> None:
        decision = evaluate(f.close_intent(), account=f.account(positions=list(self.long_position)))
        assert decision.outcome is RiskOutcome.ACCEPTED
        assert decision.side is OrderSide.SELL
        assert decision.reduce_only
        assert decision.quantity == Decimal("0.03")
        mid = Decimal("100005")
        assert decision.limit_price is not None
        assert mid * Decimal("0.99") <= decision.limit_price < mid

    def test_partial_close_capped_at_position(self) -> None:
        account = f.account(positions=list(self.long_position))
        assert evaluate(f.close_intent(quantity="0.01"), account=account).quantity == Decimal(
            "0.01"
        )
        assert evaluate(f.close_intent(quantity="5"), account=account).quantity == Decimal("0.03")

    @pytest.mark.parametrize("direction", [Direction.LONG, Direction.SHORT])
    def test_close_never_rounds_the_position_up(self, direction: Direction) -> None:
        # 29 cyfr: abs() w domyślnym kontekście Decimal dałoby równo 1.
        size = "0.99999999999999999999999999999"
        quantity = size if direction is Direction.LONG else f"-{size}"
        account = f.account(
            positions=[{"instrument_id": f.BTC, "quantity": quantity, "mark_price": "100005"}]
        )
        decision = evaluate(
            f.close_intent(direction=direction),
            account=account,
            instrument=f.instrument(size_increment="0.05", min_quantity="0.05"),
        )
        assert decision.quantity == Decimal("0.95")

    def test_close_allowed_under_kill_switch_and_losses(self) -> None:
        account = f.account(
            equity="8000",
            day_start_equity="10000",
            peak_equity="10000",
            kill_level=KillSwitchLevel.FLATTEN,
            positions=list(self.long_position),
        )
        state = f.bot_state(paused=True, equity="5000", peak_equity="10000")
        decision = evaluate(
            f.close_intent(),
            bot=f.bot(lifecycle=Lifecycle.PAUSED),
            account=account,
            bot_state=state,
        )
        assert decision.approved

    def test_close_allowed_when_bot_config_is_looser_than_policy(self) -> None:
        engine = f.engine(f.policy(max_effective_leverage="1.5"))
        decision = evaluate(
            f.close_intent(),
            engine=engine,
            account=f.account(positions=list(self.long_position)),
        )
        assert decision.approved
        assert "bot_within_policy" not in {c.name for c in decision.checks}

    def test_close_without_position(self) -> None:
        decision = evaluate(f.close_intent())
        assert "position_exists" in failed(decision)

    def test_close_wrong_direction(self) -> None:
        decision = evaluate(
            f.close_intent(direction=Direction.SHORT),
            account=f.account(positions=list(self.long_position)),
        )
        assert "position_exists" in failed(decision)

    def test_close_still_requires_fresh_data(self) -> None:
        decision = evaluate(
            f.close_intent(),
            account=f.account(positions=list(self.long_position)),
            market=f.market(ts=f.NOW - timedelta(seconds=10)),
        )
        assert failed(decision) == {"data_freshness"}

    def test_close_short_buys_back(self) -> None:
        account = f.account(
            positions=[{"instrument_id": f.BTC, "quantity": "-0.02", "mark_price": "100005"}]
        )
        decision = evaluate(f.close_intent(direction=Direction.SHORT), account=account)
        assert decision.side is OrderSide.BUY
        assert decision.limit_price is not None
        assert decision.limit_price <= Decimal("100005") * Decimal("1.01")


class TestMaxQuantity:
    def test_never_exceeds_budget(self) -> None:
        inst = f.instrument()
        assert max_quantity(Decimal(50), Decimal("2802.04"), inst) == Decimal("0.01784")
        assert max_quantity(Decimal(0), Decimal(1), inst) == 0
        assert max_quantity(Decimal(10), Decimal(0), inst) == 0
        assert max_quantity(Decimal(-5), Decimal(1), inst) == 0
