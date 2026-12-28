"""Alerty i wskaźniki programów bota i strażnika oraz komendy do sprawdzenia kanałów."""

from __future__ import annotations

import argparse
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Self

from aurex_bots.cli.context import Context
from aurex_bots.core import ConfigurationError, KillSwitchLevel
from aurex_bots.core.money import ZERO
from aurex_bots.ledger import Ledger
from aurex_bots.monitoring import (
    TEST_MESSAGE,
    Channel,
    DeliveryError,
    MetricsServer,
    NoChannelsError,
    Notifier,
    Outbox,
    Reading,
    TelegramChannel,
    Urgency,
    load_channels,
)
from aurex_bots.monitoring.messages import Describe
from aurex_bots.paper import PaperConfig, PaperSession, PaperWatchdog
from aurex_bots.platform.secrets import read_secret
from aurex_bots.risk import effective_limits

_HUNDRED = Decimal(100)


@dataclass(slots=True)
class FeedStats:
    disconnects: int = 0
    api_errors: int = 0

    def readings(self) -> list[Reading]:
        return [
            Reading("aurex_stream_disconnects_total", self.disconnects),
            Reading("aurex_api_errors_total", self.api_errors),
        ]


def _channels(ctx: Context, secrets: Path | None, *, optional: bool) -> tuple[Channel, ...]:
    if secrets is None:
        ctx.echo("Alerty wyłączone: nie podano katalogu z sekretami kanałów")
        return ()
    if not optional:
        return load_channels(secrets, transport=ctx.alert_transport)
    try:
        return load_channels(
            secrets,
            transport=ctx.alert_transport,
            skipped=lambda name, why: ctx.echo(f"Alerty, {name}: NIE DZIAŁA ({why})"),
        )
    except (ConfigurationError, OSError) as exc:
        ctx.echo(f"Alerty wyłączone: {exc}")
        return ()


class Observer:
    """Alerty i wskaźniki jednego programu. Ich awaria nigdy nie zatrzymuje pętli handlu."""

    def __init__(
        self,
        ctx: Context,
        *,
        secrets: Path | None,
        metrics: tuple[str, int] | None,
        role: str,
        bot_id: str,
        title: str,
        ledger: Ledger,
        describe: Describe,
        readings: Callable[[], Iterable[Reading]],
        since: datetime,
        optional: bool = False,
    ) -> None:
        """``secrets``: katalog z sekretami kanałów, ``None`` wyłącza alerty.

        ``optional``: brak albo błąd w tym katalogu też tylko wyłącza alerty. Na serwerze program
        startuje sam, a strażnik bez wiadomości jest lepszy niż żaden.

        ``since``: start programu; przy pierwszym użyciu kanału starsze zdarzenia pomija.
        """
        self._ctx = ctx
        self._title = title
        self._readings = readings
        self._broken: set[str] = set()
        self._notifier: Notifier | None = None
        self._server: MetricsServer | None = None
        channels = _channels(ctx, secrets, optional=optional)
        if channels:
            outboxes = [
                Outbox(
                    ledger,
                    bot_id=bot_id,
                    title=title,
                    describe=describe,
                    channel=channel,
                    clock=ctx.clock,
                    since=since,
                )
                for channel in channels
            ]
            self._notifier = Notifier(
                list(zip(outboxes, channels, strict=True)), clock=ctx.clock, report=ctx.echo
            )
            ctx.echo(f"Alerty: {', '.join(self._notifier.names)}")
        if metrics is not None:
            host, port = metrics
            common = {"role": role, "bot": bot_id}
            self._server = MetricsServer(host=host, port=port, common=common)
            ctx.echo(f"Wskaźniki: http://{host}:{self._server.port}/metrics")

    def tick(self) -> None:
        """Co sekundę, z pętli programu."""
        if self._notifier is not None:
            self._guarded("Alerty", self._notifier.poll)
        if self._server is not None:
            self._guarded("Wskaźniki", self._publish)

    def shout(self, text: str) -> None:
        """Alarm, którego dziennik teraz nie przyjmie, więc zwykłą drogą by nie wyszedł."""
        notifier = self._notifier
        if notifier is not None:
            self._guarded("Alerty", lambda: notifier.shout(f"{self._title}\n{text}"))

    def _publish(self) -> None:
        readings = [
            Reading("aurex_updated_timestamp_seconds", self._ctx.clock.now().timestamp()),
            *self._readings(),
        ]
        if self._notifier is not None:
            failing = self._notifier.failing
            readings += [
                Reading("aurex_alert_channel_failing", int(name in failing), {"channel": name})
                for name in self._notifier.names
            ]
        if self._server is not None:
            self._server.update(readings)

    def _guarded(self, what: str, action: Callable[[], None]) -> None:
        try:
            action()
        except Exception as exc:  # monitoring nie może zatrzymać bota
            if what not in self._broken:
                self._broken.add(what)
                self._ctx.echo(f"{what} nie działają ({type(exc).__name__}), bot pracuje dalej")
        else:
            self._broken.discard(what)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        if self._notifier is not None:
            self._guarded("Alerty", self._notifier.close)
        if self._server is not None:
            self._server.close()


