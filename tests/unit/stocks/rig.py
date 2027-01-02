"""Bot na akcje z atrapą Alpaki i sterowanym zegarem, wspólny dla kilku plików testów."""

from __future__ import annotations

import math
from collections.abc import Collection, Mapping, Sequence
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from typing import ClassVar
from zoneinfo import ZoneInfo

import numpy as np

from aurex_bots.core import FixedClock, KillSwitchLevel, Lifecycle
from aurex_bots.core.enums import Initiator
from aurex_bots.ledger import EventKind
from aurex_bots.processing.stock_panel import BoolArray, StockPanel
from aurex_bots.stocks import CHANNEL_FILE, StockBot, StockBotPlan, StockData
from aurex_bots.strategies.stocks import EntryScan, StockDecision, StockEntry, StockHoldings
from aurex_bots.watchdog import Command, SqliteChannel
from tests import factories as f
from tests.unit.stock_panels import FIRST, panel
from tests.unit.stocks.fake_alpaca import FakeAlpaca, FakeTime

NEW_YORK = ZoneInfo("America/New_York")
#: Poniedziałek; wcześniej jest dziesięć sesji historii.
MONDAY = date(2024, 1, 15)
TUESDAY, WEDNESDAY = MONDAY + timedelta(days=1), MONDAY + timedelta(days=2)
SYMBOLS = ("AAA", "BBB", "BRK.B")
LIMITS = {
    "bot_daily_loss_pct": 5,
    "account_daily_loss_pct": 6,
    "bot_max_drawdown_pct": 20,
    "account_max_drawdown_pct": 25,
    "max_effective_leverage": 1,
    "max_instrument_exposure_pct": 10,
    "price_band_pct": 2,
    "max_data_age_seconds": 5,
    "reconciliation_tolerance_seconds": 60,
}


class Script:
    """Decyzje według dnia handlu: ``+AAA 0.1`` kupno ze stopem 10% niżej, ``-AAA`` sprzedaż.

    ``?AAA`` to sygnał, dla którego w portfelu nie ma miejsca.
    """

    name: ClassVar[str] = "script"
    version: ClassVar[str] = "0.1.0"
    warmup = 1

    def __init__(self, steps: Mapping[date, Sequence[str]]) -> None:
        self.steps = steps
        self.day = MONDAY
        self.symbols: tuple[str, ...] = ()
        self.seen: list[StockHoldings] = []
        self.rising_market = True
        self.scans = True

    def prepare(self, prices: StockPanel, eligible: BoolArray) -> Script:
        self.symbols = prices.symbols
        return self

    def decide(self, row: int, holdings: StockHoldings) -> StockDecision:
        self.seen.append(holdings)
        exits, entries, found = {}, [], []
        for step in self.steps.get(self.day, ()):
            symbol, _, stop = step[1:].partition(" ")
            column = self.symbols.index(symbol)
            if step.startswith("-"):
                if column in holdings.held:
                    exits[column] = "scenariusz"
            elif column not in holdings.held:
                found.append(column)
                if step.startswith("+") and self.rising_market:
                    entries.append(StockEntry(column, float(stop), "scenariusz"))
        scan = EntryScan(self.rising_market, len(self.symbols), tuple(found))
        return StockDecision(exits, tuple(entries), scan if self.scans else None)


