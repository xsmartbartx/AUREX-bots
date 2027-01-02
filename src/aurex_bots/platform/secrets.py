"""Odczyt sekretów z plików, które właściciel tworzy na serwerze (ADR-B07).

Jeden plik to jedna wartość, jak w Docker secrets. Wartość nie trafia do zmiennych
środowiska, argumentów programu ani logów, bo te widzą inne procesy i narzędzia.
"""

from __future__ import annotations

import os
import stat
import tempfile
from collections.abc import Mapping
from pathlib import Path

from pydantic import SecretStr

from aurex_bots.core import ConfigurationError

_OTHERS = stat.S_IRWXG | stat.S_IRWXO


def read_secret(directory: Path, name: str) -> SecretStr | None:
    """``None``, gdy pliku nie ma. Plik dostępny dla innych użytkowników jest błędem."""
    path = directory / name
    try:
        if not path.exists():
            return None
        if path.stat().st_mode & _OTHERS:
            msg = f"Sekret {path} mogą odczytać inni użytkownicy; wykonaj: chmod 600 {path}"
            raise ConfigurationError(msg)
        value = path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError) as exc:
        # Tylko nazwa błędu: jego treść może zawierać kawałek pliku.
        msg = f"Sekretu {path} nie da się odczytać ({type(exc).__name__})"
        raise ConfigurationError(msg) from None
    if not value:
        msg = f"Sekret {path} jest pusty"
        raise ConfigurationError(msg)
    return SecretStr(value)


def write_secrets(values: Mapping[Path, SecretStr]) -> None:
    """Zapisuje sekrety w plikach, które może czytać tylko właściciel.

    Najpierw powstają wszystkie nowe pliki obok starych, a dopiero potem zmieniają nazwy. Nieudany
    zapis, np. przy pełnym dysku, zostawia więc stare wartości i nie miesza ich z nowymi.
    """
    drafts: list[tuple[Path, Path]] = []
    try:
        for path, value in values.items():
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            # mkstemp od początku daje prawa 0600.
            descriptor, draft = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
            drafts.append((Path(draft), path))
            with os.fdopen(descriptor, "w", encoding="utf-8") as out:
                out.write(value.get_secret_value())
                out.flush()
                os.fsync(out.fileno())
        for draft_path, path in drafts:
            draft_path.replace(path)
    finally:
        for draft_path, _ in drafts:
            draft_path.unlink(missing_ok=True)


__all__ = ["read_secret", "write_secrets"]
