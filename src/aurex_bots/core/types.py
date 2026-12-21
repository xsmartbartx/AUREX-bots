"""Typy wartości używane na granicach modułów (schematy Pydantic)."""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Annotated

from pydantic import AfterValidator, AwareDatetime, BeforeValidator, Field, StringConstraints

from aurex_bots.core.clock import ensure_utc
from aurex_bots.core.money import to_decimal

#: Dowolna skończona kwota (może być ujemna, np. wynik albo pozycja krótka).
Amount = Annotated[Decimal, BeforeValidator(to_decimal)]
#: Kwota dodatnia (cena, krok, kapitał).
PositiveAmount = Annotated[Decimal, BeforeValidator(to_decimal), Field(gt=0)]
#: Kwota nieujemna (prowizja, ilość zatwierdzona przez risk).
NonNegativeAmount = Annotated[Decimal, BeforeValidator(to_decimal), Field(ge=0)]
#: Ułamek z przedziału [0, 1] (pewność modelu).
Fraction = Annotated[Decimal, BeforeValidator(to_decimal), Field(ge=0, le=1)]
#: Procent dodatni (limity polityki ryzyka podawane w procentach).
Percent = Annotated[Decimal, BeforeValidator(to_decimal), Field(gt=0, le=100)]

#: Znacznik czasu, zawsze ze strefą i zawsze sprowadzony do UTC.
UtcDatetime = Annotated[AwareDatetime, AfterValidator(ensure_utc)]

#: Identyfikator wewnętrzny (bot, konto, źródło, sygnał, decyzja).
Identifier = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_.\-]*$", max_length=64)]
#: Nazwa miejsca wykonania, np. ``KRAKEN``, ``OKX``, ``SIM``.
VenueName = Annotated[str, StringConstraints(pattern=r"^[A-Z][A-Z0-9_]*$", max_length=32)]
#: Symbol na giełdzie, np. ``BTCUSD`` albo ``BTCUSDT-PERP``.
Symbol = Annotated[str, StringConstraints(pattern=r"^[A-Z0-9][A-Z0-9_/\-]*$", max_length=48)]
#: Identyfikator instrumentu ``SYMBOL.VENUE`` (konwencja NautilusTrader).
InstrumentId = Annotated[
    str, StringConstraints(pattern=r"^[A-Z0-9][A-Z0-9_/\-]*\.[A-Z][A-Z0-9_]*$", max_length=81)
]
#: Odnośnik do klucza w sejfie. Sam klucz nigdy nie trafia do modeli domeny.
VaultRef = Annotated[str, StringConstraints(pattern=r"^vault://[a-z0-9][a-z0-9/_\-]*$")]
#: Wersja semantyczna kodu strategii.
SemVer = Annotated[
    str,
    StringConstraints(pattern=r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.\-]+)?(?:\+[0-9A-Za-z.\-]+)?$"),
]
#: Odcisk treści sygnału.
ContentHash = Annotated[str, StringConstraints(pattern=r"^sha256:[0-9a-f]{64}$")]


def make_instrument_id(symbol: str, venue: str) -> str:
    return f"{symbol}.{venue}"


def split_instrument_id(instrument_id: str) -> tuple[str, str]:
    """Rozdziela ``SYMBOL.VENUE`` na symbol i miejsce wykonania."""
    symbol, _, venue = instrument_id.rpartition(".")
    return symbol, venue


def new_id(prefix: str) -> str:
    """Nowy losowy identyfikator z prefiksem, np. ``dec-3f9a...``."""
    return f"{prefix}-{uuid.uuid4().hex[:24]}"


__all__ = [
    "Amount",
    "ContentHash",
    "Fraction",
    "Identifier",
    "InstrumentId",
    "NonNegativeAmount",
    "Percent",
    "PositiveAmount",
    "SemVer",
    "Symbol",
    "UtcDatetime",
    "VaultRef",
    "VenueName",
    "make_instrument_id",
    "new_id",
    "split_instrument_id",
]
