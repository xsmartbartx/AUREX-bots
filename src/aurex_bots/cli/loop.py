"""Pętla programów, które co kilkadziesiąt sekund pytają Alpakę: bota na akcje i strażnika."""

from __future__ import annotations

import signal
from collections.abc import Callable, Iterator
from contextlib import contextmanager

from aurex_bots.cli.context import Context
from aurex_bots.core import ConfigurationError
from aurex_bots.integration.alpaca import AlpacaApiError, AlpacaError

_NAP_S = 1.0
_UNAUTHORIZED = 401


def run_loop(
    ctx: Context,
    step: Callable[[], str],
    *,
    every_s: float,
    seconds: float | None,
    between: Callable[[], bool | None] = lambda: None,
    until: Callable[[], str | None] = lambda: None,
) -> str:
    """Woła ``step`` i wypisuje jego stan, gdy się zmieni. Zwraca powód zakończenia.

    Zatrzymanie czeka na koniec kroku, żeby nie urwać zlecenia. ``between`` działa co sekundę, a
    ``True`` od niego zaczyna następny krok od razu. ``until`` zwraca powód, gdy pora skończyć.
    """
    deadline = None if seconds is None else ctx.monotonic() + seconds
    reported = ""
    with _stop_signals() as stopped:
        while not stopped:
            try:
                status = step()
            except (AlpacaError, ConfigurationError) as exc:
                if isinstance(exc, AlpacaApiError) and exc.status == _UNAUTHORIZED:
                    raise  # bez nowych kluczy żadna kolejna próba się nie uda
                status = f"Błąd: {exc}. Próbuję dalej."
            if status != reported:
                reported = status
                ctx.echo(f"{ctx.clock.now():%d.%m %H:%M:%S} UTC {status}")
            following = ctx.monotonic() + every_s
            while not stopped and ctx.monotonic() < following:
                hurry = between()
                if (ending := until()) is not None:
                    return ending
                if deadline is not None and ctx.monotonic() >= deadline:
                    return "koniec zaplanowanego czasu"
                if hurry:
                    break
                ctx.sleep(_NAP_S)
    return "zatrzymany ręcznie"


@contextmanager
def _stop_signals() -> Iterator[list[int]]:
    """Lista niepusta po Ctrl+C albo po poleceniu zatrzymania od systemu."""
    received: list[int] = []
    signals = (signal.SIGINT, signal.SIGTERM)
    before = [signal.signal(s, lambda number, _frame: received.append(number)) for s in signals]
    try:
        yield received
    finally:
        for number, handler in zip(signals, before, strict=True):
            signal.signal(number, handler)


__all__ = ["run_loop"]
