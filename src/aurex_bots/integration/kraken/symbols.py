"""Nazwy aktywów i par Krakena w konwencji AUREX.

Kraken używa kilku nazw tej samej pary: klucza REST (``XXBTZUSD``), ``altname``
(``XBTUSD``), ``wsname`` (``XBT/USD``) i symbolu WebSocket v2 (``BTC/USD``). U nas
instrument nazywa się jak w WebSocket v2, z dopiskiem giełdy: ``BTC/USD.KRAKEN``.
"""

from __future__ import annotations

from aurex_bots.core.types import make_instrument_id, split_instrument_id

VENUE = "KRAKEN"

#: Historyczne kody Krakena, które WebSocket v2 i reszta świata zapisują inaczej.
_ASSET_ALIASES = {"XBT": "BTC", "XDG": "DOGE"}


def normalize_asset(code: str) -> str:
    """``XBT`` → ``BTC``, ``XDG`` → ``DOGE``; pozostałe kody bez zmian (wielkie litery)."""
    upper = code.strip().upper()
    return _ASSET_ALIASES.get(upper, upper)


def ws_symbol_from_wsname(wsname: str) -> str:
    """``XBT/USD`` (pole ``wsname`` z AssetPairs) → ``BTC/USD`` (symbol WebSocket v2)."""
    base, sep, quote = wsname.partition("/")
    if not sep or not base or not quote:
        msg = f"Nieoczekiwany wsname: {wsname!r}"
        raise ValueError(msg)
    return f"{normalize_asset(base)}/{normalize_asset(quote)}"


def instrument_id_for(ws_symbol: str) -> str:
    """``BTC/USD`` → ``BTC/USD.KRAKEN``."""
    return make_instrument_id(ws_symbol, VENUE)


def ws_symbol_for(instrument_id: str) -> str:
    """``BTC/USD.KRAKEN`` → ``BTC/USD``; odrzuca instrumenty innych giełd."""
    symbol, venue = split_instrument_id(instrument_id)
    if venue != VENUE:
        msg = f"{instrument_id} nie jest instrumentem Krakena"
        raise ValueError(msg)
    return symbol


__all__ = [
    "VENUE",
    "instrument_id_for",
    "normalize_asset",
    "ws_symbol_for",
    "ws_symbol_from_wsname",
]
