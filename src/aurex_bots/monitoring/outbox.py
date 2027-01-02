"""Wysyła wiadomości z dziennika do właściciela, nie wstrzymując handlu.

Kolejką jest sam dziennik. Każdy kanał pamięta numer ostatniego zdarzenia, które doszło, więc
po restarcie albo awarii sieci wiadomości wychodzą z opóźnieniem, ale nie giną. Gdy odpowiedź
kanału przepadnie po drodze, ta sama wiadomość może przyjść dwa razy.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol

from aurex_bots.core import Clock
from aurex_bots.core.errors import AurexBotsError
from aurex_bots.ledger import Ledger, LedgerEvent
from aurex_bots.monitoring.messages import Describe, Note, Urgency

_FIRST_RETRY = timedelta(seconds=5)
_LAST_RETRY = timedelta(minutes=5)
#: Złego tokenu nie naprawi ponowienie, a częste błędne zapytania blokują adres IP.
_PERMANENT_RETRY = timedelta(minutes=15)


class DeliveryError(AurexBotsError):
    """Wiadomość nie doszła. Treść nie zawiera adresu ani tokenu."""

    def __init__(
        self, message: str, *, permanent: bool = False, retry_after: float | None = None
    ) -> None:
        super().__init__(message)
        self.permanent = permanent
        self.retry_after = retry_after


class Channel(Protocol):
    @property
    def name(self) -> str: ...

    @property
    def max_length(self) -> int: ...

    @property
    def minimum(self) -> Urgency:
        """Mniej pilnych wiadomości kanał nie dostaje."""
        ...

    def send(self, text: str, urgency: Urgency) -> None:
        """Wysyła albo zgłasza :class:`DeliveryError`. Wywoływane z osobnego wątku."""
        ...


@dataclass(frozen=True, slots=True)
class Batch:
    text: str
    urgency: Urgency
    #: Numer ostatniego zdarzenia, które ta paczka załatwia.
    upto: int


class Outbox:
    """Wiadomości, które nie doszły jeszcze jednym kanałem."""

    def __init__(
        self,
        ledger: Ledger,
        *,
        bot_id: str,
        title: str,
        describe: Describe,
        channel: Channel,
        clock: Clock,
        since: datetime,
    ) -> None:
        """``since``: przy pierwszym użyciu kanału starsze zdarzenia są pomijane."""
        self._ledger = ledger
        self._bot_id = bot_id
        self._title = title
        self._describe = describe
        self._channel = channel
        self._clock = clock
        self._key = f"{bot_id}:alerts:{channel.name}"
        state = ledger.load_state(self._key)
        self._cursor = ledger.last_seq(before=since) if state is None else int(state["seq"])
        if state is None:
            self._save()

    def next(self) -> Batch | None:
        """Najstarsze zaległe wiadomości, tyle, ile mieści jedna przesyłka."""
        text, urgency, upto = self._title, Urgency.QUIET, self._cursor
        for event in self._ledger.events(bot_id=self._bot_id, after=self._cursor):
            note = self._note(event)
            if note is None or note.urgency < self._channel.minimum:
                if text == self._title:
                    self._cursor = event.seq  # nie ma na co czekać, więc nie czytamy go ponownie
                upto = event.seq
                continue
            line = f"\n{self._line(note)}"
            room = self._channel.max_length - len(text)
            if len(line) > room:
                if text != self._title:
                    break
                line = line[: room - 1] + "…"
            text += line
            urgency = max(urgency, note.urgency)
            upto = event.seq
        return None if text == self._title else Batch(text, urgency, upto)

    def delivered(self, batch: Batch) -> None:
        self._cursor = batch.upto
        self._save()

    def _note(self, event: LedgerEvent) -> Note | None:
        try:
            return self._describe(event)
        except Exception as exc:  # błąd w opisie nie może zatrzymać ani bota, ani kolejki
            what = f"{event.kind.value} nr {event.seq}"
            text = f"Zdarzenie {what}: błąd opisu ({type(exc).__name__}), sprawdź dziennik"
            return Note(event.occurred_at, text)

    def _save(self) -> None:
        self._ledger.save_state(self._key, {"seq": self._cursor})

    def _line(self, note: Note) -> str:
        today = note.at.date() == self._clock.now().date()
        return f"{note.at:{'%H:%M' if today else '%d.%m %H:%M'}} UTC  {note.text}"


@dataclass(slots=True)
class _Lane:
    outbox: Outbox
    channel: Channel
    next_at: datetime
    batch: Batch | None = None
    sending: Future[None] | None = None
    failures: int = 0


class Notifier:
    """Obsługuje kanały w tle: ``poll`` wraca od razu, sieć działa w osobnych wątkach."""

    def __init__(
        self,
        lanes: Sequence[tuple[Outbox, Channel]],
        *,
        clock: Clock,
        report: Callable[[str], None],
    ) -> None:
        self._clock = clock
        self._report = report
        self._lanes = [_Lane(outbox, channel, clock.now()) for outbox, channel in lanes]
        self._pool = ThreadPoolExecutor(max(1, len(self._lanes)), thread_name_prefix="alerts")

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(lane.channel.name for lane in self._lanes)

    @property
    def failing(self) -> tuple[str, ...]:
        """Kanały, w których ostatnia próba się nie udała."""
        return tuple(lane.channel.name for lane in self._lanes if lane.failures)

    def poll(self) -> None:
        for lane in self._lanes:
            self._collect(lane)
            if lane.sending is None and self._clock.now() >= lane.next_at:
                self._dispatch(lane)

    def close(self, *, patience: float = 10.0) -> None:
        """Ostatnia próba dla zaległych wiadomości. Reszta wyjdzie po następnym starcie."""
        for _ in range(2):  # jedna przesyłka w drodze i jedna z ostatnimi wiadomościami
            wait([lane.sending for lane in self._lanes if lane.sending], timeout=patience)
            for lane in self._lanes:
                self._collect(lane)
                if lane.sending is None and not lane.failures:
                    self._dispatch(lane)
        wait([lane.sending for lane in self._lanes if lane.sending], timeout=patience)
        for lane in self._lanes:
            self._collect(lane)
        self._pool.shutdown(wait=False, cancel_futures=True)

    def shout(self, text: str) -> None:
        """Od razu i z pominięciem dziennika, gdy nie da się w nim pisać. Bez ponawiania."""
        for lane in self._lanes:
            self._pool.submit(lane.channel.send, text, Urgency.CRITICAL)

    def _dispatch(self, lane: _Lane) -> None:
        batch = lane.outbox.next()
        if batch is not None:
            lane.batch = batch
            lane.sending = self._pool.submit(lane.channel.send, batch.text, batch.urgency)

    def _collect(self, lane: _Lane) -> None:
        if lane.sending is None or lane.batch is None or not lane.sending.done():
            return
        sending, batch = lane.sending, lane.batch
        lane.sending = lane.batch = None
        error = sending.exception()
        if error is not None:
            lane.failures += 1
            if not isinstance(error, DeliveryError):
                error = DeliveryError(f"błąd programu {type(error).__name__}")
            lane.next_at = self._clock.now() + _pause(error, lane.failures)
            if lane.failures == 1:
                self._report(f"{lane.channel.name}: wiadomość nie doszła ({error}), ponawiam")
            return
        lane.outbox.delivered(batch)
        if lane.failures:
            self._report(f"{lane.channel.name}: wysyłka znów działa")
        lane.failures = 0


def _pause(exc: DeliveryError, failures: int) -> timedelta:
    if exc.permanent:
        return _PERMANENT_RETRY
    pause = min(_LAST_RETRY, _FIRST_RETRY * 2 ** min(failures - 1, 10))
    return max(pause, timedelta(seconds=exc.retry_after or 0))


__all__ = ["Batch", "Channel", "DeliveryError", "Notifier", "Outbox"]
