"""Dziennik z dwoma dniami pracy bota: kwoty dobrane tak, żeby wynik dało się policzyć w głowie."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from aurex_bots.core import (
    Fill,
    FixedClock,
    Initiator,
    KillSwitchLevel,
    Order,
    OrderSide,
    OrderStatus,
)
from aurex_bots.ledger import BotLedger, Ledger
from aurex_bots.risk import KillSwitch
from tests import factories as f

DAY = datetime(2025, 12, 31, tzinfo=UTC)
NEXT = DAY + timedelta(days=1)
BOT = "trend-btc-01"


def fill(
    fill_id: str, side: OrderSide, quantity: str, price: str, *, fee: str, at: datetime
) -> Fill:
    return Fill(
        fill_id=fill_id,
        client_order_id=f"o-{fill_id}",
        instrument_id=f.BTC,
        side=side,
        price=Decimal(price),
        quantity=Decimal(quantity),
        fee=Decimal(fee),
        fee_currency="USD",
        exchange_ts=at,
        received_ts=at + timedelta(seconds=1),
    )


def write_two_days(path: Path) -> None:
    """31.12: wejście 0,2 BTC, odmowa, odrzucony stop. 1.01: połowa sprzedana, blokada."""
    clock = FixedClock(DAY)
    with Ledger(path, clock) as ledger:
        journal = BotLedger(ledger, BOT, clock)
        journal.record_started(f.bot(), policy_version="test-1")
        journal.save_baseline(DAY, Decimal(100_000), Decimal(100_000))

        engine = f.engine(now=DAY)
        for stop in ("98000", "120000"):  # drugi stop jest po złej stronie ceny
            intent = f.open_intent(stop_loss=stop, created_at=DAY)
            decision = engine.evaluate(
                intent,
                bot=f.bot(),
                instrument=f.instrument(),
                market=f.market(ts=DAY),
                account=f.account(),
                bot_state=f.bot_state(),
            )
            journal.record_decision(decision, intent=intent, forced=False)
            if decision.approved:
                order = Order.from_decision(decision, created_at=DAY, requires_approval=False)
        for status, reason in (
            (OrderStatus.SUBMITTED, ""),
            (OrderStatus.REJECTED, "za mały nominał"),
        ):
            for _ in range(2):  # ponowny zapis tego samego etapu nic nie zmienia
                journal.record_order(
                    order, purpose="stop", status=status, filled=Decimal(0), reason=reason
                )
        # 23:59:59 według giełdy, choć do nas dotarło już po północy.
        late = NEXT - timedelta(seconds=1)
        bought = fill("f1", OrderSide.BUY, "0.2", "100000", fee="80", at=late)
        journal.record_fill(bought, purpose="entry")

        clock.set(NEXT)
        journal.save_baseline(NEXT, Decimal(101_920), Decimal(101_920))
        at = NEXT + timedelta(hours=10)
        sold = fill("f2", OrderSide.SELL, "0.1", "110000", fee="44", at=at)
        journal.record_fill(sold, purpose="exit")
        clock.set(at)
        KillSwitch(clock, f.sequential_ids, journal.record_kill_switch).engage_account(
            KillSwitchLevel.PAUSE_ACCOUNT,
            initiator=Initiator.WATCHDOG,
            trigger="strata",
            expires_at=at + timedelta(hours=24),
        )
        journal.record_mismatch(["giełda ma 0.1, zapis 0.2"])
        journal.record_mismatch([])
        journal.record_started(f.bot(), policy_version="test-1")
        journal.record_started(f.bot(), policy_version="test-1")
