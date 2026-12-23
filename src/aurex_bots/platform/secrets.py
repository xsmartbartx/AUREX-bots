"""Odczyt sekretów z plików, które właściciel tworzy na serwerze (ADR-B07).

Jeden plik to jedna wartość, jak w Docker secrets. Wartość nie trafia do zmiennych
środowiska, argumentów programu ani logów, bo te widzą inne procesy i narzędzia.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

from pydantic import SecretStr

from aurex_bots.core import ConfigurationError

_OTHERS = stat.S_IRWXG | stat.S_IRWXO


def read_secret(directory: Path, name: str) -> SecretStr | None:
    """``None``, gdy pliku nie ma. Plik dostępny dla innych użytkowników jest błędem."""
    path = directory / name
    if not path.exists():
        return None
    if path.stat().st_mode & _OTHERS:
        msg = f"Sekret {path} mogą odczytać inni użytkownicy; wykonaj: chmod 600 {path}"
        raise ConfigurationError(msg)
    value = path.read_text(encoding="utf-8").strip()
    if not value:
        msg = f"Sekret {path} jest pusty"
        raise ConfigurationError(msg)
    return SecretStr(value)


def write_secret(directory: Path, name: str, value: SecretStr) -> Path:
    """Zapisuje sekret w pliku, który może czytać tylko właściciel."""
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = directory / name
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as out:
        # Istniejący plik mógł mieć szersze prawa, więc zawężamy je przed zapisem treści.
        os.fchmod(descriptor, 0o600)
        out.write(value.get_secret_value())
    return path


__all__ = ["read_secret", "write_secret"]
