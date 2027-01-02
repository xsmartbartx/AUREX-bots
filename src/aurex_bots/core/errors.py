"""Hierarchia błędów domeny AUREX Bots.

Każdy moduł rzuca wyłącznie błędy z tej hierarchii, dzięki czemu warstwy wyżej
(API, watchdog, logi) mogą je klasyfikować bez znajomości szczegółów modułu.
"""

from __future__ import annotations


class AurexBotsError(Exception):
    """Bazowy błąd projektu."""


class ValidationError(AurexBotsError, ValueError):
    """Dane na granicy modułu nie spełniają kontraktu.

    Dziedziczy po ``ValueError``, więc walidatory Pydantic opakowują go w swój błąd walidacji.
    """


class PrecisionError(ValidationError):
    """Kwota przekazana w typie, który traci precyzję (np. float)."""


class TimezoneError(ValidationError):
    """Znacznik czasu bez strefy albo w strefie innej niż UTC."""


class ConfigurationError(AurexBotsError):
    """Błędna konfiguracja bota, polityki ryzyka albo środowiska."""


class RiskPolicyError(AurexBotsError):
    """Próba ustawienia limitu poza twardym pułapem polityki ryzyka."""


class KillSwitchError(AurexBotsError):
    """Niedozwolona operacja na kill switchu (np. odblokowanie bez ponownego uwierzytelnienia)."""
