"""Odpowiedzi Alpaki jako modele. Kształt według https://docs.alpaca.markets (stan na 12.2026).

Nieznane pola są pomijane, bo Alpaca dodaje je bez zapowiedzi; brak pola, z którego
korzystamy, jest błędem.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from datetime import date, datetime, time
from decimal import Decimal
from typing import Annotated, Any, Self
from zoneinfo import ZoneInfo

from pydantic import (
    AliasChoices,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    ValidationError,
)

from aurex_bots.core.money import ZERO
from aurex_bots.core.types import Amount, NonNegativeAmount, PositiveAmount, UtcDatetime
from aurex_bots.integration.alpaca.errors import AlpacaParseError

#: Godziny sesji Alpaca podaje w czasie nowojorskim, bez strefy.
NEW_YORK = ZoneInfo("America/New_York")

#: Stany, po których zlecenie już się nie wykona.
_FINAL = frozenset({"filled", "canceled", "expired", "replaced", "rejected"})


def _none_as_empty(value: Any) -> Any:
    return () if value is None else value


class WireModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")

    @classmethod
    def parse(cls, raw: Any, name: str) -> Self:
        try:
            return cls.model_validate(raw)
        except ValidationError as exc:
            fields = ", ".join(sorted({str(e["loc"][0]) for e in exc.errors() if e["loc"]}))
            # Bez treści odpowiedzi: zawiera numer i saldo konta.
            msg = f"{name}: nieoczekiwana odpowiedź (pola: {fields or 'całość'})"
            raise AlpacaParseError(msg) from None

    @classmethod
    def parse_list(cls, raw: Any, name: str) -> tuple[Self, ...]:
        if not isinstance(raw, list):
            msg = f"{name}: odpowiedź nie jest listą"
            raise AlpacaParseError(msg)
        return tuple(cls.parse(item, name) for item in raw)


class AlpacaAccount(WireModel):
    status: str
    currency: str
    cash: Amount
    equity: Amount
    last_equity: Amount
    buying_power: Amount
    trading_blocked: bool
    account_blocked: bool
    trade_suspended_by_user: bool


class AlpacaClock(WireModel):
    timestamp: UtcDatetime
    is_open: bool
    next_open: UtcDatetime
    next_close: UtcDatetime


class AlpacaSession(WireModel):
    """Dzień sesyjny. W skróconych sesjach ``close`` wypada wcześniej niż o 16:00."""

    day: date = Field(validation_alias="date")
    open: time
    close: time

    @property
    def opens_at(self) -> datetime:
        return datetime.combine(self.day, self.open, tzinfo=NEW_YORK)

    @property
    def closes_at(self) -> datetime:
        return datetime.combine(self.day, self.close, tzinfo=NEW_YORK)


class AlpacaAsset(WireModel):
    symbol: str
    name: str = ""
    exchange: str
    status: str
    tradable: bool
    fractionable: bool
    shortable: bool


class AlpacaPosition(WireModel):
    symbol: str
    #: Krótka pozycja ma ujemną ilość.
    qty: Amount
    avg_entry_price: Amount
    #: ``None`` przed pierwszą wyceną instrumentu.
    current_price: Amount | None = None
    market_value: Amount | None = None


class AlpacaOrder(WireModel):
    id: str
    client_order_id: str
    symbol: str
    side: str
    type: str
    order_class: str = ""
    time_in_force: str
    status: str
    #: ``None`` w zleceniu na kwotę, jakie można złożyć ręcznie w panelu Alpaki.
    qty: PositiveAmount | None = None
    filled_qty: NonNegativeAmount = ZERO
    filled_avg_price: PositiveAmount | None = None
    limit_price: PositiveAmount | None = None
    stop_price: PositiveAmount | None = None
    submitted_at: UtcDatetime
    filled_at: UtcDatetime | None = None
    legs: Annotated[tuple[AlpacaOrder, ...], BeforeValidator(_none_as_empty)] = ()

    @property
    def is_final(self) -> bool:
        return self.status in _FINAL

    @property
    def remaining(self) -> Decimal:
        return ZERO if self.is_final or self.qty is None else self.qty - self.filled_qty

    def flat(self) -> Iterator[AlpacaOrder]:
        """Zlecenie razem ze zleceniami podpiętymi, np. stop-lossem czekającym na wejście."""
        yield self
        for leg in self.legs:
            yield from leg.flat()


class CloseResult(WireModel):
    """Odpowiedź na zamknięcie jednej pozycji z ``DELETE /v2/positions``."""

    symbol: str
    status: int
    #: Zlecenie zamykające albo opis błędu.
    body: Mapping[str, Any] = Field(default_factory=dict)

    @property
    def accepted(self) -> bool:
        return 200 <= self.status < 300

    @property
    def reason(self) -> str:
        return "" if self.accepted else str(self.body.get("message") or f"HTTP {self.status}")


class AlpacaQuote(WireModel):
    """Zero oznacza, że po danej stronie nie ma żadnego zlecenia."""

    symbol: str
    bid: NonNegativeAmount = Field(validation_alias=AliasChoices("bp", "bid"))
    ask: NonNegativeAmount = Field(validation_alias=AliasChoices("ap", "ask"))
    ts: UtcDatetime = Field(validation_alias=AliasChoices("t", "ts"))


__all__ = [
    "NEW_YORK",
    "AlpacaAccount",
    "AlpacaAsset",
    "AlpacaClock",
    "AlpacaOrder",
    "AlpacaPosition",
    "AlpacaQuote",
    "AlpacaSession",
    "CloseResult",
    "WireModel",
]
