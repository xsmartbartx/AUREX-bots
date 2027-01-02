"""Dziennik widziany oczami jednego bota: co zapisuje i co pamięta po restarcie."""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from aurex_bots.core import (
    BotConfig,
    Clock,
    Fill,
    IntentAction,
    KillSwitchEvent,
    Order,
    OrderStatus,
    PositionIntent,
    RiskDecision,
    Severity,
)
from aurex_bots.core.types import new_id
from aurex_bots.ledger.session import EntryReport
from aurex_bots.ledger.store import EventKind, Ledger, LedgerError


@dataclass(frozen=True, slots=True)
class Baseline:
    """Punkty odniesienia limitów strat."""

    day: datetime
    day_start_equity: Decimal
    peak: Decimal


@dataclass(frozen=True, slots=True)
class LedgerFill:
    fill: Fill
    #: ``entry``, ``exit``, ``stop`` albo ``emergency`` (zamknięcie przez ``watchdog``).
    purpose: str


def _state(baseline: Baseline) -> dict[str, str]:
    return {
        "day": baseline.day.isoformat(),
        "day_start_equity": str(baseline.day_start_equity),
        "peak": str(baseline.peak),
    }


def load_fills(
    ledger: Ledger,
    bot_id: str,
    *,
    since: datetime | None = None,
    until: datetime | None = None,
) -> tuple[LedgerFill, ...]:
    events = ledger.events(EventKind.FILL, bot_id=bot_id, since=since, until=until)
    return tuple(LedgerFill(Fill.model_validate(e.body["fill"]), e.body["purpose"]) for e in events)