# --- wskaźniki -----------------------------------------------------------------------------


def loss_pct(start: Decimal, equity: Decimal) -> Decimal:
    return max(ZERO, (start - equity) / start * _HUNDRED) if start > ZERO else ZERO


def bot_readings(session: PaperSession, config: PaperConfig) -> list[Reading]:
    state = session.venue.state()
    kill_switch = session.host.kill_switch
    level = kill_switch.account_level
    if level is KillSwitchLevel.NONE and kill_switch.is_bot_paused(config.bot.bot_id):
        level = KillSwitchLevel.PAUSE_BOT
    readings = [
        Reading("aurex_position", state.position),
        Reading("aurex_open_orders", len(state.open_orders)),
        Reading("aurex_kill_switch_level", level),
        Reading("aurex_mismatch", int(bool(session.executor.mismatches))),
        Reading("aurex_order_rejections_in_row", session.orders.rejections_in_row()),
    ]
    price, age = session.mid, session.quote_age()
    if price is None or age is None:
        return readings
    exposure = state.position * price * config.instrument.multiplier
    equity = state.cash + exposure
    readings += [
        Reading("aurex_quote_age_seconds", age.total_seconds()),
        Reading("aurex_equity", equity),
        Reading("aurex_exposure", exposure),
    ]
    if session.host.baseline is None or equity <= ZERO:
        return readings
    day_start, peak = session.host.baseline
    limits = effective_limits(config.bot.risk, config.policy.limits)
    max_exposure = config.policy.limits.max_instrument_exposure_pct
    used = {
        "dzienna strata": loss_pct(day_start, equity) / limits.bot_daily_loss_pct,
        "obsunięcie": loss_pct(peak, equity) / limits.bot_max_drawdown_pct,
        "wartość pozycji": exposure / equity * _HUNDRED / max_exposure,
    }
    readings.append(Reading("aurex_day_start_equity", day_start))
    return readings + [Reading("aurex_limit_used_ratio", v, {"limit": k}) for k, v in used.items()]


def watchdog_readings(program: PaperWatchdog) -> list[Reading]:
    readings = [
        Reading("aurex_bot_silence_seconds", program.watchdog.silence().total_seconds()),
        Reading("aurex_kill_switch_level", program.watchdog.kill_switch.account_level),
    ]
    view = program.watchdog.last_view
    if view is not None:
        readings.append(Reading("aurex_position", view.position))
    return readings


# --- komendy -------------------------------------------------------------------------------


def cmd_alerts_test(args: argparse.Namespace, ctx: Context) -> int:
    """Kod 0: wszystkie kanały wysłały, 1: któryś nie działa, 3: nie ma żadnego kanału."""
    broken: list[str] = []

    def skipped(name: str, why: str) -> None:
        broken.append(name)
        ctx.echo(f"{name}: NIE DZIAŁA ({why})")

    try:
        channels = load_channels(args.secrets, transport=ctx.alert_transport, skipped=skipped)
    except NoChannelsError as exc:
        ctx.echo(f"{exc}")
        return 3
    for channel in channels:
        try:
            channel.send(TEST_MESSAGE, Urgency.CRITICAL)
        except DeliveryError as exc:
            skipped(channel.name, str(exc))
        else:
            ctx.echo(f"{channel.name}: wysłano, sprawdź, czy doszło")
    return int(bool(broken))


def cmd_alerts_chats(args: argparse.Namespace, ctx: Context) -> int:
    token = read_secret(args.secrets, "telegram-token")
    if token is None:
        msg = f"Brak pliku {args.secrets / 'telegram-token'}"
        raise ConfigurationError(msg)
    chats = TelegramChannel(token, None, transport=ctx.alert_transport).chats()
    for chat in chats:
        ctx.echo(f"{chat.chat_id}  {chat.name}")
    if not chats:
        ctx.echo("Brak rozmów. Napisz do swojego bota w Telegramie i powtórz komendę.")
    return 0


def metrics_address(text: str) -> tuple[str, int]:
    host, _, port = text.rpartition(":")
    if not host or not port.isdigit():
        msg = "podaj adres jako HOST:PORT, np. 127.0.0.1:9101"
        raise argparse.ArgumentTypeError(msg)
    return host, int(port)


__all__ = [
    "FeedStats",
    "Observer",
    "bot_readings",
    "cmd_alerts_chats",
    "cmd_alerts_test",
    "loss_pct",
    "metrics_address",
    "watchdog_readings",
]
