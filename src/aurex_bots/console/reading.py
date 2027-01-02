"""Historia z kopii dzienników: transakcje, decyzje z powodem i kapitał w czasie."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from pydantic import ValidationError

from aurex_bots.core import Clock, Fill, OrderSide, PositionIntent, RiskDecision, RiskOutcome
from aurex_bots.ledger import EntryReport, EventKind, Ledger, load_fills
from aurex_bots.processing.pnl import PnlSummary

_PURPOSES = {
    "entry": "wejście",
    "exit": "wyjście",
    "stop": "stop-loss",
    "emergency": "zamknięcie awaryjne",
}
_MAX_POINTS = 400


@dataclass(frozen=True, slots=True)
class Trade:
    at: datetime
    symbol: str
    side: str
    purpose: str
    quantity: Decimal
    price: Decimal
    fee: Decimal
    #: Wynik sprzedaży wobec średniej ceny zakupu; ``None`` przy kupnie.
    result: Decimal | None


@dataclass(frozen=True, slots=True)
class Decision:
    at: datetime
    symbol: str
    #: Co chciała strategia: ``open`` albo ``close``.
    action: str
    outcome: RiskOutcome
    quantity: Decimal
    stop: Decimal | None
    rationale: str
    reasons: tuple[str, ...]
    forced: bool


@dataclass(frozen=True, slots=True)
class LastSession:
    day: date
    #: ``None``, gdy zapisu nie ma albo pochodzi z innej wersji i nie da się go odczytać.
    report: EntryReport | None


@dataclass(frozen=True, slots=True)
class EquityPoint:
    at: datetime
    equity: Decimal


@dataclass(frozen=True, slots=True)
class Alarm:
    at: datetime
    severity: str
    message: str


class History:
    """Pusta, dopóki bot nie opublikuje pierwszej kopii dziennika."""

    def __init__(self, path: Path, bot_id: str, clock: Clock) -> None:
        self._path = path
        self._bot_id = bot_id
        self._clock = clock

    @contextmanager
    def _open(self) -> Iterator[Ledger | None]:
        if not self._path.is_file():
            yield None
            return
        with Ledger.open_copy(self._path, self._clock) as ledger:
            yield ledger

    def trades(self, limit: int) -> list[Trade]:
        """Od najnowszej. Wynik liczy się ze wszystkich wykonań, nie tylko z pokazanych."""
        with self._open() as ledger:
            fills = () if ledger is None else load_fills(ledger, self._bot_id)
        held: dict[str, PnlSummary] = {}
        trades = []
        for item in fills:
            fill = item.fill
            before = held.get(fill.instrument_id, PnlSummary())
            result = _book(held, before, fill)
            trades.append(
                Trade(
                    at=fill.exchange_ts,
                    symbol=symbol_of(fill.instrument_id),
                    side="kupno" if fill.side is OrderSide.BUY else "sprzedaż",
                    purpose=_PURPOSES.get(item.purpose, item.purpose),
                    quantity=fill.quantity,
                    price=fill.price,
                    fee=fill.fee,
                    result=result,
                )
            )
        return trades[::-1][:limit]

    def decisions(self, limit: int) -> list[Decision]:
        with self._open() as ledger:
            if ledger is None:
                return []
            events = ledger.latest(EventKind.DECISION, bot_id=self._bot_id, limit=limit)
        found = []
        for event in events:
            decision = RiskDecision.model_validate(event.body["decision"])
            intent = PositionIntent.model_validate(event.body["intent"])
            found.append(
                Decision(
                    at=decision.decided_at,
                    symbol=symbol_of(decision.instrument_id),
                    action=intent.action.value,
                    outcome=decision.outcome,
                    quantity=decision.quantity,
                    stop=decision.stop_loss,
                    rationale=intent.rationale,
                    reasons=decision.reasons,
                    forced=bool(event.body["forced"]),
                )
            )
        return found

    def last_session(self) -> LastSession | None:
        """Ostatnia sesja giełdowa, w której bot skończył decyzje."""
        with self._open() as ledger:
            if ledger is None:
                return None
            events = ledger.latest(EventKind.SESSION, bot_id=self._bot_id, limit=1)
        if not events:
            return None
        try:
            report = EntryReport.model_validate(events[0].body.get("entries"))
        except ValidationError:
            report = None
        return LastSession(date.fromisoformat(events[0].key), report)

    def equity(self) -> list[EquityPoint]:
        """Kapitał w chwilach decyzji bota, rozrzedzony do kilkuset punktów."""
        with self._open() as ledger:
            if ledger is None:
                return []
            points = [
                EquityPoint(e.occurred_at, Decimal(e.body["equity"]))
                for e in ledger.events(EventKind.EQUITY, bot_id=self._bot_id)
            ]
        step = max(1, -(-len(points) // _MAX_POINTS))
        # Od końca, żeby ostatni punkt zawsze został.
        return points[::-1][::step][::-1]

    def alarms(self, limit: int) -> list[Alarm]:
        with self._open() as ledger:
            if ledger is None:
                return []
            events = ledger.latest(EventKind.ALERT, bot_id=self._bot_id, limit=limit)
        return [Alarm(e.occurred_at, e.body["severity"], e.body["message"]) for e in events]


def _book(held: dict[str, PnlSummary], before: PnlSummary, fill: Fill) -> Decimal | None:
    try:
        after = before.add(fill, quote_currency=fill.fee_currency)
    except ValueError:
        # Np. po podziale akcji liczba sztuk się nie zgadza; wynik zna wtedy tylko Alpaca.
        held.pop(fill.instrument_id, None)
        return None
    held[fill.instrument_id] = after
    return None if fill.side is OrderSide.BUY else after.realized - before.realized


def symbol_of(instrument_id: str) -> str:
    """``BRK/B.ALPACA`` → ``BRK.B``."""
    return instrument_id.rpartition(".")[0].replace("/", ".") or instrument_id


__all__ = ["Alarm", "Decision", "EquityPoint", "History", "LastSession", "Trade", "symbol_of"]
