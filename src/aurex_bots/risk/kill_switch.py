"""Kill switch w trzech poziomach i zasada asymetrii.

- Podniesienie poziomu (zmniejszenie ryzyka) działa natychmiast i z wielu miejsc:
  konsola, widżet w AUREX, Telegram, silnik ryzyka, watchdog.
- Zdjęcie blokady (zwiększenie ryzyka) wymaga konsoli i ponownego
  uwierzytelnienia (WebAuthn lub TOTP). Inne kanały są odrzucane.
- Pauza czasowa (np. po dziennej stracie do północy UTC) wygasa sama; do tego czasu
  blokuje bota lub konto nawet wtedy, gdy wynik się odbije.
- ``FLATTEN`` nigdy nie wygasa sam, nawet jeśli wywołujący poda czas wygaśnięcia.

Każda zmiana stanu ma zdarzenie w historii. Zdarzenie jest budowane i walidowane
przed zmianą stanu, więc błąd walidacji zostawia stan i historię bez zmian.

Klasa trzyma tylko stan i historię zdarzeń. Skutki (anulowanie zleceń, zamknięcie
pozycji) wykonuje moduł ``execution`` i niezależnie ``watchdog``.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import datetime

from aurex_bots.core.clock import Clock
from aurex_bots.core.enums import Initiator, KillSwitchLevel
from aurex_bots.core.errors import KillSwitchError
from aurex_bots.core.models import KillSwitchEvent, KillSwitchTrigger
from aurex_bots.core.types import new_id

_ACCOUNT_LEVELS = frozenset({KillSwitchLevel.PAUSE_ACCOUNT, KillSwitchLevel.FLATTEN})
_EXPIRY_REASON = "wygaśnięcie pauzy czasowej"


class KillSwitch:
    def __init__(self, clock: Clock, id_factory: Callable[[str], str] = new_id) -> None:
        self._clock = clock
        self._new_id = id_factory
        self._account_level = KillSwitchLevel.NONE
        self._account_timed: tuple[KillSwitchLevel, datetime] | None = None
        self._paused_bots: set[str] = set()
        self._timed_bot_pauses: dict[str, datetime] = {}
        self._events: list[KillSwitchEvent] = []
        #: Wygaśnięcia zapisane w historii, których nie zwrócono jeszcze wywołującemu.
        self._unreported_expiries: list[KillSwitchEvent] = []

    # --- Odczyt -----------------------------------------------------------------

    @property
    def account_level(self) -> KillSwitchLevel:
        """Poziom obowiązujący teraz: ręczny albo czasowy, jeśli jeszcze nie wygasł."""
        timed = self._active_account_timed()
        if timed is None:
            return self._account_level
        return max(self._account_level, timed[0])

    @property
    def paused_bots(self) -> frozenset[str]:
        now = self._clock.now()
        timed = {bot for bot, until in self._timed_bot_pauses.items() if until > now}
        return frozenset(self._paused_bots | timed)

    @property
    def events(self) -> tuple[KillSwitchEvent, ...]:
        return tuple(self._events)

    def is_bot_paused(self, bot_id: str) -> bool:
        return bot_id in self.paused_bots

    def is_bot_blocked(self, bot_id: str) -> bool:
        """Czy bot nie może otwierać nowych pozycji."""
        return self.account_level is not KillSwitchLevel.NONE or self.is_bot_paused(bot_id)

    # --- Zmniejszanie ryzyka: natychmiast, z dowolnego kanału ---------------------

    def pause_bot(
        self,
        bot_id: str,
        *,
        initiator: Initiator,
        trigger: str,
        expires_at: datetime | None = None,
    ) -> KillSwitchEvent | None:
        """Wstrzymuje bota ręcznie (``expires_at=None``) albo do podanego czasu."""
        self._record_expiries()
        if bot_id in self._paused_bots:
            return None
        current_until = self._timed_bot_pauses.get(bot_id)
        if expires_at is not None and current_until is not None and current_until >= expires_at:
            return None
        previous = KillSwitchLevel.PAUSE_BOT if self.is_bot_paused(bot_id) else KillSwitchLevel.NONE
        event = self._event(
            scope="bot",
            bot_id=bot_id,
            previous=previous,
            level=KillSwitchLevel.PAUSE_BOT,
            trigger=trigger,
            initiator=initiator,
            expires_at=expires_at,
        )
        if expires_at is None:
            self._paused_bots.add(bot_id)
            self._timed_bot_pauses.pop(bot_id, None)
        else:
            self._timed_bot_pauses[bot_id] = expires_at
        return self._commit(event)

    def engage_account(
        self,
        level: KillSwitchLevel,
        *,
        initiator: Initiator,
        trigger: str,
        expires_at: datetime | None = None,
    ) -> KillSwitchEvent | None:
        """Podnosi poziom konta. Próba obniżenia tą drogą nic nie robi (idempotencja).

        ``expires_at`` działa tylko dla ``PAUSE_ACCOUNT``. ``FLATTEN`` obowiązuje zawsze do
        zdjęcia z konsoli; czas wygaśnięcia jest wtedy pomijany, a nie odrzucany błędem,
        bo podniesienie poziomu musi zadziałać.
        """
        if level not in _ACCOUNT_LEVELS:
            msg = f"Poziom {level.name} nie dotyczy konta"
            raise KillSwitchError(msg)
        if level is KillSwitchLevel.FLATTEN:
            expires_at = None
        self._record_expiries()
        if level <= self._account_level:
            return None
        timed = self._active_account_timed()
        if (
            expires_at is not None
            and timed is not None
            and timed[0] >= level
            and timed[1] >= expires_at
        ):
            return None
        event = self._event(
            scope="account",
            bot_id=None,
            previous=self.account_level,
            level=level,
            trigger=trigger,
            initiator=initiator,
            expires_at=expires_at,
        )
        if expires_at is None:
            self._account_level = level
        else:
            self._account_timed = (level, expires_at)
        return self._commit(event)

    def apply_triggers(
        self, triggers: Iterable[KillSwitchTrigger], *, bot_id: str
    ) -> list[KillSwitchEvent]:
        """Wykonuje żądania zgłoszone przez silnik ryzyka w decyzji."""
        events: list[KillSwitchEvent] = []
        for trigger in triggers:
            if trigger.scope == "bot":
                event = self.pause_bot(
                    bot_id,
                    initiator=Initiator.RISK_ENGINE,
                    trigger=trigger.reason,
                    expires_at=trigger.expires_at,
                )
            else:
                event = self.engage_account(
                    trigger.level,
                    initiator=Initiator.RISK_ENGINE,
                    trigger=trigger.reason,
                    expires_at=trigger.expires_at,
                )
            if event is not None:
                events.append(event)
        return events

    def expire_timed_pauses(self) -> list[KillSwitchEvent]:
        """Zapisuje w historii wygaśnięcie pauz czasowych i usuwa je ze stanu.

        Blokada przestaje działać w chwili wygaśnięcia niezależnie od tego wywołania;
        ono tylko porządkuje stan i dopisuje zdarzenia do dziennika. Zwraca też
        wygaśnięcia zapisane wcześniej przy okazji innej zmiany stanu, każde raz.
        """
        self._record_expiries()
        events, self._unreported_expiries = self._unreported_expiries, []
        return events

    def _record_expiries(self) -> None:
        """Zapisuje zaległe wygaśnięcia, zanim nowa zmiana zastąpi lub usunie licznik."""
        now = self._clock.now()
        for bot_id, until in sorted(self._timed_bot_pauses.items()):
            if until <= now:
                event = self._event(
                    scope="bot",
                    bot_id=bot_id,
                    previous=KillSwitchLevel.PAUSE_BOT,
                    level=KillSwitchLevel.NONE,
                    trigger=_EXPIRY_REASON,
                    initiator=Initiator.RISK_ENGINE,
                )
                del self._timed_bot_pauses[bot_id]
                self._unreported_expiries.append(self._commit(event))
        if self._account_timed is not None and self._account_timed[1] <= now:
            event = self._event(
                scope="account",
                bot_id=None,
                previous=self._account_timed[0],
                level=self._account_level,
                trigger=_EXPIRY_REASON,
                initiator=Initiator.RISK_ENGINE,
            )
            self._account_timed = None
            self._unreported_expiries.append(self._commit(event))

    # --- Zwiększanie ryzyka: tylko konsola z ponownym uwierzytelnieniem ---------

    def resume_bot(
        self, bot_id: str, *, initiator: Initiator, reauthenticated: bool, reason: str
    ) -> KillSwitchEvent:
        self._require_console(initiator, reauthenticated)
        self._record_expiries()
        if not self.is_bot_paused(bot_id):
            msg = f"Bot {bot_id} nie jest wstrzymany"
            raise KillSwitchError(msg)
        event = self._event(
            scope="bot",
            bot_id=bot_id,
            previous=KillSwitchLevel.PAUSE_BOT,
            level=KillSwitchLevel.NONE,
            trigger=reason,
            initiator=initiator,
            reauthenticated=True,
        )
        self._paused_bots.discard(bot_id)
        self._timed_bot_pauses.pop(bot_id, None)
        return self._commit(event)

    def release_account(
        self,
        to_level: KillSwitchLevel,
        *,
        initiator: Initiator,
        reauthenticated: bool,
        reason: str,
    ) -> KillSwitchEvent:
        self._require_console(initiator, reauthenticated)
        self._record_expiries()
        current = self.account_level
        if to_level >= current:
            msg = f"Zdjęcie blokady musi obniżać poziom (obecnie {current.name})"
            raise KillSwitchError(msg)
        if to_level not in _ACCOUNT_LEVELS | {KillSwitchLevel.NONE}:
            msg = f"Poziom {to_level.name} nie dotyczy konta"
            raise KillSwitchError(msg)
        event = self._event(
            scope="account",
            bot_id=None,
            previous=current,
            level=to_level,
            trigger=reason,
            initiator=initiator,
            reauthenticated=True,
        )
        self._account_level = min(self._account_level, to_level)
        if self._account_timed is not None and self._account_timed[0] > to_level:
            self._account_timed = None
        return self._commit(event)

    # --- Pomocnicze ------------------------------------------------------------

    def _active_account_timed(self) -> tuple[KillSwitchLevel, datetime] | None:
        timed = self._account_timed
        if timed is None or timed[1] <= self._clock.now():
            return None
        return timed

    @staticmethod
    def _require_console(initiator: Initiator, reauthenticated: bool) -> None:
        if initiator is not Initiator.USER_CONSOLE:
            msg = "Zdjęcie blokady jest możliwe tylko z konsoli"
            raise KillSwitchError(msg)
        if not reauthenticated:
            msg = "Zdjęcie blokady wymaga ponownego uwierzytelnienia"
            raise KillSwitchError(msg)

    def _event(
        self,
        *,
        scope: str,
        bot_id: str | None,
        previous: KillSwitchLevel,
        level: KillSwitchLevel,
        trigger: str,
        initiator: Initiator,
        reauthenticated: bool = False,
        expires_at: datetime | None = None,
    ) -> KillSwitchEvent:
        """Buduje i waliduje zdarzenie. Wywoływane przed jakąkolwiek zmianą stanu."""
        return KillSwitchEvent.model_validate(
            {
                "event_id": self._new_id("ks"),
                "scope": scope,
                "bot_id": bot_id,
                "previous_level": previous,
                "level": level,
                "trigger": trigger,
                "initiator": initiator,
                "reauthenticated": reauthenticated,
                "expires_at": expires_at,
                "occurred_at": self._clock.now(),
            }
        )

    def _commit(self, event: KillSwitchEvent) -> KillSwitchEvent:
        self._events.append(event)
        return event
