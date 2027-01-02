"""Testy własności silnika ryzyka (Hypothesis).

Sprawdzają niezmienniki z ``docs/risk-policy.md`` dla losowych stanów konta, rynku
i limitów, a także dla losowych sekwencji intencji: żadna sekwencja nie wyprowadza
konta poza limity ekspozycji i dźwigni.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from aurex_bots.core import BotConfig, Direction, IntentAction, KillSwitchLevel, RiskOutcome
from aurex_bots.core.money import HUNDRED, ZERO, is_multiple_of, pct_of
from aurex_bots.risk import AccountRiskState, PositionState, RiskPolicy
from tests import factories as f

pytestmark = pytest.mark.property

SETTINGS = settings(max_examples=300, deadline=None, suppress_health_check=[HealthCheck.too_slow])


def decimals(lo: str, hi: str, places: int) -> st.SearchStrategy[Decimal]:
    return st.decimals(min_value=Decimal(lo), max_value=Decimal(hi), places=places)


@st.composite
def scenarios(draw: st.DrawFn) -> dict[str, object]:
    equity = draw(decimals("1000", "1000000", 2))
    mid = draw(decimals("1", "200000", 1))
    spread_bps = draw(decimals("0", "40", 1))
    half_spread = (mid * spread_bps / Decimal(20000)).quantize(Decimal("0.1"))
    bid, ask = mid - half_spread, mid + half_spread
    if bid <= ZERO:
        bid = Decimal("0.1")
    direction = draw(st.sampled_from([Direction.LONG, Direction.SHORT]))
    stop_pct = draw(decimals("0.2", "20", 2))
    sign = 1 if direction is Direction.LONG else -1
    stop = (mid * (1 - sign * stop_pct / HUNDRED)).quantize(Decimal("0.1"))
    if stop <= ZERO:
        stop = Decimal("0.1")

    existing_fraction = draw(decimals("0", "0.2", 3))
    existing_qty = (equity * existing_fraction / mid).quantize(Decimal("0.00001"))
    other_notional = draw(decimals("0", "0.6", 2)) * equity
    grouped = draw(st.booleans())

    limits = {
        "max_instrument_exposure_pct": str(draw(decimals("5", "50", 1))),
        "max_effective_leverage": str(draw(decimals("0.5", "5", 1))),
        "max_order_notional": str(draw(decimals("10", "1000000", 0))),
        "price_band_pct": str(draw(decimals("0.1", "3", 1))),
    }
    return {
        "equity": equity,
        "bid": bid,
        "ask": ask,
        "direction": direction,
        "stop": stop,
        "confidence": draw(decimals("0", "1", 2)),
        "existing_qty": sign * existing_qty,
        "other_notional": other_notional,
        "grouped": grouped,
        "limits": limits,
        "fee": draw(st.sampled_from(["0", "0.0016", "0.0040"])),
    }


def bot_for(policy: RiskPolicy) -> BotConfig:
    """Bot z limitami równymi polityce, żeby testować pułapy polityki, a nie bota."""
    return f.bot(
        risk={
            "risk_per_trade_pct": "0.5",
            "daily_loss_limit_pct": "2",
            "max_drawdown_pct": "10",
            "max_effective_leverage": str(policy.limits.max_effective_leverage),
            "max_orders_per_minute": 10,
        }
    )


def build(s: dict[str, object]) -> tuple[RiskPolicy, AccountRiskState, object]:
    groups = {"majors": [f.BTC, f.ETH]} if s["grouped"] else None
    policy = f.policy(groups=groups, **s["limits"])  # type: ignore[arg-type]
    mid = (s["bid"] + s["ask"]) / 2  # type: ignore[operator]
    positions = []
    if s["existing_qty"] != ZERO:
        positions.append({"instrument_id": f.BTC, "quantity": s["existing_qty"], "mark_price": mid})
    if s["other_notional"] > ZERO:  # type: ignore[operator]
        positions.append(
            {"instrument_id": f.ETH, "quantity": s["other_notional"] / 1000, "mark_price": "1000"}
        )
    account = f.account(equity=str(s["equity"]), positions=positions)
    market = f.market(bid=str(s["bid"]), ask=str(s["ask"]))
    return policy, account, market


@SETTINGS
@given(scenarios())
def test_accepted_open_respects_every_limit(s: dict[str, object]) -> None:
    policy, account, market = build(s)
    instrument = f.instrument(type="perpetual", taker_fee_rate=s["fee"])
    intent = f.open_intent(
        direction=s["direction"], stop_loss=str(s["stop"]), confidence=str(s["confidence"])
    )
    bot_state = f.bot_state(equity=str(s["equity"]))
    decision = f.engine(policy).evaluate(
        intent,
        bot=bot_for(policy),
        instrument=instrument,
        market=market,  # type: ignore[arg-type]
        account=account,
        bot_state=bot_state,
    )
    if not decision.approved:
        assert decision.quantity == ZERO
        assert decision.reasons
        return

    limits = policy.limits
    qty, price, stop = decision.quantity, decision.limit_price, decision.stop_loss
    assert price is not None
    assert stop is not None
    mid = market.mid  # type: ignore[attr-defined]
    ask = market.ask  # type: ignore[attr-defined]

    # Ryzyko do stop-lossa z prowizjami nie przekracza budżetu.
    fee = instrument.taker_fee_rate
    per_unit = abs(price - stop) + (price + stop) * fee
    budget = pct_of(bot_state.equity, Decimal("0.5")) * intent.confidence
    assert qty * per_unit <= budget

    # Stop po właściwej stronie, ilość zgodna z krokiem i minimum giełdy.
    assert (stop < price) if s["direction"] is Direction.LONG else (stop > price)
    assert is_multiple_of(qty, instrument.size_increment)
    assert qty >= instrument.min_quantity

    # Cena w paśmie.
    assert abs(price - mid) / mid * HUNDRED <= limits.price_band_pct

    # Ekspozycja, grupa, dźwignia i nominał po transakcji, wyceniane po ask.
    added = qty * max(price, ask)
    cap = pct_of(account.equity, limits.max_instrument_exposure_pct)
    assert account.exposure((f.BTC,)) + added <= cap
    assert account.exposure(policy.group_of(f.BTC)) + added <= cap
    assert account.gross_exposure + added <= limits.max_effective_leverage * account.equity
    assert added <= limits.max_order_notional


@SETTINGS
@given(scenarios(), st.integers(min_value=6, max_value=3600))
def test_stale_data_always_rejected(s: dict[str, object], age: int) -> None:
    policy, account, _ = build(s)
    market = f.market(bid=str(s["bid"]), ask=str(s["ask"]), ts=f.NOW - timedelta(seconds=age))
    for intent in (
        f.open_intent(direction=s["direction"], stop_loss=str(s["stop"])),
        f.close_intent(direction=s["direction"]),
    ):
        decision = f.engine(policy).evaluate(
            intent,
            bot=f.bot(),
            instrument=f.instrument(type="perpetual"),
            market=market,
            account=account,
            bot_state=f.bot_state(equity=str(s["equity"])),
        )
        assert decision.outcome is RiskOutcome.REJECTED


@SETTINGS
@given(scenarios(), st.sampled_from([KillSwitchLevel.PAUSE_ACCOUNT, KillSwitchLevel.FLATTEN]))
def test_account_kill_switch_blocks_every_open(
    s: dict[str, object], level: KillSwitchLevel
) -> None:
    policy, account, market = build(s)
    decision = f.engine(policy).evaluate(
        f.open_intent(direction=s["direction"], stop_loss=str(s["stop"])),
        bot=bot_for(policy),
        instrument=f.instrument(type="perpetual"),
        market=market,  # type: ignore[arg-type]
        account=account.model_copy(update={"kill_level": level}),
        bot_state=f.bot_state(equity=str(s["equity"])),
    )
    assert decision.outcome is RiskOutcome.REJECTED


step_strategy = st.tuples(
    st.sampled_from([f.BTC, f.ETH]),
    st.sampled_from([IntentAction.OPEN, IntentAction.CLOSE]),
    st.sampled_from([Direction.LONG, Direction.SHORT]),
    decimals("0.3", "10", 2),  # odległość stop-lossa w %
    decimals("0.1", "1", 2),  # pewność
)


@settings(max_examples=150, deadline=None)
@given(
    equity=decimals("1000", "500000", 0),
    grouped=st.booleans(),
    steps=st.lists(step_strategy, min_size=1, max_size=25),
)
def test_no_sequence_of_intents_breaks_exposure_limits(
    equity: Decimal,
    grouped: bool,
    steps: list[tuple[str, IntentAction, Direction, Decimal, Decimal]],
) -> None:
    """Symulacja: każda zaakceptowana intencja jest od razu wykonana po cenie granicznej."""
    groups = {"majors": [f.BTC, f.ETH]} if grouped else None
    policy = f.policy(groups=groups, max_order_notional="1000000")
    engine = f.engine(policy)
    # Perpetuale, bo na spocie każde otwarcie krótkiej pozycji odpada od razu.
    instruments = {
        f.BTC: f.instrument(type="perpetual"),
        f.ETH: f.eth_instrument(type="perpetual"),
    }
    markets = {
        f.BTC: f.market(bid="100000", ask="100010"),
        f.ETH: f.market(instrument_id=f.ETH, bid="4000", ask="4000.4"),
    }
    positions: dict[str, Decimal] = {f.BTC: ZERO, f.ETH: ZERO}
    limits = policy.limits
    cap = pct_of(equity, limits.max_instrument_exposure_pct)

    def account_state() -> AccountRiskState:
        return f.account(
            equity=str(equity),
            positions=[
                PositionState(
                    instrument_id=iid, quantity=qty, mark_price=markets[iid].ask
                ).model_dump()
                for iid, qty in positions.items()
                if qty != ZERO
            ],
        )

    for iid, action, direction, stop_pct, confidence in steps:
        mid = markets[iid].mid
        sign = 1 if direction is Direction.LONG else -1
        stop = str((mid * (1 - sign * stop_pct / HUNDRED)).quantize(Decimal("0.1")))
        intent = (
            f.open_intent(
                instrument_id=iid, direction=direction, stop_loss=stop, confidence=confidence
            )
            if action is IntentAction.OPEN
            else f.close_intent(instrument_id=iid, direction=direction)
        )
        decision = engine.evaluate(
            intent,
            bot=f.bot(),
            instrument=instruments[iid],
            market=markets[iid],
            account=account_state(),
            bot_state=f.bot_state(equity=str(equity)),
        )
        if decision.approved:
            delta = decision.quantity if decision.side.value == "buy" else -decision.quantity  # type: ignore[union-attr]
            before = positions[iid]
            positions[iid] = before + delta
            if decision.reduce_only:
                # Zamknięcie nigdy nie odwraca ani nie powiększa pozycji.
                assert abs(positions[iid]) < abs(before)
                assert positions[iid] * before >= ZERO

        state = account_state()
        assert state.gross_exposure <= limits.max_effective_leverage * equity
        for member in positions:
            assert state.exposure(policy.group_of(member)) <= cap
