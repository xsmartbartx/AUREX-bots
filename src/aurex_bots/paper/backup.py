"""Kopia plików bota robiona w trakcie jego pracy."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

from aurex_bots.core import Clock, ConfigurationError
from aurex_bots.ledger import Ledger
from aurex_bots.paper.session import CHANNEL_FILE

_LEDGERS = ("ledger.sqlite", "watchdog.sqlite")
#: Kolejność ma znaczenie: późniejszy plik może wiedzieć więcej niż wcześniejszy, a nigdy
#: odwrotnie. Bot po starcie dopisuje do dziennika wykonania, które zna giełda i zlecenia.
_FILES = (*_LEDGERS, "orders.sqlite", "venue.sqlite", CHANNEL_FILE)


def backup_bot(directory: Path, out: Path, clock: Clock) -> Path:
    """Zapisuje kopię w ``out/<czas UTC>`` i sprawdza w niej łańcuch skrótów dzienników.

    Katalog pojawia się pod ostateczną nazwą dopiero wtedy, gdy kopia jest kompletna.
    """
    if not (directory / "ledger.sqlite").is_file():
        msg = f"Brak dziennika bota w {directory}"
        raise ConfigurationError(msg)
    target = out / f"{clock.now():%Y%m%dT%H%M%SZ}"
    if target.exists():
        msg = f"Kopia {target} już istnieje"
        raise ConfigurationError(msg)
    partial = target.with_suffix(".niepelna")
    partial.mkdir(parents=True)
    for name in _FILES:
        source = directory / name
        if source.is_file():
            with (
                closing(sqlite3.connect(f"{source.resolve().as_uri()}?mode=ro", uri=True)) as live,
                closing(sqlite3.connect(partial / name)) as copy,
            ):
                live.backup(copy)
    for name in _LEDGERS:
        if (partial / name).is_file():
            with Ledger(partial / name, clock) as ledger:
                ledger.verify()
    return partial.rename(target)


__all__ = ["backup_bot"]
