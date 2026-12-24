"""Strażnik (moduł krytyczny): puls bota, własne limity, awaryjne zamknięcie pozycji."""

from aurex_bots.watchdog.channel import (
    UNREADABLE,
    Channel,
    Command,
    Pulse,
    SqliteChannel,
    obey,
    send_blocks,
)
from aurex_bots.watchdog.guard import (
    AccountCloser,
    AccountGuard,
    AccountView,
    GuardUnavailableError,
)
from aurex_bots.watchdog.service import (
    WATCHDOG_DRAWDOWN,
    Alert,
    BaseWatchdog,
    Situation,
    Watchdog,
    WatchdogConfig,
    WatchdogLimits,
    load_watchdog_config,
)

__all__ = [
    "UNREADABLE",
    "WATCHDOG_DRAWDOWN",
    "AccountCloser",
    "AccountGuard",
    "AccountView",
    "Alert",
    "BaseWatchdog",
    "Channel",
    "Command",
    "GuardUnavailableError",
    "Pulse",
    "Situation",
    "SqliteChannel",
    "Watchdog",
    "WatchdogConfig",
    "WatchdogLimits",
    "load_watchdog_config",
    "obey",
    "send_blocks",
]
