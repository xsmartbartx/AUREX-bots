"""Blokada pliku: jeden bot i jeden strażnik na katalog, a zdjęcie blokady tylko bez nich."""

from __future__ import annotations

import fcntl
from pathlib import Path

from aurex_bots.core import ConfigurationError

BOT_LOCK = "bot.lock"
WATCHDOG_LOCK = "watchdog.lock"


class ProcessLock:
    """System zwalnia blokadę sam, gdy proces się kończy, także po awarii."""

    def __init__(self, path: Path, *, busy: str) -> None:
        """``busy``: komunikat, gdy blokadę trzyma inny proces."""
        self._file = path.open("w")
        try:
            fcntl.flock(self._file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self._file.close()
            raise ConfigurationError(busy) from None

    def close(self) -> None:
        self._file.close()


__all__ = ["BOT_LOCK", "WATCHDOG_LOCK", "ProcessLock"]
