"""Kill switch w trzech poziomach i zasada asymetrii.

- Podniesienie poziomu (zmniejszenie ryzyka) działa natychmiast i z wielu miejsc:
  konsola, widżet w AUREX, Telegram, silnik ryzyka, watchdog.
- Zdjęcie blokady (zwiększenie ryzyka) wymaga konsoli i ponownego
  uwierzytelnienia (WebAuthn lub TOTP). Inne kanały są odrzucane.

Klasa trzyma tylko stan i historię zdarzeń. Skutki (anulowanie zleceń, zamknięcie
pozycji) wykonuje moduł ``execution`` i niezależnie ``watchdog``.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable

from aurex_bots.core.clock import Clock
from aurex_bots.core.enums import Initiator, KillSwitchLevel
from aurex_bots.core.errors import KillSwitchError
from aurex_bots.core.models import KillSwitchEvent, KillSwitchTrigger
from aurex_bots.core.types import new_id

_ACCOUNT_LEVELS = frozenset({KillSwitchLevel.PAUSE_ACCOUNT, KillSwitchLevel.FLATTEN})


class KillSwitch:
    def __init__(self, clock: Clock, id_factory: Callable[[str], str] = new_id) -> None:
        self._clock = clock
        self._new_id = id_factory
        self._account_level = KillSwitchLevel.NONE
        self._paused_bots: set[str] = set()
        self._events: list[KillSwitchEvent] = []

    # --- Odczyt -----------------------------------------------------------------

    @property
    def account_level(self) -> KillSwitchLevel:
        return self._account_level

    @property
    def paused_bots(self) -> frozenset[str]:
        return frozenset(self._paused_bots)

    @property
    def events(self) -> tuple[KillSwitchEvent, ...]:
        return tuple(self._events)

    def is_bot_blocked(self, bot_id: str) -> bool:
        """Czy bot może otwierać nowe pozycje."""
        return self._account_level is not KillSwitchLevel.NONE or bot_id in self._paused_bots

    # --- Zmniejszanie ryzyka: natychmiast, z dowolnego kanału ---------------------

    def pause_bot(
        self, bot_id: str, *, initiator: Initiator, trigger: str
    ) -> KillSwitchEvent | None:
        if bot_id in self._paused_bots:
            return None
        self._paused_bots.add(bot_id)
        return self._record(
            scope="bot",
            bot_id=bot_id,
            previous=KillSwitchLevel.NONE,
            level=KillSwitchLevel.PAUSE_BOT,
            trigger=trigger,
            initiator=initiator,
        )

    def engage_account(
        self, level: KillSwitchLevel, *, initiator: Initiator, trigger: str
    ) -> KillSwitchEvent | None:
        """Podnosi poziom konta. Próba obniżenia tą drogą nic nie robi (idempotencja)."""
        if level not in _ACCOUNT_LEVELS:
            msg = f"Poziom {level.name} nie dotyczy konta"
            raise KillSwitchError(msg)
        if level <= self._account_level:
            return None
        previous = self._account_level
        self._account_level = level
        return self._record(
            scope="account",
            bot_id=None,
            previous=previous,
            level=level,
            trigger=trigger,
            initiator=initiator,
        )

    def apply_triggers(
        self, triggers: Iterable[KillSwitchTrigger], *, bot_id: str
    ) -> list[KillSwitchEvent]:
        """Wykonuje żądania zgłoszone przez silnik ryzyka w decyzji."""
        events: list[KillSwitchEvent] = []
        for trigger in triggers:
            if trigger.scope == "bot":
                event = self.pause_bot(
                    bot_id, initiator=Initiator.RISK_ENGINE, trigger=trigger.reason
                )
            else:
                event = self.engage_account(
                    trigger.level, initiator=Initiator.RISK_ENGINE, trigger=trigger.reason
                )
            if event is not None:
                events.append(event)
        return events

    # --- Zwiększanie ryzyka: tylko konsola z ponownym uwierzytelnieniem ---------

    def resume_bot(
        self, bot_id: str, *, initiator: Initiator, reauthenticated: bool, reason: str
    ) -> KillSwitchEvent:
        self._require_console(initiator, reauthenticated)
        if bot_id not in self._paused_bots:
            msg = f"Bot {bot_id} nie jest wstrzymany"
            raise KillSwitchError(msg)
        self._paused_bots.discard(bot_id)
        return self._record(
            scope="bot",
            bot_id=bot_id,
            previous=KillSwitchLevel.PAUSE_BOT,
            level=KillSwitchLevel.NONE,
            trigger=reason,
            initiator=initiator,
            reauthenticated=True,
        )

    def release_account(
        self,
        to_level: KillSwitchLevel,
        *,
        initiator: Initiator,
        reauthenticated: bool,
        reason: str,
    ) -> KillSwitchEvent:
        self._require_console(initiator, reauthenticated)
        if to_level >= self._account_level:
            msg = f"Zdjęcie blokady musi obniżać poziom (obecnie {self._account_level.name})"
            raise KillSwitchError(msg)
        if to_level not in _ACCOUNT_LEVELS | {KillSwitchLevel.NONE}:
            msg = f"Poziom {to_level.name} nie dotyczy konta"
            raise KillSwitchError(msg)
        previous = self._account_level
        self._account_level = to_level
        return self._record(
            scope="account",
            bot_id=None,
            previous=previous,
            level=to_level,
            trigger=reason,
            initiator=initiator,
            reauthenticated=True,
        )

    # --- Pomocnicze ------------------------------------------------------------

    @staticmethod
    def _require_console(initiator: Initiator, reauthenticated: bool) -> None:
        if initiator is not Initiator.USER_CONSOLE:
            msg = "Zdjęcie blokady jest możliwe tylko z konsoli"
            raise KillSwitchError(msg)
        if not reauthenticated:
            msg = "Zdjęcie blokady wymaga ponownego uwierzytelnienia"
            raise KillSwitchError(msg)

    def _record(
        self,
        *,
        scope: str,
        bot_id: str | None,
        previous: KillSwitchLevel,
        level: KillSwitchLevel,
        trigger: str,
        initiator: Initiator,
        reauthenticated: bool = False,
    ) -> KillSwitchEvent:
        event = KillSwitchEvent.model_validate(
            {
                "event_id": self._new_id("ks"),
                "scope": scope,
                "bot_id": bot_id,
                "previous_level": previous,
                "level": level,
                "trigger": trigger,
                "initiator": initiator,
                "reauthenticated": reauthenticated,
                "occurred_at": self._clock.now(),
            }
        )
        self._events.append(event)
        return event