class BotLedger:
    """Spełnia ``BotJournal`` ze ``strategy_runtime``."""

    def __init__(self, ledger: Ledger, bot_id: str, clock: Clock) -> None:
        self._ledger = ledger
        self._bot_id = bot_id
        self._clock = clock

    def _append(self, kind: EventKind, key: str, at: datetime, body: Mapping[str, object]) -> bool:
        return self._ledger.append(kind, key=key, bot_id=self._bot_id, occurred_at=at, body=body)

    def now(self) -> datetime:
        return self._clock.now()

    # --- zapis ---------------------------------------------------------------------------

    def record_started(self, bot: BotConfig, *, policy_version: str) -> None:
        now = self._clock.now()
        body = {"bot": bot.model_dump(mode="json"), "policy_version": policy_version}
        self._append(EventKind.BOT_STARTED, new_id("start"), now, body)

    def record_stopped(self, reason: str) -> None:
        now = self._clock.now()
        self._append(EventKind.BOT_STOPPED, new_id("stop"), now, {"reason": reason})

    def record_decision(
        self, decision: RiskDecision, *, intent: PositionIntent, forced: bool
    ) -> None:
        body = {
            "decision": decision.model_dump(mode="json"),
            "intent": intent.model_dump(mode="json"),
            "forced": forced,
        }
        self._append(EventKind.DECISION, decision.decision_id, decision.decided_at, body)

    def record_kill_switch(self, event: KillSwitchEvent) -> None:
        body = event.model_dump(mode="json")
        self._append(EventKind.KILL_SWITCH, event.event_id, event.occurred_at, body)

    def record_equity(self, at: datetime, equity: Decimal, exposure: Decimal) -> None:
        body = {"equity": str(equity), "exposure": str(exposure)}
        self._append(EventKind.EQUITY, new_id("eq"), at, body)

    def save_baseline(self, day: datetime, day_start_equity: Decimal, peak: Decimal) -> None:
        # Najpierw stan: po awarii między zapisami brakujące zdarzenie dopisze następne wywołanie
        # z tą samą kwotą. Odwrotna kolejność dałaby dwie różne kwoty początku dnia.
        self._ledger.save_state(self._bot_id, _state(Baseline(day, day_start_equity, peak)))
        self._note_day(day, day_start_equity)

    def _note_day(self, day: datetime, day_start_equity: Decimal) -> None:
        key = day.date().isoformat()
        if not self._ledger.has(EventKind.DAY_STARTED, key=key, bot_id=self._bot_id):
            self._append(EventKind.DAY_STARTED, key, day, {"equity": str(day_start_equity)})

    def record_fill(self, fill: Fill, *, purpose: str) -> bool:
        body = {"fill": fill.model_dump(mode="json"), "purpose": purpose}
        # Czas giełdy, bo to on decyduje, do którego dnia i roku należy transakcja.
        return self._append(EventKind.FILL, fill.fill_id, fill.exchange_ts, body)

    def record_order(
        self,
        order: Order,
        *,
        purpose: str,
        status: OrderStatus,
        filled: Decimal,
        reason: str,
        mid: Decimal | None = None,
    ) -> bool:
        """Każdy etap zlecenia zapisuje się raz. ``mid``: środek rynku w tej chwili."""
        key = f"{order.client_order_id}:{status.value}"
        if self._ledger.has(EventKind.ORDER, key=key, bot_id=self._bot_id):
            return False
        body = {
            "order": order.model_dump(mode="json"),
            "purpose": purpose,
            "status": status.value,
            "filled": str(filled),
            "reason": reason,
            "mid": None if mid is None else str(mid),
        }
        return self._append(EventKind.ORDER, key, self._clock.now(), body)

    def record_mismatch(self, problems: Sequence[str]) -> None:
        """Zmiana zgodności z giełdą; pusta lista oznacza powrót do zgodności."""
        now = self._clock.now()
        self._append(EventKind.MISMATCH, new_id("rec"), now, {"problems": list(problems)})

    def record_command(self, command_id: str, at: datetime, body: Mapping[str, object]) -> None:
        """Polecenie z zewnątrz, zapisane po wykonaniu."""
        self._append(EventKind.COMMAND, command_id, at, body)

    def record_session(
        self, day: date, body: Mapping[str, object], *, entries: EntryReport | None = None
    ) -> None:
        """Koniec decyzji w sesji giełdowej ``day``. ``entries``: skąd taka liczba zakupów."""
        if entries is not None:
            body = {**body, "entries": entries.model_dump(mode="json")}
        self._append(EventKind.SESSION, day.isoformat(), self._clock.now(), body)

    def record_alert(self, name: str, severity: Severity, message: str) -> None:
        """Alarm, którego nie widać w innych zdarzeniach, np. brak pulsu bota."""
        body = {"name": name, "severity": severity.value, "message": message}
        self._append(EventKind.ALERT, new_id("alert"), self._clock.now(), body)

    # --- pamięć po restarcie --------------------------------------------------------------

    def baseline(self) -> Baseline | None:
        state = self._ledger.load_state(self._bot_id)
        if state is None:
            return None
        return Baseline(
            day=datetime.fromisoformat(state["day"]),
            day_start_equity=Decimal(state["day_start_equity"]),
            peak=Decimal(state["peak"]),
        )

    def kill_switch_events(self) -> tuple[KillSwitchEvent, ...]:
        events = self._ledger.events(EventKind.KILL_SWITCH, bot_id=self._bot_id)
        return tuple(KillSwitchEvent.model_validate(e.body) for e in events)

    def was_started(self) -> bool:
        """Czy ten dziennik widział już start bota. Pusty oznacza nowego bota albo utratę danych."""
        return any(True for _ in self._ledger.events(EventKind.BOT_STARTED, bot_id=self._bot_id))

    def has_command(self, command_id: str) -> bool:
        return self._ledger.has(EventKind.COMMAND, key=command_id, bot_id=self._bot_id)

    def has_session(self, day: date) -> bool:
        return self._ledger.has(EventKind.SESSION, key=day.isoformat(), bot_id=self._bot_id)

    def entries_tried(self, since: datetime) -> frozenset[str]:
        """Instrumenty, o których wejściu ``risk`` decydował od ``since``, z każdym wynikiem."""
        return frozenset(self.entry_decisions(since))

    def entry_decisions(self, since: datetime) -> dict[str, str | None]:
        """Instrument i ``decision_id`` zgody na wejście od ``since``; ``None`` po odmowie."""
        decisions = self._ledger.events(EventKind.DECISION, bot_id=self._bot_id, since=since)
        return {
            e.body["intent"]["instrument_id"]: (
                None if e.body["decision"]["outcome"] == "rejected" else e.key
            )
            for e in decisions
            if e.body["intent"]["action"] == IntentAction.OPEN.value
        }

    def order_times(self, since: datetime) -> tuple[datetime, ...]:
        """Chwile decyzji, z których od ``since`` powstały zlecenia."""
        decisions = self._ledger.events(EventKind.DECISION, bot_id=self._bot_id, since=since)
        return tuple(
            e.occurred_at for e in decisions if e.body["decision"]["outcome"] != "rejected"
        )

    def watched_since(self) -> datetime | None:
        """Świece zamknięte po tej chwili nie mają jeszcze decyzji strategii."""
        kinds = (EventKind.BOT_STARTED, EventKind.EQUITY)
        events = list(self._ledger.events(*kinds, bot_id=self._bot_id))
        decided = [e.occurred_at for e in events if e.kind is EventKind.EQUITY]
        if decided:
            return max(decided)
        return min((e.occurred_at for e in events), default=None)

    def fills(self) -> tuple[LedgerFill, ...]:
        return load_fills(self._ledger, self._bot_id)


