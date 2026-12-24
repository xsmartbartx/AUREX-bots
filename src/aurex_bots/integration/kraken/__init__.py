"""Adapter Krakena: publiczne REST i WebSocket v2 (dane rynkowe, bez kluczy).

Handel przez Krakena pójdzie przez adapter NautilusTradera (ADR-B05); ten pakiet
dostarcza dane do historii, kalibracji kosztów i monitorowania świeżości.
"""

from aurex_bots.integration.kraken.errors import (
    KrakenApiError,
    KrakenError,
    KrakenParseError,
    KrakenTransportError,
)
from aurex_bots.integration.kraken.futures import KrakenFuturesClient
from aurex_bots.integration.kraken.parsers import KrakenPair, OhlcPage, TradesPage
from aurex_bots.integration.kraken.rest import KrakenRestClient
from aurex_bots.integration.kraken.symbols import VENUE, instrument_id_for, ws_symbol_for
from aurex_bots.integration.kraken.ws import Connected, Disconnected, KrakenWsClient
from aurex_bots.integration.kraken.ws_messages import Subscription

__all__ = [
    "VENUE",
    "Connected",
    "Disconnected",
    "KrakenApiError",
    "KrakenError",
    "KrakenFuturesClient",
    "KrakenPair",
    "KrakenParseError",
    "KrakenRestClient",
    "KrakenTransportError",
    "KrakenWsClient",
    "OhlcPage",
    "Subscription",
    "TradesPage",
    "instrument_id_for",
    "ws_symbol_for",
]
