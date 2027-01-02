"""Błędy integracji z Krakenem."""

from __future__ import annotations

from aurex_bots.core import AurexBotsError

#: Prefiksy błędów Krakena, po których warto ponowić zapytanie z odczekaniem.
_RETRYABLE_PREFIXES = (
    "EAPI:Rate limit exceeded",
    "EGeneral:Temporary lockout",
    "EService:Unavailable",
    "EService:Busy",
    "EService:Deadline elapsed",
    "EGeneral:Internal error",
)


class KrakenError(AurexBotsError):
    """Wspólna baza błędów adaptera Krakena."""


class KrakenApiError(KrakenError):
    """Kraken zwrócił niepustą listę ``error``."""

    def __init__(self, errors: list[str] | tuple[str, ...]) -> None:
        self.errors = tuple(str(e) for e in errors)
        super().__init__("; ".join(self.errors) or "nieznany błąd Krakena")

    @property
    def retryable(self) -> bool:
        return any(e.startswith(_RETRYABLE_PREFIXES) for e in self.errors)


class KrakenParseError(KrakenError):
    """Odpowiedź ma nieoczekiwany kształt (zmiana API albo uszkodzone dane)."""


class KrakenTransportError(KrakenError):
    """Nie udało się uzyskać odpowiedzi mimo ponowień."""


__all__ = ["KrakenApiError", "KrakenError", "KrakenParseError", "KrakenTransportError"]