class BufferedBotLedger(BotLedger):
    """Dziennik strażnika: nieudany zapis czeka w pamięci, a strażnik pilnuje konta dalej.

    Zaległe wpisy trafiają do pliku w tej samej kolejności, gdy tylko znowu się da. Restart
    programu przed tą chwilą je gubi, dlatego :attr:`problem` trzeba zgłosić właścicielowi.
    """

    def __init__(self, ledger: Ledger, bot_id: str, clock: Clock) -> None:
        super().__init__(ledger, bot_id, clock)
        self._waiting: dict[tuple[EventKind, str], tuple[datetime, Mapping[str, object]]] = {}
        self._waiting_baseline: Baseline | None = None
        self._last_baseline: Baseline | None = None
        #: Dlaczego ostatni zapis się nie udał; ``None``, gdy wszystko jest w pliku.
        self.problem: str | None = None

    def flush(self) -> str | None:
        """Próbuje zapisać zaległości i zwraca :attr:`problem`."""
        rejected = None
        try:
            for (kind, key), (at, body) in list(self._waiting.items()):
                try:
                    super()._append(kind, key, at, body)
                except LedgerError as exc:
                    rejected = str(exc)  # sprzeczny wpis nie może zatrzymać następnych
                del self._waiting[kind, key]
            baseline = self._waiting_baseline
            if baseline is not None:
                self._ledger.save_state(self._bot_id, _state(baseline))
                self._waiting_baseline = None
        except (sqlite3.Error, OSError) as exc:
            self.problem = str(exc)
        else:
            self.problem = rejected
        return self.problem

    def _append(self, kind: EventKind, key: str, at: datetime, body: Mapping[str, object]) -> bool:
        if self.flush() is None:
            try:
                return super()._append(kind, key, at, body)
            except (sqlite3.Error, OSError) as exc:
                self.problem = str(exc)
        self._waiting.setdefault((kind, key), (at, dict(body)))
        return True

    def save_baseline(self, day: datetime, day_start_equity: Decimal, peak: Decimal) -> None:
        self._waiting_baseline = self._last_baseline = Baseline(day, day_start_equity, peak)
        self.flush()
        self._note_day(day, day_start_equity)

    def baseline(self) -> Baseline | None:
        if self._waiting_baseline is not None:
            return self._waiting_baseline
        try:
            self._last_baseline = super().baseline()
        except (sqlite3.Error, OSError):
            if self._last_baseline is None:
                raise
        return self._last_baseline

    def has_command(self, command_id: str) -> bool:
        return (EventKind.COMMAND, command_id) in self._waiting or super().has_command(command_id)


__all__ = ["Baseline", "BotLedger", "BufferedBotLedger", "LedgerFill", "load_fills"]
