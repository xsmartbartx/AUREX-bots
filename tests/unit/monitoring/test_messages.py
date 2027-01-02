"""Wiadomości z prawdziwych dzienników bota i strażnika."""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path

import pytest

from aurex_bots.core import Initiator, KillSwitchLevel
from aurex_bots.monitoring import Note, Urgency, bot_messages, watchdog_messages
from tests.unit.paper.helpers import CLOSE, OPEN, Rig
from tests.unit.paper.test_watchdog import Pair

CRITICAL = Urgency.CRITICAL


@pytest.fixture
def pair(tmp_path: Path) -> Iterator[Pair]:
    pair = Pair(tmp_path)
    yield pair
    pair.guard.close()
    pair.rig.session.close()


def bot_notes(rig: Rig) -> list[Note]:
    ledger = rig.session.ledger
    describe = bot_messages(ledger, base="BTC", currency="USD")
    return [note for event in ledger.events() if (note := describe(event)) is not None]


def watchdog_notes(pair: Pair) -> list[Note]:
    describe = watchdog_messages("USD")
    events = pair.guard.ledger.events()
    return [note for event in events if (note := describe(event)) is not None]


def test_a_trading_day_in_messages(pair: Pair) -> None:
    rig = pair.rig
    rig.tick()
    rig.day(OPEN)
    rig.day(CLOSE)
    notes = bot_notes(rig)
    assert notes[0].text == "Bot uruchomiony (time_series_momentum 0.1.0)"
    buy, sell = (n for n in notes if "opłata" in n.text)
    assert buy.text.startswith("Kupno (wejście): 0.")
    assert " BTC po 100 0" in buy.text
    assert sell.text.startswith("Sprzedaż (wyjście): 0.")
    assert buy.urgency is Urgency.NORMAL
    results = [n for n in notes if n.text.startswith("Wynik")]
    assert [n.urgency for n in results] == [Urgency.QUIET] * len(results)
    assert results[0].text == (
        "Wynik 01.01: 0.00 USD, opłaty 0.00 USD. Kapitał 10 000.00 USD, pozycja 0 BTC"
    )
    assert results[1].text.startswith("Wynik 02.01: -")


def test_stop_loss_is_reported_as_one_message_per_order(pair: Pair) -> None:
    pair.open_position()
    pair.run(5, 89_000)
    assert pair.rig.position == 0
    stops = [n.text for n in bot_notes(pair.rig) if "(stop-loss)" in n.text]
    assert len(stops) == 1
    assert stops[0].startswith("Sprzedaż (stop-loss): 0.")


def test_only_unexpected_account_blocks_ring_the_phone(pair: Pair) -> None:
    pair.run(1)
    kill_switch = pair.rig.session.host.kill_switch
    bot = pair.rig.session._bot_id
    kill_switch.pause_bot(bot, trigger="limit dzienny", initiator=Initiator.RISK_ENGINE)
    kill_switch.engage_account(
        KillSwitchLevel.PAUSE_ACCOUNT, trigger="strata konta", initiator=Initiator.RISK_ENGINE
    )
    kill_switch.engage_account(
        KillSwitchLevel.FLATTEN, trigger="mój przycisk", initiator=Initiator.USER_CONSOLE
    )
    blocks = [n for n in bot_notes(pair.rig) if n.text.startswith("BLOKADA")]
    assert [n.urgency for n in blocks] == [Urgency.NORMAL, CRITICAL, Urgency.NORMAL]
    assert blocks[1].text == "BLOKADA, konto wstrzymane. Powód: strata konta"
    assert blocks[2].text == "BLOKADA, zamykam pozycję i blokuję konto. Powód: mój przycisk"


def test_dead_bot_rings_once_even_after_it_returns(pair: Pair) -> None:
    pair.open_position()
    pair.kill_bot()
    pair.run(1000)
    pair.revive_bot()
    pair.run(5)
    critical = [n.text for n in watchdog_notes(pair) if n.urgency is CRITICAL]
    assert critical == [
        "BLOKADA, konto wstrzymane. Powód: brak pulsu bota",
        "BLOKADA, zamykam pozycję i blokuję konto. Powód: bot nie wrócił, a pozycja jest otwarta",
    ]
    assert not [n for n in bot_notes(pair.rig) if n.urgency is CRITICAL]
    texts = [n.text for n in watchdog_notes(pair)]
    assert "Brak pulsu bota" in texts
    assert "Koniec: brak pulsu bota" in texts
    assert "Pozycja zamknięta" in texts
    sold = [n.text for n in bot_notes(pair.rig) if "(strażnik)" in n.text]
    assert len(sold) == 1
    assert sold[0].startswith("Sprzedaż (strażnik): 0.")
    assert any(t.startswith("Strażnik działa. Kapitał konta 10 000.00 USD") for t in texts)


def test_owner_command_is_not_repeated_by_the_watchdog(pair: Pair) -> None:
    pair.run(1)
    pair.guard.watchdog.kill_switch.engage_account(
        KillSwitchLevel.PAUSE_ACCOUNT, trigger="ja", initiator=Initiator.USER_CONSOLE
    )
    assert not [n for n in watchdog_notes(pair) if "BLOKADA" in n.text]


def test_mismatch_and_rejection(pair: Pair) -> None:
    journal = pair.rig.session.journal
    journal.record_mismatch(["giełda ma 0.1, zapis 0.2"])
    journal.record_mismatch([])
    pair.rig.session.stop("aktualizacja")
    texts = [n.text for n in bot_notes(pair.rig)]
    assert texts[-3:] == [
        "Zapis bota nie zgadza się z giełdą: giełda ma 0.1, zapis 0.2",
        "Zapis bota znów zgadza się z giełdą",
        "Bot zatrzymany: aktualizacja",
    ]


def test_rejected_order_gives_the_reason(pair: Pair) -> None:
    rig = pair.rig
    rig.tick()
    rig.day(OPEN)
    tracked = rig.session.orders.orders()[0]
    order = tracked.order.model_copy(update={"client_order_id": "inne"})
    rig.session.journal.record_order(
        order,
        purpose="entry",
        status=tracked.status.REJECTED,
        filled=Decimal(0),
        reason="za mało środków",
    )
    assert bot_notes(rig)[-1].text == "Odrzucone zlecenie (wejście): za mało środków"


def test_sale_in_parts_is_one_message(pair: Pair) -> None:
    pair.open_position()
    pair.kill_bot()
    pair.rig.size = Decimal("0.001")  # rynek przyjmuje sprzedaż po kawałku
    pair.run(1000)
    pair.revive_bot()
    pair.run(5)
    fills = [i.fill for i in pair.rig.session.journal.fills() if i.purpose == "emergency"]
    assert len(fills) > 1
    sold = [n.text for n in bot_notes(pair.rig) if "(strażnik)" in n.text]
    assert len(sold) == 1
    total = sum(f.quantity for f in fills)
    assert f": {total.normalize():f} BTC po" in sold[0]  # type: ignore[union-attr]
