from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from pydantic import ValidationError

from aurex_bots.core import (
    Account,
    Direction,
    IntentAction,
    KillSwitchEvent,
    Order,
    OrderSide,
    OrderStatus,
    Position,
    RiskDecision,
    RiskOutcome,
    Signal,
)
from tests import factories as f


class TestInstrument:
    def test_rounding_helpers(self) -> None:
        inst = f.instrument()
        assert inst.floor_quantity(Decimal("0.123456")) == Decimal("0.12345")
        assert inst.round_price(Decimal("100.04"), up=True) == Decimal("100.1")
        assert inst.round_price(Decimal("100.04"), up=False) == Decimal("100.0")
        assert inst.notional(Decimal("-0.5"), Decimal(100)) == Decimal(50)

    def test_id_must_match_symbol_and_venue(self) -> None:
        with pytest.raises(ValidationError, match="instrument_id"):
            f.instrument(instrument_id="ETHUSD.KRAKEN")

    def test_min_quantity_must_fit_step(self) -> None:
        with pytest.raises(ValidationError, match="min_quantity"):
            f.instrument(min_quantity="0.000015")

    def test_fee_given_as_fraction(self) -> None:
        with pytest.raises(ValidationError, match="ułamek"):
            f.instrument(taker_fee_rate="0.26")

    def test_floats_rejected(self) -> None:
        with pytest.raises(ValidationError, match="float"):
            f.instrument(price_increment=0.1)

    def test_models_are_immutable(self) -> None:
        inst = f.instrument()
        with pytest.raises(ValidationError):
            inst.symbol = "ETHUSD"  # type: ignore[misc]


class TestAccountAndBot:
    def test_account_stores_only_vault_reference(self) -> None:
        account = Account(
            account_id="sub-trend-01",
            venue="KRAKEN",
            vault_key_ref="vault://exchange/kraken/sub-trend-01",
            allocated_capital=Decimal(1000),
            currency="USD",
        )
        assert account.is_paper
        with pytest.raises(ValidationError):
            Account(
                account_id="sub-trend-01",
                venue="KRAKEN",
                vault_key_ref="sk-live-abc123",
                allocated_capital=Decimal(1000),
                currency="USD",
            )

    def test_bot_instrument_ids(self) -> None:
        assert f.bot().instrument_ids == (f.BTC, f.ETH)

    def test_bot_rejects_duplicate_instruments(self) -> None:
        with pytest.raises(ValidationError, match="powtarzać"):
            f.bot(instruments=["BTCUSD", "BTCUSD"])

    def test_bot_rejects_untrusted_signal_sources(self) -> None:
        with pytest.raises(ValidationError, match="źródeł"):
            f.bot(signals={"sources": ["x"], "min_source_status": "quarantine"})

    def test_bot_model_refs_are_read_only(self) -> None:
        bot = f.bot(models={"regime": "regime-v1@champion"})
        with pytest.raises(TypeError):
            bot.models["regime"] = "other"  # type: ignore[index]
        assert bot.model_dump()["models"] == {"regime": "regime-v1@champion"}

    @pytest.mark.parametrize(
        "version", ["1.2.3", "1.2.3-rc.1", "1.2.3+build.1", "1.2.3-rc.1+build.1"]
    )
    def test_semver_variants(self, version: str) -> None:
        assert f.bot(strategy_version=version).strategy_version == version

    def test_bot_requires_instruments(self) -> None:
        with pytest.raises(ValidationError):
            f.bot(instruments=[])


class TestSignal:
    def _signal(self, **overrides: object) -> Signal:
        data: dict[str, object] = {
            "signal_id": "sig-2026-12-21-000123",
            "source_id": "tradingview-trend-btc",
            "received_at": "2026-12-21T09:15:02.481Z",
            "source_claimed_at": "2026-12-21T09:15:00Z",
            "instrument_id": f.BTC,
            "direction": "long",
            "entry": {"type": "limit", "price": "100000.0"},
            "stop_loss": "98000.0",
            "targets": ["104000.0"],
            "horizon": "PT48H",
            "confidence": None,
            "content_hash": Signal.hash_content(b"BUY BTC 100000 SL 98000"),
            "parse_status": "valid",
        }
        data.update(overrides)
        return Signal.model_validate(data)

    def test_parses_common_format(self) -> None:
        signal = self._signal()
        assert signal.horizon == timedelta(hours=48)
        assert signal.received_at.tzinfo is UTC
        assert signal.content_hash.startswith("sha256:")

    def test_limit_entry_requires_price(self) -> None:
        with pytest.raises(ValidationError, match="ceny"):
            self._signal(entry={"type": "limit"})

    def test_rejects_naive_timestamps(self) -> None:
        with pytest.raises(ValidationError):
            self._signal(received_at="2026-12-21T09:15:02")

    def test_rejects_malformed_hash(self) -> None:
        with pytest.raises(ValidationError):
            self._signal(content_hash="sha256:9f2c...")


