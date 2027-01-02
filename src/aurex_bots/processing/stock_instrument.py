"""Akcja jako instrument: identyfikator i reguły handlu wspólne dla backtestu i konta paper."""

from __future__ import annotations

from decimal import Decimal

from aurex_bots.core import Instrument, InstrumentType
from aurex_bots.core.types import make_instrument_id, split_instrument_id

VENUE = "ALPACA"
_CENT = Decimal("0.01")


def domain_symbol(symbol: str) -> str:
    """``BRK.B`` → ``BRK/B``, bo kropka oddziela w identyfikatorze symbol od giełdy."""
    return symbol.replace(".", "/")


def stock_id(symbol: str) -> str:
    """``BRK.B`` → ``BRK/B.ALPACA``."""
    return make_instrument_id(domain_symbol(symbol), VENUE)


def broker_symbol(instrument_id: str) -> str:
    """``BRK/B.ALPACA`` → ``BRK.B``."""
    return split_instrument_id(instrument_id)[0].replace("/", ".")


def stock_instrument(symbol: str, fee_rate: Decimal) -> Instrument:
    """Akcja kupowana w całych sztukach: stop-loss na ułamek działa tylko do końca dnia."""
    return Instrument(
        instrument_id=stock_id(symbol),
        venue=VENUE,
        symbol=domain_symbol(symbol),
        type=InstrumentType.SPOT,
        base_currency=symbol,
        quote_currency="USD",
        price_increment=_CENT,
        size_increment=Decimal(1),
        min_quantity=Decimal(1),
        taker_fee_rate=fee_rate,
    )


__all__ = ["VENUE", "broker_symbol", "domain_symbol", "stock_id", "stock_instrument"]
