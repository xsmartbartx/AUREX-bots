"""Bot paper w sztucznym czasie; wspólny dla testów sesji i strażnika."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from aurex_bots.core import Candle, FixedClock, IntentAction, Quote
from aurex_bots.paper import PaperConfig, PaperSession
from aurex_bots.strategies import Proposal, StrategyContext
from tests import factories as f
from tests.unit.execution.helpers import costs

START = datetime(2026, 1, 1, tzinfo=UTC)
DAY = timedelta(days=1)
OPEN = Proposal(action=IntentAction.OPEN, rationale="test", stop_loss=Decimal(90_000))
CLOSE = Proposal(action=IntentAction.CLOSE, rationale="test")
BOT = "trend-btc-01"
CONFIG = PaperConfig(
    bot=f.bot(instruments=["BTCUSD"]),
    instrument=f.instrument(),
    policy=f.policy(),
    costs=costs(),
    starting_cash=Decimal(10_000),
    adv_notional=Decimal(1_000_000_000),
)


class Scripted:
    """Strategia, która proponuje to, co każe test, i zapamiętuje, co jej powiedziano."""

    name = "time_series_momentum"
    version = "0.1.0"
    interval = 86_400
    warmup = 1

    def __init__(self) -> None:
        self.next: Proposal | None = None
        self.seen: list[StrategyContext] = []

    def on_candle(self, candle: Candle, context: StrategyContext) -> Proposal | None:
        self.seen.append(context)
        return self.next


class Rig:
    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.clock = FixedClock(START + timedelta(hours=1))
        self.history: list[Candle] = []
        self.price = Decimal(100_000)
        self.size = Decimal(10)
        self.start()

    def start(self, history: Sequence[Candle] = ()) -> PaperSession:
        """Nowy proces na tych samych plikach."""
        self.strategy = Scripted()
        self.session = PaperSession(
            CONFIG,
            strategy=self.strategy,
            clock=self.clock,
            directory=self.directory,
            history=history,
        )
        return self.session

    def restart(self) -> PaperSession:
        self.session.close()
        return self.start(self.history)

    def tick(self, price: int | None = None, *, after: timedelta = timedelta(seconds=1)) -> None:
        if price is not None:
            self.price = Decimal(price)
        self.clock.advance(after)
        self.session.on_quote(self.quote())

    def quote(self) -> Quote:
        return Quote(
            instrument_id=f.BTC,
            bid=self.price,
            ask=self.price,
            bid_size=self.size,
            ask_size=self.size,
            received_at=self.clock.now(),
        )

    def day(self, proposal: Proposal | None = None) -> None:
        """Kończy dobę: kwotowanie tuż po północy, zamknięta świeca i dwa kwotowania."""
        start = self.clock.now().replace(hour=0, minute=0, second=0, microsecond=0)
        self.tick(after=start + DAY - self.clock.now())
        candle = self.candle(start)
        self.history.append(candle)
        self.strategy.next = proposal
        self.session.on_candle(candle)
        self.tick()
        self.tick()

    def candle(self, start: datetime) -> Candle:
        return Candle(
            instrument_id=f.BTC,
            interval=86_400,
            start=start,
            open=self.price,
            high=self.price,
            low=self.price,
            close=self.price,
            volume=Decimal(1),
        )

    @property
    def position(self) -> Decimal:
        return self.session.venue.state().position

    def kinds(self) -> list[str]:
        return [e.kind.value for e in self.session.ledger.events()]
