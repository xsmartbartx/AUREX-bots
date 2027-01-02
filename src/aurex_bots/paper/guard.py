"""Strażnik przy giełdzie na niby: osobny proces na tym samym pliku ``venue.sqlite``."""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Self

from aurex_bots.core import (
    Clock,
    Instrument,
    Order,
    OrderSide,
    OrderStatus,
    OrderType,
    Quote,
)
from aurex_bots.core.money import ZERO
from aurex_bots.execution import PaperVenue
from aurex_bots.ledger import BufferedBotLedger, Ledger
from aurex_bots.paper.session import CHANNEL_FILE, PaperConfig, open_venue
from aurex_bots.watchdog import (
    AccountView,
    Alert,
    GuardUnavailableError,
    SqliteChannel,
    Watchdog,
    WatchdogConfig,
)

#: Zamknięcie ma się wykonać, więc limit jest daleko od rynku; chroni tylko przed absurdem.
_CLOSE_BAND = Decimal("0.05")


class PaperGuard:
    """Spełnia ``AccountGuard``. Składa wyłącznie sprzedaż ``reduce_only``."""

    def __init__(
        self, venue: PaperVenue, *, bot_id: str, instrument: Instrument, clock: Clock
    ) -> None:
        self._venue = venue
        self._bot_id = bot_id
        self._instrument = instrument
        self._clock = clock
        self.quote: Quote | None = None

    def view(self) -> AccountView:
        state = self._venue.state()
        sells = [o for o in state.open_orders if o.side is OrderSide.SELL]
        stops = [o for o in sells if o.type is OrderType.STOP_MARKET]
        return AccountView(
            as_of=state.as_of,
            cash=state.cash,
            position=state.position,
            protected=sum((o.remaining for o in stops), start=ZERO),
            entries=len(state.open_orders) - len(sells),
        )

    def cancel_entries(self) -> None:
        for order in self._venue.state().open_orders:
            if order.side is OrderSide.BUY:
                self._venue.cancel(order.client_order_id)

    def close_position(self, key: str) -> None:
        client_order_id = Order.emergency_id_for(key)
        if self._venue.order(client_order_id) is not None:
            return
        if self.quote is None:
            msg = "strażnik nie ma ceny, po której mógłby zamknąć pozycję"
            raise GuardUnavailableError(msg)
        for order in self._venue.state().open_orders:
            self._venue.cancel(order.client_order_id)
        quantity = self._instrument.floor_quantity(self._venue.state().position)
        if quantity < self._instrument.min_quantity:
            return
        self._venue.submit(
            Order(
                client_order_id=client_order_id,
                bot_id=self._bot_id,
                decision_id=client_order_id,
                instrument_id=self._instrument.instrument_id,
                side=OrderSide.SELL,
                type=OrderType.LIMIT,
                quantity=quantity,
                price=self._instrument.round_price(self.quote.bid * (1 - _CLOSE_BAND), up=False),
                reduce_only=True,
                status=OrderStatus.SUBMITTED,
                created_at=self._clock.now(),
            )
        )


class PaperWatchdog:
    """Składa strażnika dla bota z podanego katalogu."""

    def __init__(
        self,
        config: PaperConfig,
        limits: WatchdogConfig,
        *,
        clock: Clock,
        directory: Path,
        alert: Callable[[Alert], None],
    ) -> None:
        directory.mkdir(parents=True, exist_ok=True)
        bot_id = config.bot.bot_id
        self.venue = open_venue(config, directory, clock)
        self.guard = PaperGuard(
            self.venue, bot_id=bot_id, instrument=config.instrument, clock=clock
        )
        self._channel = SqliteChannel(directory / CHANNEL_FILE)
        self.ledger = Ledger(directory / "watchdog.sqlite", clock)
        self.journal = BufferedBotLedger(self.ledger, bot_id, clock)
        self.watchdog = Watchdog(
            bot_id=bot_id,
            instrument=config.instrument,
            config=limits,
            guard=self.guard,
            channel=self._channel,
            journal=self.journal,
            clock=clock,
            alert=alert,
        )

    def close(self) -> None:
        self.ledger.close()
        self._channel.close()
        self.venue.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def on_quote(self, quote: Quote) -> None:
        self.guard.quote = quote
        self.watchdog.on_quote(quote)
        # Prawdziwa giełda działa także bez bota. Tę na niby poruszają kwotowania z jednego
        # procesu naraz, bo dwa strumienie wykonywałyby zlecenia dwa razy szybciej.
        if not self.watchdog.bot_works():
            self.venue.on_quote(quote)

    def tick(self) -> None:
        self.watchdog.step()


__all__ = ["PaperGuard", "PaperWatchdog"]
