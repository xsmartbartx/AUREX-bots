"""Dostęp strażnika do konta. Umie patrzeć, anulować i zamykać; otworzyć pozycji nie umie."""

from __future__ import annotations

from typing import Protocol

from pydantic import Field

from aurex_bots.core.errors import AurexBotsError
from aurex_bots.core.models import DomainModel
from aurex_bots.core.types import NonNegativeAmount, UtcDatetime


class GuardUnavailableError(AurexBotsError):
    """Giełda nie odpowiada strażnikowi."""


class AccountView(DomainModel):
    """Stan subkonta odczytany prosto z giełdy, a nie od bota."""

    as_of: UtcDatetime
    cash: NonNegativeAmount
    position: NonNegativeAmount
    #: Ilość objęta pracującymi stop-lossami.
    protected: NonNegativeAmount
    #: Otwarte zlecenia kupna.
    entries: int = Field(ge=0)


class AccountCloser(Protocol):
    """Każda metoda może rzucić :class:`GuardUnavailableError`."""

    def cancel_entries(self) -> None: ...

    def close_position(self, key: str) -> None:
        """Anuluje wszystkie zlecenia i sprzedaje wszystko po cenie rynkowej.

        Drugie wywołanie z tym samym ``key`` nie składa drugiego zlecenia.
        """
        ...


class AccountGuard(AccountCloser, Protocol):
    def view(self) -> AccountView: ...


__all__ = ["AccountCloser", "AccountGuard", "AccountView", "GuardUnavailableError"]
