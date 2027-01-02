"""Strażnik bota na akcje: sam czyta konto w Alpace i nie ufa temu, co mówi bot.

Od strażnika bota na krypto różni się tym, że konto wycenia Alpaca, pozycji jest wiele, a giełda
bywa zamknięta. Stop-lossy leżą w Alpace i działają bez bota, więc na ciszę strażnik reaguje
wolniej. Brak stop-lossa liczy tylko w godzinach sesji, bo poza nimi stop i tak nie zadziała.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Self

from aurex_bots.core import Clock, KillSwitchLevel, Severity
from aurex_bots.core.config import load_yaml
from aurex_bots.core.money import ZERO
from aurex_bots.integration.alpaca import AlpacaError, AlpacaOrder, AlpacaTradingClient
from aurex_bots.ledger import BufferedBotLedger, Ledger
from aurex_bots.stocks.book import whole
from aurex_bots.stocks.liquidation import is_closing
from aurex_bots.stocks.lock import WATCHDOG_LOCK, ProcessLock
from aurex_bots.stocks.release import CHANNEL_FILE, WATCHDOG_FILE
from aurex_bots.watchdog import (
    Alert,
    BaseWatchdog,
    Command,
    GuardUnavailableError,
    Situation,
    SqliteChannel,
    WatchdogLimits,
)


def load_stock_watchdog(path: Path) -> WatchdogLimits:
    return WatchdogLimits.model_validate(load_yaml(path, what="strażnika akcji"))


@contextmanager
def _as_unavailable() -> Iterator[None]:
    try:
        yield
    except AlpacaError as exc:
        raise GuardUnavailableError(str(exc)) from exc


class StockGuard:
    """Umie patrzeć, anulować i zamykać. Zlecenia kupna złożyć nie umie."""

    def __init__(self, client: AlpacaTradingClient) -> None:
        self._client = client
        self._sent = ""
        #: Czy w ostatnim odczycie trwała sesja i czy konto przyjmowało zlecenia.
        self.is_open = False
        self.suspended = False
        self.has_orders = False

    def situation(self) -> Situation:
        with _as_unavailable():
            self.is_open = self._client.clock().is_open
            account = self._client.account()
            self.suspended = account.trade_suspended_by_user
            # Zlecenia przed pozycjami: stop, który wykona się pomiędzy, znika razem z pozycją.
            orders = self._working()
            positions = self._client.positions()
        self.has_orders = bool(orders)
        covered: dict[str, Decimal] = {}
        for order in orders:
            # Stop z OTO w stanie ``held`` czeka na pełne wykonanie wejścia i nie chroni.
            if order.type == "stop" and order.side == "sell" and order.status != "held":
                covered[order.symbol] = covered.get(order.symbol, ZERO) + order.remaining
        bare = {p.symbol for p in positions if abs(whole(p.qty)) - covered.get(p.symbol, ZERO) >= 1}
        return Situation(
            open_position=bool(positions),
            entries=sum(o.side == "buy" for o in orders),
            unprotected=frozenset(bare) if self.is_open else frozenset(),
            equity=account.equity,
            exposure=sum((abs(p.market_value or ZERO) for p in positions), start=ZERO),
        )

    def cancel_entries(self) -> None:
        with _as_unavailable():
            for order in self._working():
                if order.side == "buy":
                    self._client.cancel(order.id)

    def close_position(self, key: str) -> None:
        if key == self._sent:
            return
        with _as_unavailable():
            waiting = is_closing(self._client.positions(), self._client.open_orders())
            if self.is_open or not waiting:
                self._client.close_all()
        self._sent = key

    def suspend(self) -> None:
        """Blokuje nowe zlecenia na koncie, tak jak ``stocks kill``."""
        with _as_unavailable():
            self._client.suspend_trading(suspended=True)

    def _working(self) -> list[AlpacaOrder]:
        return [o for top in self._client.open_orders() for o in top.flat() if not o.is_final]


class StockWatchdog(BaseWatchdog):
    def __init__(
        self,
        *,
        bot_id: str,
        limits: WatchdogLimits,
        client: AlpacaTradingClient,
        clock: Clock,
        directory: Path,
        alert: Callable[[Alert], None],
    ) -> None:
        client.account()  # złe klucze mają zatrzymać start, a nie wyglądać jak awaria Alpaki
        directory.mkdir(parents=True, exist_ok=True)
        self.bot_id = bot_id
        self._lock = ProcessLock(
            directory / WATCHDOG_LOCK, busy=f"Strażnik bota {bot_id} już działa w {directory}"
        )
        self._file = SqliteChannel(directory / CHANNEL_FILE)
        self.ledger = Ledger(directory / WATCHDOG_FILE, clock)
        self.journal = BufferedBotLedger(self.ledger, bot_id, clock)
        self._stocks = StockGuard(client)
        super().__init__(
            bot_id=bot_id,
            config=limits,
            guard=self._stocks,
            channel=self._file,
            journal=self.journal,
            clock=clock,
            alert=alert,
        )
        self._tried_at = clock.now()
        #: Ostatni odczyt konta.
        self.last: Situation | None = None

    def _measure(self, now: datetime) -> Situation:
        pause, self._tried_at = now - self._tried_at, now
        try:
            self.last = self._stocks.situation()
        except GuardUnavailableError:
            # Bez Alpaki bot też nie może pracować, więc jej przerwa nie wlicza się do ciszy.
            # Licznika nie zerujemy: przy rwącym się łączu martwy bot nigdy by nie wyszedł na jaw.
            self._heard_at = min(now, self._heard_at + pause)
            raise
        return self.last

    def _unprotected_level(self) -> KillSwitchLevel:
        """Żywy bot sam odtwarza stopy, więc wystarczy wstrzymać zakupy i zawołać właściciela."""
        return KillSwitchLevel.PAUSE_ACCOUNT if self.bot_works() else KillSwitchLevel.FLATTEN

    def _no_stop(self, names: Sequence[str]) -> str:
        return f"bez pełnego stop-lossa: {', '.join(names)}"

    def _check_stops(
        self, situation: Situation, now: datetime
    ) -> list[tuple[KillSwitchLevel, str]]:
        found = super()._check_stops(situation, now)
        if self._stocks.is_open:
            message = found[0][1] if found else ""
            ended = "każda pozycja ma znowu stop-loss"
            self._condition("stops", message, active=bool(found), ended=ended)
        return found

    def _enforce(self, situation: Situation, now: datetime) -> None:
        super()._enforce(situation, now)
        flattening = self.kill_switch.account_level is KillSwitchLevel.FLATTEN
        if not flattening or situation.open_position or self._stocks.suspended:
            return
        if self._stocks.has_orders:
            return
        # Wyłącznik przy zamkniętej giełdzie nie mógł zablokować konta, bo zlecenia zamykające
        # musiały się jeszcze wykonać. Puste konto blokuje dopiero strażnik.
        try:
            self._stocks.suspend()
        except GuardUnavailableError as exc:
            self._condition("suspend", f"nie udało się zablokować konta: {exc}", active=True)
            return
        self._condition("suspend", "konto nie jest zablokowane", active=False)
        self._report(Severity.WARN, "suspended", "konto puste, nowe zlecenia zablokowane w Alpace")

    def forward(self, command: Command) -> None:
        """Blokada od właściciela: strażnik zna ją od razu, a do bota idzie kanałem.

        Zgłasza błąd zapisu w kanale, ale sam pilnuje blokady także wtedy.
        """
        self._engage(command)
        self._file.send_command(command)

    def record(self, severity: Severity, message: str) -> None:
        """Start i zatrzymanie strażnika."""
        self.journal.record_alert("watchdog", severity, message)

    def close(self) -> None:
        self.journal.flush()
        self.ledger.close()
        self._file.close()
        self._lock.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


__all__ = ["StockGuard", "StockWatchdog", "load_stock_watchdog"]