class Rig:
    def __init__(
        self, directory: Path, steps: Mapping[date, Sequence[str]], *, waiting: bool = False
    ) -> None:
        """``waiting``: zostaw pauzę pierwszego startu, zamiast zdejmować ją jak właściciel."""
        self.directory = directory
        self.alpaca = FakeAlpaca()
        self.clock = FixedClock(datetime(2024, 1, 15, 13, 0, tzinfo=UTC))
        self.strategy = Script(steps)
        self.missing_sessions = 0
        #: Spółka bez ceny z ostatniej sesji.
        self.unpriced: str | None = None
        self.loads: list[tuple[date, frozenset[str]]] = []
        for symbol in SYMBOLS:
            self.alpaca.quote(symbol, "100")
        self._move(MONDAY, "08:00")
        self.bot = self.start()
        if not waiting:
            self.bot.host.kill_switch.resume_bot(
                "stocks-test",
                initiator=Initiator.USER_CONSOLE,
                reauthenticated=True,
                reason="zgoda na pierwszy start",
            )

    def start(self, **bot: object) -> StockBot:
        config = {
            "bot_id": "stocks-test",
            "strategy": "script",
            "venue": "ALPACA",
            "account": "paper",
            "instruments": ["SPY"],
            "lifecycle": Lifecycle.PAPER,
            "risk": {
                "risk_per_trade_pct": "0.5",
                "daily_loss_limit_pct": 5,
                "max_drawdown_pct": 20,
                "max_effective_leverage": 1,
                "max_orders_per_minute": 10,
            },
        }
        plan = StockBotPlan(
            bot=f.bot(**{**config, **bot}),
            policy=f.policy(**LIMITS),
            strategy=self.strategy,
            entry_limit_pct=Decimal(1),
            fee_rate=Decimal("0.00003"),
        )
        return StockBot(
            plan,
            trading=self.alpaca.trading(FakeTime()),
            data=self.alpaca.data(FakeTime()),
            load=self._load,
            clock=self.clock,
            directory=self.directory,
            sleep=lambda _s: None,
        )

    def restart(self) -> None:
        self.bot.close()
        self.bot = self.start()

    def _load(self, day: date, held: Collection[str]) -> StockData:
        self.loads.append((day, frozenset(held)))
        self.strategy.day = day
        days = (FIRST + timedelta(days=i) for i in range((day - FIRST).days))
        count = sum(d.weekday() < 5 for d in days) - self.missing_sessions
        last = {s: math.nan if s == self.unpriced else 100.0 for s in SYMBOLS}
        prices = panel({s: [*[100.0] * (count - 1), last[s]] for s in SYMBOLS})
        return StockData(prices, ~np.isnan(prices.close))

    def _move(self, day: date, at: str) -> None:
        now = datetime.combine(day, time.fromisoformat(at), tzinfo=NEW_YORK).astimezone(UTC)
        if now.astimezone(NEW_YORK).date() > self.alpaca.now.astimezone(NEW_YORK).date():
            self.alpaca.expire_day_orders()
        self.clock.set(now)
        self.alpaca.now = now
        self.alpaca.is_open = day.weekday() < 5 and "09:30" <= at < "16:00"

    def at(self, day: date, *times: str) -> None:
        for moment in times:
            self._move(day, moment)
            self.alpaca.match()
            self.bot.tick()

    def stops(self, symbol: str = "AAA") -> list[tuple[Decimal, Decimal]]:
        """Działające stop-lossy: liczba akcji i cena."""
        return [
            (Decimal(o["qty"]), Decimal(o["stop_price"]))
            for o in self.alpaca.live(symbol)
            if o["type"] == "stop" and o["status"] != "held"
        ]

    def sent(self, side: str) -> list[str]:
        return [o["symbol"] for o in self.alpaca.orders if o["side"] == side]

    def report(self) -> dict[str, object] | None:
        """Niezerowe pola zapisu o wejściach z ostatniej sesji."""
        [*_, last] = self.bot.ledger.events(EventKind.SESSION)
        found = last.body.get("entries")
        return None if found is None else {k: v for k, v in found.items() if v}

    def alerts(self) -> list[str]:
        return [e.body["message"] for e in self.bot.ledger.events(EventKind.ALERT)]


def flatten_command(rig: Rig) -> Command:
    return Command(
        command_id="halt-1",
        bot_id="stocks-test",
        level=KillSwitchLevel.FLATTEN,
        trigger="test",
        initiator=Initiator.USER_CONSOLE,
        issued_at=rig.clock.now(),
    )


def order_flatten(rig: Rig) -> None:
    """To, co ``stocks kill`` wysyła działającemu botowi."""
    with SqliteChannel(rig.directory / CHANNEL_FILE) as channel:
        channel.send_command(flatten_command(rig))