class TestPositionIntent:
    def test_open_requires_stop_loss(self) -> None:
        with pytest.raises(ValidationError, match="stop-lossa"):
            f.open_intent(stop_loss=None)

    def test_open_must_not_set_quantity(self) -> None:
        with pytest.raises(ValidationError, match="silnik ryzyka"):
            f.open_intent(quantity="1")

    @pytest.mark.parametrize(
        ("direction", "entry", "stop", "tp", "match"),
        [
            (Direction.LONG, "100", "101", None, "Stop-loss"),
            (Direction.SHORT, "100", "99", None, "Stop-loss"),
            (Direction.LONG, "100", "99", "99.5", "Take-profit"),
            (Direction.SHORT, "100", "101", "100.5", "Take-profit"),
        ],
    )
    def test_levels_on_correct_side(
        self, direction: Direction, entry: str, stop: str, tp: str | None, match: str
    ) -> None:
        with pytest.raises(ValidationError, match=match):
            f.open_intent(direction=direction, entry_price=entry, stop_loss=stop, take_profit=tp)

    @pytest.mark.parametrize(
        ("action", "direction", "side"),
        [
            (IntentAction.OPEN, Direction.LONG, OrderSide.BUY),
            (IntentAction.OPEN, Direction.SHORT, OrderSide.SELL),
            (IntentAction.CLOSE, Direction.LONG, OrderSide.SELL),
            (IntentAction.CLOSE, Direction.SHORT, OrderSide.BUY),
        ],
    )
    def test_order_side(self, action: IntentAction, direction: Direction, side: OrderSide) -> None:
        stop = "98000" if direction is Direction.LONG else "102000"
        intent = (
            f.open_intent(direction=direction, stop_loss=stop)
            if action is IntentAction.OPEN
            else f.close_intent(direction=direction)
        )
        assert intent.order_side is side

    @pytest.mark.parametrize("field", ["entry_price", "take_profit"])
    def test_close_has_no_price_levels(self, field: str) -> None:
        with pytest.raises(ValidationError, match="zamknięcia"):
            f.close_intent(**{field: "100500"})

    def test_confidence_bounded(self) -> None:
        with pytest.raises(ValidationError):
            f.open_intent(confidence="1.5")


class TestRiskDecisionAndOrder:
    def _decision(self, **overrides: object) -> RiskDecision:
        data: dict[str, object] = {
            "decision_id": "dec-1",
            "intent_id": "int-1",
            "bot_id": "trend-btc-01",
            "instrument_id": f.BTC,
            "outcome": RiskOutcome.ACCEPTED,
            "side": OrderSide.BUY,
            "quantity": "0.01",
            "limit_price": "100000",
            "stop_loss": "98000",
            "policy_version": "1",
            "decided_at": f.NOW,
        }
        data.update(overrides)
        return RiskDecision.model_validate(data)

    def test_rejection_needs_reason_and_zero_quantity(self) -> None:
        with pytest.raises(ValidationError, match="powodu"):
            self._decision(outcome=RiskOutcome.REJECTED, quantity="0")
        with pytest.raises(ValidationError, match="ilości"):
            self._decision(outcome=RiskOutcome.REJECTED, reasons=["x"])

    def test_acceptance_needs_price_and_side(self) -> None:
        with pytest.raises(ValidationError, match="ceny"):
            self._decision(limit_price=None)

    def test_order_from_decision_is_idempotent(self) -> None:
        decision = self._decision()
        first = Order.from_decision(decision, created_at=f.NOW, requires_approval=True)
        second = Order.from_decision(decision, created_at=f.NOW, requires_approval=False)
        assert first.client_order_id == second.client_order_id
        assert first.status is OrderStatus.PENDING_APPROVAL
        assert second.status is OrderStatus.SUBMITTED
        assert first.quantity == Decimal("0.01")
        assert first.protective_stop == Decimal(98000)
        assert first.stop_price is None

    def test_opening_order_requires_protective_stop(self) -> None:
        decision = self._decision(stop_loss=None)
        with pytest.raises(ValidationError, match="ochronnego"):
            Order.from_decision(decision, created_at=f.NOW, requires_approval=True)

    def test_order_requires_approved_decision(self) -> None:
        rejected = self._decision(outcome=RiskOutcome.REJECTED, quantity="0", reasons=["x"])
        with pytest.raises(ValueError, match="zaakceptowanej"):
            Order.from_decision(rejected, created_at=f.NOW, requires_approval=True)


class TestPositionAndEvents:
    def test_position_direction_and_pnl(self) -> None:
        short = Position(
            account_id="a",
            instrument_id=f.BTC,
            quantity=Decimal("-0.5"),
            avg_price=Decimal(100),
            mark_price=Decimal(90),
        )
        assert short.direction is Direction.SHORT
        assert short.unrealized_pnl() == Decimal(5)
        flat = short.model_copy(update={"quantity": Decimal(0)})
        assert flat.direction is None
        assert flat.unrealized_pnl() == 0

    def test_kill_switch_event_scope(self) -> None:
        warsaw = timezone(timedelta(hours=1))
        with pytest.raises(ValidationError, match="bot_id"):
            KillSwitchEvent.model_validate(
                {
                    "event_id": "ks-1",
                    "scope": "bot",
                    "previous_level": 0,
                    "level": 1,
                    "trigger": "manual",
                    "initiator": "user_console",
                    "occurred_at": datetime(2026, 12, 21, 13, tzinfo=warsaw),
                }
            )
