"""Zależności komend i odczyt konfiguracji wspólny dla kilku z nich."""

from __future__ import annotations

import getpass
import json
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import TextIO

import httpx

from aurex_bots.core import (
    Clock,
    ConfigurationError,
    Instrument,
    SystemClock,
    load_fee_schedule,
)
from aurex_bots.integration.alpaca import (
    DATA_URL,
    PAPER_URL,
    AlpacaDataClient,
    AlpacaHttp,
    AlpacaKeys,
    AlpacaTradingClient,
)
from aurex_bots.integration.kraken import (
    KrakenFuturesClient,
    KrakenRestClient,
    KrakenWsClient,
    Subscription,
)
from aurex_bots.integration.kraken.parsers import parse_asset_pairs
from aurex_bots.processing import CostModel, build_cost_model, load_cost_assumptions


def _paper_account(keys: AlpacaKeys | None) -> AlpacaTradingClient:
    return AlpacaTradingClient(AlpacaHttp(base_url=PAPER_URL, keys=keys))


def _stock_data(keys: AlpacaKeys | None) -> AlpacaDataClient:
    return AlpacaDataClient(AlpacaHttp(base_url=DATA_URL, keys=keys))


@dataclass
class Context:
    """Zależności komend; testy podmieniają zegar, klienta REST i wyjście."""

    clock: Clock = field(default_factory=SystemClock)
    rest_factory: Callable[[], KrakenRestClient] = KrakenRestClient
    futures_factory: Callable[[], KrakenFuturesClient] = KrakenFuturesClient
    ws_factory: Callable[[Sequence[Subscription]], KrakenWsClient] = KrakenWsClient
    trading_factory: Callable[[AlpacaKeys | None], AlpacaTradingClient] = _paper_account
    data_factory: Callable[[AlpacaKeys | None], AlpacaDataClient] = _stock_data
    #: Podstawiany w testach kanałów alertów; ``None`` oznacza prawdziwą sieć.
    alert_transport: httpx.BaseTransport | None = None
    out: TextIO = field(default_factory=lambda: sys.stdout)
    ask: Callable[[str], str] = input
    #: Czy przy klawiaturze siedzi człowiek, a nie skrypt podający odpowiedzi.
    interactive: Callable[[], bool] = field(default_factory=lambda: sys.stdin.isatty)
    #: Pytanie, na które odpowiedzi nie widać na ekranie.
    ask_secret: Callable[[str], str] = getpass.getpass
    sleep: Callable[[float], None] = time.sleep
    monotonic: Callable[[], float] = time.monotonic

    def echo(self, text: str = "") -> None:
        print(text, file=self.out, flush=True)


def load_market(
    instrument_id: str, *, pairs: Path, fees: Path, assumptions: Path
) -> tuple[Instrument, CostModel]:
    """Reguły handlu i model kosztów jednego instrumentu z zapisanych plików."""
    schedule = load_fee_schedule(fees)
    raw = json.loads(pairs.read_text(encoding="utf-8"), parse_float=Decimal)
    instruments = {
        p.instrument.instrument_id: p.instrument for p in parse_asset_pairs(raw, fees=schedule)
    }
    costs = {a.instrument_id: a for a in load_cost_assumptions(assumptions)}
    if instrument_id not in instruments or instrument_id not in costs:
        msg = f"Brak reguł handlu albo założeń kosztowych dla {instrument_id}"
        raise ConfigurationError(msg)
    return instruments[instrument_id], build_cost_model(costs[instrument_id], schedule)


__all__ = ["Context", "load_market"]
