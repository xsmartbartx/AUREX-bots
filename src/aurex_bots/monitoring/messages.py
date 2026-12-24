"""Zamienia zdarzenia z dziennika na krótkie wiadomości dla właściciela."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from enum import IntEnum

from aurex_bots.core import (
    Fill,
    Initiator,
    KillSwitchEvent,
    KillSwitchLevel,
    OrderSide,
    OrderStatus,
    Severity,
)
from aurex_bots.core.money import ZERO
from aurex_bots.ledger import EventKind, Ledger, LedgerEvent, build_daily_report, load_fills

_CENT = Decimal("0.01")
_LEVEL = {
    KillSwitchLevel.PAUSE_BOT: "bot wstrzymany",
    KillSwitchLevel.PAUSE_ACCOUNT: "konto wstrzymane",
    KillSwitchLevel.FLATTEN: "zamykam pozycję i blokuję konto",
}
_PURPOSE = {"entry": "wejście", "exit": "wyjście", "stop": "stop-loss"}


class Urgency(IntEnum):
    QUIET = 0  # bez dźwięku
    NORMAL = 1
    CRITICAL = 2  # także alarm na telefon


@dataclass(frozen=True, slots=True)
class Note:
    at: datetime
    text: str
    urgency: Urgency = Urgency.NORMAL


#: Opisuje zdarzenie albo zwraca ``None``, gdy właściciel nie musi o nim wiedzieć.
Describe = Callable[[LedgerEvent], Note | None]


def money(value: Decimal, currency: str, *, sign: bool = False) -> str:
    rounded = value.quantize(_CENT) + ZERO  # + 0 usuwa minus sprzed zera
    plus = "+" if sign and rounded > ZERO else ""
    return f"{plus}{rounded:,.2f} {currency}".replace(",", " ")


def bot_messages(ledger: Ledger, *, base: str | None, currency: str) -> Describe:
    """Wiadomości z dziennika bota. ``currency``: waluta konta.

    ``base``: waluta pozycji, a ``None`` dla portfela akcji, gdzie każda wiadomość podaje symbol.
    """

    def fills_of(bot_id: str, client_order_id: str) -> list[Fill]:
        fills = (item.fill for item in load_fills(ledger, bot_id))
        return [f for f in fills if f.client_order_id == client_order_id]

    def order(event: LedgerEvent) -> Note | None:
        body = event.body
        status, purpose = OrderStatus(body["status"]), body["purpose"]
        what = _PURPOSE.get(purpose, purpose)
        if status is OrderStatus.REJECTED:
            if base is None:
                what += f", {_symbol(body['order']['instrument_id'])}"
            return Note(event.occurred_at, f"Odrzucone zlecenie ({what}): {body['reason']}")
        ended = {OrderStatus.FILLED, OrderStatus.CANCELED, OrderStatus.EXPIRED}
        if status not in ended or Decimal(body["filled"]) == ZERO:
            return None
        fills = fills_of(event.bot_id, body["order"]["client_order_id"])
        if not fills:
            return None
        return Note(event.occurred_at, trade(fills, what))

    def trade(fills: Sequence[Fill], what: str) -> str:
        quantity = sum((f.quantity for f in fills), start=ZERO)
        value = sum((f.quantity * f.price for f in fills), start=ZERO)
        fees = sum((f.fee for f in fills), start=ZERO)
        side = "Kupno" if fills[0].side is OrderSide.BUY else "Sprzedaż"
        unit = base or f"szt. {_symbol(fills[0].instrument_id)}"
        return (
            f"{side} ({what}): {quantity.normalize():f} {unit} "
            f"po {money(value / quantity, currency)}, opłata {money(fees, currency)}"
        )

    def emergency(event: LedgerEvent) -> Note | None:
        """Sprzedaż strażnika: bot nie ma tego zlecenia, więc zna tylko wykonania."""
        if event.body["purpose"] != "emergency":
            return None
        last = Fill.model_validate(event.body["fill"])
        fills = fills_of(event.bot_id, last.client_order_id)
        # Sprzedaż w kilku częściach daje jedną wiadomość, przy ostatniej znanej części.
        if fills[-1].fill_id != last.fill_id:
            return None
        return Note(event.occurred_at, trade(fills, "strażnik"))

    def portfolio_day(event: LedgerEvent) -> Note | None:
        """Wynik portfela to zmiana kapitału; sumy sztuk różnych spółek nic nie znaczą."""
        before = event.occurred_at - timedelta(days=1)
        kind = EventKind.DAY_STARTED
        opening = next(
            iter(ledger.events(kind, bot_id=event.bot_id, since=before, until=event.occurred_at)),
            None,
        )
        if opening is None:
            return None
        closing = Decimal(event.body["equity"])
        change = closing - Decimal(opening.body["equity"])
        text = (
            f"Wynik {before:%d.%m}: {money(change, currency, sign=True)}. "
            f"Kapitał {money(closing, currency)}"
        )
        return Note(event.recorded_at, text, Urgency.QUIET)

    def day(event: LedgerEvent) -> Note | None:
        yesterday = event.occurred_at.date() - timedelta(days=1)
        report = build_daily_report(ledger, event.bot_id, yesterday, quote_currency=currency)
        if report.change is None or report.closing is None:
            return None
        text = (
            f"Wynik {yesterday:%d.%m}: {money(report.change, currency, sign=True)}, "
            f"opłaty {money(report.fees, currency)}. "
            f"Kapitał {money(report.closing, currency)}, "
            f"pozycja {report.total.quantity.normalize():f} {base}"
        )
        return Note(event.recorded_at, text, Urgency.QUIET)

    def started(event: LedgerEvent) -> Note:
        bot = event.body["bot"]
        text = f"Bot uruchomiony ({bot['strategy']} {bot['strategy_version']})"
        return Note(event.occurred_at, text, Urgency.QUIET)

    def mismatch(event: LedgerEvent) -> Note:
        problems = "; ".join(event.body["problems"])
        if problems:
            return Note(event.occurred_at, f"Zapis bota nie zgadza się z giełdą: {problems}")
        return Note(event.occurred_at, "Zapis bota znów zgadza się z giełdą", Urgency.QUIET)

    return _by_kind(
        {
            EventKind.BOT_STARTED: started,
            EventKind.BOT_STOPPED: lambda e: Note(
                e.occurred_at, f"Bot zatrzymany: {e.body['reason']}"
            ),
            EventKind.DAY_STARTED: portfolio_day if base is None else day,
            EventKind.ORDER: order,
            EventKind.FILL: emergency,
            EventKind.KILL_SWITCH: lambda e: _kill_switch(e, critical_from=Initiator.RISK_ENGINE),
            EventKind.MISMATCH: mismatch,
            EventKind.ALERT: _alert,
        }
    )


def watchdog_messages(currency: str) -> Describe:
    """Wiadomości z własnego dziennika strażnika. Cudze blokady zgłasza bot."""

    def kill_switch(event: LedgerEvent) -> Note | None:
        if event.body["initiator"] != Initiator.WATCHDOG.value:
            return None
        return _kill_switch(event, critical_from=Initiator.WATCHDOG)

    def day(event: LedgerEvent) -> Note:
        equity = money(Decimal(event.body["equity"]), currency)
        return Note(event.recorded_at, f"Strażnik działa. Kapitał konta {equity}", Urgency.QUIET)

    return _by_kind(
        {
            EventKind.ALERT: _alert,
            EventKind.KILL_SWITCH: kill_switch,
            EventKind.DAY_STARTED: day,
        }
    )


def _by_kind(handlers: Mapping[EventKind, Describe]) -> Describe:
    def describe(event: LedgerEvent) -> Note | None:
        handler = handlers.get(event.kind)
        return None if handler is None else handler(event)

    return describe


def _symbol(instrument_id: str) -> str:
    """``BRK/B.ALPACA`` → ``BRK/B``."""
    return instrument_id.rsplit(".", 1)[0]


def _alert(event: LedgerEvent) -> Note:
    quiet = event.body["severity"] == Severity.INFO.value
    message = event.body["message"]
    text = message[:1].upper() + message[1:]
    return Note(event.occurred_at, text, Urgency.QUIET if quiet else Urgency.NORMAL)


def _kill_switch(event: LedgerEvent, *, critical_from: Initiator) -> Note:
    """Na telefon idzie tylko blokada konta od wskazanego inicjatora, żeby nie alarmować dwa
    razy o tym samym ani o poleceniu, które właściciel wydał sam."""
    body = KillSwitchEvent.model_validate(event.body)
    if body.level is KillSwitchLevel.NONE:
        return Note(body.occurred_at, f"Blokada zdjęta: {body.trigger}")
    text = f"BLOKADA, {_LEVEL[body.level]}. Powód: {body.trigger}"
    if body.expires_at is not None:
        text += f". Do {body.expires_at:%d.%m %H:%M} UTC"
    account = body.level >= KillSwitchLevel.PAUSE_ACCOUNT
    critical = account and body.initiator is critical_from
    return Note(body.occurred_at, text, Urgency.CRITICAL if critical else Urgency.NORMAL)


__all__ = ["Describe", "Note", "Urgency", "bot_messages", "money", "watchdog_messages"]
