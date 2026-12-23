"""Strażnik (moduł krytyczny): puls bota, własne limity, awaryjne zamknięcie pozycji."""

from aurex_bots.watchdog.channel import Channel, Command, Pulse, SqliteChannel, obey, send_blocks
from aurex_bots.watchdog.guard import AccountGuard, AccountView, GuardUnavailableError
from aurex_bots.watchdog.service import (
    WATCHDOG_DRAWDOWN,
    Alert,
    Watchdog,
    WatchdogConfig,
    load_watchdog_config,
)

__all__ = [
    "WATCHDOG_DRAWDOWN",
    "AccountGuard",
    "AccountView",
    "Alert",
    "Channel",
    "Command",
    "GuardUnavailableError",
    "Pulse",
    "SqliteChannel",
    "Watchdog",
    "WatchdogConfig",
    "load_watchdog_config",
    "obey",
    "send_blocks",
]
