"""Składa jednego bota w trybie paper z gotowych modułów. Bez sieci: ceny podaje wywołujący.

W katalogu bota leżą cztery pliki: ``venue.sqlite`` (giełda na niby), ``orders.sqlite``
(zlecenia według ``execution``), ``ledger.sqlite`` (dziennik) i ``channel.sqlite`` (łącze ze
strażnikiem). Po restarcie sesja odtwarza z nich cały stan: pozycję, stop-loss, blokady,
punkty odniesienia limitów i pamięć strategii.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Self

from aurex_bots.core import (
    BotConfig,
    Candle,
    Clock,
    ConfigurationError,
    Instrument,
    KillSwitchLevel,
    MarketSnapshot,
    Order,
    OrderSide,
    Quote,
)
from aurex_bots.core.enums import Lifecycle
from aurex_bots.execution import Executor, OrderKind, OrderStore, PaperVenue
from aurex_bots.ledger import BotLedger, Ledger
from aurex_bots.processing import CostModel
from aurex_bots.risk import RiskPolicy
from aurex_bots.strategies import Strategy
from aurex_bots.strategy_runtime import BotHost, HostMemory, PastFill
from aurex_bots.watchdog import Pulse, SqliteChannel

CHANNEL_FILE = "channel.sqlite"
_PULSE_EVERY = timedelta(seconds=5)


@dataclass(frozen=True, slots=True)
class PaperConfig:
    bot: BotConfig
    instrument: Instrument
    policy: RiskPolicy
    costs: CostModel
    starting_cash: Decimal
    #: Średni dzienny obrót instrumentu, do modelu poślizgu.
    adv_notional: Decimal


def open_venue(config: PaperConfig, directory: Path, clock: Clock) -> PaperVenue:
    """Giełda na niby z katalogu bota; mogą ją otworzyć bot i strażnik jednocześnie."""
    return PaperVenue(
        directory / "venue.sqlite",
        instrument=config.instrument,
        costs=config.costs,
        clock=clock,
        starting_cash=config.starting_cash,
        adv_notional=config.adv_notional,
    )


class PaperSession:
    def __init__(
        self,
        config: PaperConfig,
        *,
        strategy: Strategy,
        clock: Clock,
        directory: Path,
        history: Sequence[Candle] = (),
    ) -> None:
        """``history``: wszystkie zamknięte świece decyzyjne strategii, od najstarszej.

        Jeśli ostatnia z nich zamknęła się podczas przerwy w pracy, bot podejmie decyzję zaraz
        po pierwszej cenie, chyba że minęła już połowa następnej świecy.
        """
        bot = config.bot
        if bot.lifecycle is not Lifecycle.PAPER:
            msg = f"Bot {bot.bot_id} jest na etapie {bot.lifecycle}, a nie paper"
            raise ConfigurationError(msg)
        directory.mkdir(parents=True, exist_ok=True)
        self._instrument = config.instrument
        self._clock = clock
        self._quote: Quote | None = None
        self.venue = open_venue(config, directory, clock)
        self._bot_id = bot.bot_id
        self._channel = SqliteChannel(directory / CHANNEL_FILE)
        self._pulse_at: datetime | None = None
        self.orders = OrderStore(directory / "orders.sqlite")
        self.ledger = Ledger(directory / "ledger.sqlite", clock)
        self.journal = BotLedger(self.ledger, bot.bot_id, clock)
        self._mirrored = -1
        self._mismatches: tuple[str, ...] = ()
        self.executor = Executor(
            instrument=config.instrument,
            venue=self.venue,
            store=self.orders,
            clock=clock,
            market=self._market,
            on_stop_filled=self._stop_filled,
        )
        # Wykonania, których poprzedni proces nie zdążył przepisać do dziennika.
        self._mirror()
        self.host = BotHost(
            bot=bot,
            instrument=config.instrument,
            strategy=strategy,
            policy=config.policy,
            port=self.executor,
            clock=clock,
            trade_from=clock.now(),
            journal=self.journal,
            memory=self._memory(),
        )
        self._missed = self._missed_candle(history)
        self.host.warm_up(history[:-1] if self._missed else history)
        self.journal.record_started(bot, policy_version=config.policy.version)

    def stop(self, reason: str) -> None:
        """Planowe zatrzymanie: zapisuje powód. Otwarta pozycja zostaje pod stop-lossem."""
        self.journal.record_stopped(reason)
        self._send_pulse(stopped=True)

    def close(self) -> None:
        self._channel.close()
        self.ledger.close()
        self.orders.close()
        self.venue.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    @property
    def instrument_id(self) -> str:
        return self._instrument.instrument_id

    # --- zdarzenia z rynku ---------------------------------------------------------------

    def on_quote(self, quote: Quote) -> None:
        """Nowa cena: giełda na niby, zlecenia, a na końcu limity strat."""
        if quote.instrument_id != self._instrument.instrument_id:
            return
        self._quote = quote
        self.venue.on_quote(quote)
        self.executor.sync()
        self._mirror()
        self.host.on_price()
        self._mirror()
        if self._missed is not None:
            missed, self._missed = self._missed, None
            self.on_candle(missed)

    def on_candle(self, candle: Candle) -> None:
        """Zamknięta świeca decyzyjna; wymaga wcześniejszego kwotowania."""
        self.host.on_candle(candle)
        self._mirror()

    def heartbeat(self) -> None:
        """Co sekundę, także gdy nie ma cen: polecenia strażnika i puls."""
        for command in self._channel.commands(self._bot_id):
            if self.journal.has_command(command.command_id):
                continue
            if command.level is KillSwitchLevel.PAUSE_BOT:
                self.host.kill_switch.pause_bot(
                    self._bot_id, trigger=command.trigger, initiator=command.initiator
                )
            elif command.level > self.host.kill_switch.account_level:
                self.host.kill_switch.engage_account(
                    command.level, trigger=command.trigger, initiator=command.initiator
                )
            self.journal.record_command(
                command.command_id, command.issued_at, command.model_dump(mode="json")
            )
        now = self._clock.now()
        if self._pulse_at is None or now - self._pulse_at >= _PULSE_EVERY:
            self._pulse_at = now
            self._send_pulse()

    @property
    def mid(self) -> Decimal | None:
        return None if self._quote is None else self._quote.mid

    def quote_age(self) -> timedelta | None:
        return None if self._quote is None else self._clock.now() - self._quote.received_at

    # --- wnętrze -------------------------------------------------------------------------

    def _missed_candle(self, history: Sequence[Candle]) -> Candle | None:
        watched_since = self.journal.watched_since()
        if watched_since is None or not history:
            return None
        interval = timedelta(seconds=history[-1].interval)
        closed_at = history[-1].start + interval
        late = self._clock.now() - closed_at
        return history[-1] if closed_at > watched_since and late <= interval / 2 else None

    def _send_pulse(self, *, stopped: bool = False) -> None:
        self._channel.send_pulse(
            Pulse(
                bot_id=self._bot_id,
                sent_at=self._clock.now(),
                level=self.host.kill_switch.account_level,
                rejections_in_row=self.orders.rejections_in_row(),
                mismatches=self._mismatches,
                stopped=stopped,
            )
        )

    def _market(self) -> MarketSnapshot:
        if self._quote is None:
            msg = "Brak kwotowania od startu sesji"
            raise ConfigurationError(msg)
        return MarketSnapshot(
            instrument_id=self._quote.instrument_id,
            bid=self._quote.bid,
            ask=self._quote.ask,
            ts=self._quote.received_at,
        )

    def _stop_filled(self) -> None:
        self.host.on_stop_filled()

    def _mirror(self) -> None:
        """Przepisuje do dziennika nowe wykonania, etapy zleceń i zmiany zgodności."""
        if self.orders.version() != self._mirrored:
            purposes = {}
            for tracked in self.orders.orders():
                purposes[tracked.client_order_id] = tracked.kind.value
                self.journal.record_order(
                    tracked.order,
                    purpose=tracked.kind.value,
                    status=tracked.status,
                    filled=tracked.filled,
                    reason=tracked.reason,
                    mid=self.mid,
                )
            for fill in self.orders.fills():
                foreign = "emergency" if Order.is_emergency_id(fill.client_order_id) else "unknown"
                self.journal.record_fill(fill, purpose=purposes.get(fill.client_order_id, foreign))
            self._mirrored = self.orders.version()
        if self.executor.mismatches != self._mismatches:
            self._mismatches = self.executor.mismatches
            self.journal.record_mismatch(self._mismatches)

    def _memory(self) -> HostMemory:
        baseline = self.journal.baseline()
        past = tuple(
            PastFill(
                at=item.fill.received_ts,
                quantity=item.fill.quantity
                if item.fill.side is OrderSide.BUY
                else -item.fill.quantity,
                is_stop=item.purpose == OrderKind.STOP.value,
            )
            for item in self.journal.fills()
        )
        events = self.journal.kill_switch_events()
        times = self.journal.order_times(self._clock.now() - timedelta(minutes=1))
        if baseline is None:
            return HostMemory(kill_switch_events=events, order_times=times, fills=past)
        return HostMemory(
            day=baseline.day,
            day_start_equity=baseline.day_start_equity,
            peak=baseline.peak,
            kill_switch_events=events,
            order_times=times,
            fills=past,
        )


__all__ = ["PaperConfig", "PaperSession"]
