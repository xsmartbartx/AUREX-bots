"""Punkty odniesienia limitów strat i częstotliwości zleceń, wspólne dla hostów botów."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import datetime, timedelta
from decimal import Decimal

from aurex_bots.core import BotConfig
from aurex_bots.risk import (
    AccountRiskState,
    BotRiskState,
    KillSwitch,
    OpenOrderState,
    PositionState,
)

_RATE_WINDOW = timedelta(minutes=1)


class AccountBook:
    """Pamięta kapitał z początku dnia, szczyt i ostatnie zlecenia; buduje migawki dla ``risk``.

    Bot jest jedyny na swoim subkoncie, więc stan konta i bota liczą się z tych samych kwot.
    """

    def __init__(
        self,
        bot: BotConfig,
        kill_switch: KillSwitch,
        save_baseline: Callable[[datetime, Decimal, Decimal], None],
        *,
        day: tuple[datetime, Decimal] | None = None,
        peak: Decimal = Decimal(0),
        order_times: Iterable[datetime] = (),
    ) -> None:
        self._bot = bot
        self._kill_switch = kill_switch
        self._save = save_baseline
        self._day = day
        self._peak = peak
        self._order_times = list(order_times)

    @property
    def baseline(self) -> tuple[Decimal, Decimal] | None:
        """Kapitał z początku dnia i szczyt, od których liczą się limity strat."""
        return None if self._day is None else (self._day[1], self._peak)

    def order_sent(self, now: datetime) -> None:
        self._order_times.append(now)

    def recent_orders(self, now: datetime) -> int:
        """Ile zleceń złożono w ostatniej minucie."""
        self._order_times = [t for t in self._order_times if now - t < _RATE_WINDOW]
        return len(self._order_times)

    def states(
        self,
        now: datetime,
        equity: Decimal,
        *,
        positions: tuple[PositionState, ...] = (),
        open_orders: tuple[OpenOrderState, ...] = (),
        mismatch_since: datetime | None = None,
    ) -> tuple[AccountRiskState, BotRiskState]:
        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
        if self._day is None or self._day[0] != midnight or equity > self._peak:
            if self._day is None or self._day[0] != midnight:
                self._day = (midnight, equity)
            self._peak = max(self._peak, equity)
            self._save(*self._day, self._peak)
        self.recent_orders(now)
        account = AccountRiskState(
            account_id=self._bot.account,
            equity=equity,
            day_start_equity=self._day[1],
            peak_equity=self._peak,
            kill_level=self._kill_switch.account_level,
            positions=positions,
            open_orders=open_orders,
            reconciliation_mismatch_since=mismatch_since,
        )
        bot_state = BotRiskState(
            bot_id=self._bot.bot_id,
            equity=equity,
            day_start_equity=self._day[1],
            peak_equity=self._peak,
            paused=self._kill_switch.is_bot_paused(self._bot.bot_id),
            recent_order_times=tuple(self._order_times),
        )
        return account, bot_state


__all__ = ["AccountBook"]
