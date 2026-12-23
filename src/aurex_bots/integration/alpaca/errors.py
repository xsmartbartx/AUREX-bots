"""Błędy integracji z Alpaką."""

from __future__ import annotations

from aurex_bots.core import AurexBotsError


class AlpacaError(AurexBotsError):
    """Wspólna baza błędów adaptera Alpaki."""


class AlpacaApiError(AlpacaError):
    """Alpaca odpowiedziała odmową. Zapytanie na pewno nie zostało wykonane."""

    def __init__(self, name: str, status: int, code: int | None, message: str) -> None:
        self.status = status
        self.code = code
        self.message = message
        super().__init__(f"{name}: HTTP {status}, {message or 'bez opisu'}")


class AlpacaTransportError(AlpacaError):
    """Brak pewnej odpowiedzi. Zapytanie zmieniające stan mogło zostać wykonane."""


class AlpacaParseError(AlpacaError):
    """Odpowiedź ma nieoczekiwany kształt (zmiana API albo uszkodzone dane)."""


__all__ = ["AlpacaApiError", "AlpacaError", "AlpacaParseError", "AlpacaTransportError"]
