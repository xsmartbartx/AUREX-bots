"""Konto paper w Alpace: stan, zlecenia, zamykanie pozycji."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, Literal, Self
from urllib.parse import quote

from pydantic import Field, model_validator

from aurex_bots.core import ConfigurationError
from aurex_bots.core.models import DomainModel
from aurex_bots.core.types import PositiveAmount
from aurex_bots.integration.alpaca.errors import (
    AlpacaApiError,
    AlpacaParseError,
    AlpacaTransportError,
)
from aurex_bots.integration.alpaca.http import PAPER_URL, AlpacaHttp, Method, Params
from aurex_bots.integration.alpaca.wire import (
    AlpacaAccount,
    AlpacaAsset,
    AlpacaClock,
    AlpacaOrder,
    AlpacaPosition,
    AlpacaSession,
    CloseResult,
)

_NOT_FOUND = 404
_UNPROCESSABLE = 422
_MAX_ORDERS = 500


class OrderTicket(DomainModel):
    """Zlecenie akcji w sesji podstawowej.

    ``stop_loss`` tworzy zlecenie OTO: Alpaca sama składa stop-loss, gdy wejście wykona się
    w całości, także wtedy, gdy bot w tym czasie przestanie działać.
    """

    client_order_id: str = Field(min_length=1, max_length=128)
    symbol: str = Field(min_length=1)
    side: Literal["buy", "sell"]
    type: Literal["market", "limit", "stop"]
    quantity: PositiveAmount
    limit_price: PositiveAmount | None = None
    stop_price: PositiveAmount | None = None
    stop_loss: PositiveAmount | None = None
    time_in_force: Literal["day", "gtc"] = "day"

    @model_validator(mode="after")
    def _check(self) -> Self:
        if (self.type == "limit") != (self.limit_price is not None):
            msg = "Cenę limit podaje się tylko w zleceniu limit"
            raise ValueError(msg)
        if (self.type == "stop") != (self.stop_price is not None):
            msg = "Cenę aktywacji podaje się tylko w zleceniu stop"
            raise ValueError(msg)
        if self.stop_loss is not None and self.type == "stop":
            msg = "Zlecenie stop nie może mieć podpiętego stop-lossa"
            raise ValueError(msg)
        return self

    def payload(self) -> dict[str, Any]:
        body: dict[str, Any] = {
            "client_order_id": self.client_order_id,
            "symbol": self.symbol,
            "side": self.side,
            "type": self.type,
            "qty": _plain(self.quantity),
            "time_in_force": self.time_in_force,
        }
        if self.limit_price is not None:
            body["limit_price"] = _plain(self.limit_price)
        if self.stop_price is not None:
            body["stop_price"] = _plain(self.stop_price)
        if self.stop_loss is not None:
            body["order_class"] = "oto"
            body["stop_loss"] = {"stop_price": _plain(self.stop_loss)}
        return body


class AlpacaTradingClient:
    def __init__(self, http: AlpacaHttp) -> None:
        if http.base_url != PAPER_URL:
            msg = f"Zlecenia idą tylko na konto paper ({PAPER_URL}), a nie na {http.base_url}"
            raise ConfigurationError(msg)
        self._http = http

    def close(self) -> None:
        self._http.close()

    def hurry(self) -> Self:
        """Po najwyżej pół minuty błąd zamiast kolejnych prób.

        Dla programów, które co chwilę pytają od nowa: długie czekanie na jedną odpowiedź
        wstrzymałoby w nich wyłącznik.
        """
        self._http.hurry(timeout_s=12.0, max_retries=1)
        return self

    # --- stan --------------------------------------------------------------------------

    def account(self) -> AlpacaAccount:
        return AlpacaAccount.parse(self._call("GET", "/account", "konto"), "konto")

    def clock(self) -> AlpacaClock:
        return AlpacaClock.parse(self._call("GET", "/clock", "zegar"), "zegar")

    def calendar(self, start: date, end: date) -> tuple[AlpacaSession, ...]:
        params = {"start": start.isoformat(), "end": end.isoformat()}
        raw = self._call("GET", "/calendar", "kalendarz", params=params)
        return AlpacaSession.parse_list(raw, "kalendarz")

    def assets(self, status: Literal["active", "inactive"]) -> tuple[AlpacaAsset, ...]:
        params = {"status": status, "asset_class": "us_equity"}
        raw = self._call("GET", "/assets", "lista akcji", params=params)
        return AlpacaAsset.parse_list(raw, "lista akcji")

    def positions(self) -> tuple[AlpacaPosition, ...]:
        return AlpacaPosition.parse_list(self._call("GET", "/positions", "pozycje"), "pozycje")

    def open_orders(self) -> tuple[AlpacaOrder, ...]:
        """Otwarte zlecenia; podpięte stop-lossy są w ``legs`` zlecenia głównego."""
        params: Params = {"status": "open", "nested": "true", "limit": _MAX_ORDERS}
        raw = self._call("GET", "/orders", "otwarte zlecenia", params=params)
        orders = AlpacaOrder.parse_list(raw, "otwarte zlecenia")
        if len(orders) >= _MAX_ORDERS:
            # Dalszych zleceń nie widać, więc żaden wniosek o koncie nie byłby pewny.
            msg = f"otwarte zlecenia: co najmniej {_MAX_ORDERS}, lista może być niepełna"
            raise AlpacaParseError(msg)
        return orders

    def closed_orders(self, symbol: str, since: datetime) -> tuple[AlpacaOrder, ...]:
        """Zakończone zlecenia jednej spółki, także złożone ręcznie, od najstarszego."""
        params: Params = {
            "status": "closed",
            "symbols": symbol,
            "after": since.astimezone(UTC).isoformat(),
            "direction": "asc",
            "nested": "true",
            "limit": _MAX_ORDERS,
        }
        raw = self._call("GET", "/orders", "zakończone zlecenia", params=params)
        return AlpacaOrder.parse_list(raw, "zakończone zlecenia")

    def order_by_client_id(self, client_order_id: str) -> AlpacaOrder | None:
        params = {"client_order_id": client_order_id, "nested": "true"}
        try:
            raw = self._call("GET", "/orders:by_client_order_id", "zlecenie", params=params)
        except AlpacaApiError as exc:
            if exc.status == _NOT_FOUND:
                return None
            raise
        return AlpacaOrder.parse(raw, "zlecenie")

    # --- zmiany ------------------------------------------------------------------------

    def submit(self, ticket: OrderTicket) -> AlpacaOrder:
        """Składa zlecenie najwyżej raz, także po niepewnej odpowiedzi i po restarcie.

        Alpaca nie przyjmie drugiego zlecenia z tym samym ``client_order_id``, a po niepewnej
        odpowiedzi stan rozstrzyga odczyt po tym identyfikatorze.
        """
        name = f"zlecenie {ticket.symbol}"
        try:
            raw = self._call("POST", "/orders", name, body=ticket.payload())
        except AlpacaTransportError:
            existing = self.order_by_client_id(ticket.client_order_id)
            if existing is None:
                raise
            return existing
        except AlpacaApiError as exc:
            existing = None
            if exc.status == _UNPROCESSABLE:
                existing = self.order_by_client_id(ticket.client_order_id)
            if existing is None:
                raise
            return existing
        return AlpacaOrder.parse(raw, name)

    def cancel(self, order_id: str) -> bool:
        """``False``, gdy zlecenia nie da się już anulować, np. bo właśnie się wykonało."""
        try:
            self._call("DELETE", f"/orders/{quote(order_id, safe='')}", "anulowanie zlecenia")
        except AlpacaApiError as exc:
            if exc.status in {_NOT_FOUND, _UNPROCESSABLE}:
                return False
            raise
        return True

    def cancel_all(self) -> None:
        self._call("DELETE", "/orders", "anulowanie wszystkich zleceń")

    def close_all(self) -> tuple[CloseResult, ...]:
        """Anuluje wszystkie zlecenia i składa zlecenie zamykające dla każdej pozycji.

        Przyjęte zlecenie to jeszcze nie zamknięta pozycja: poza sesją czeka na otwarcie.
        """
        raw = self._call(
            "DELETE", "/positions", "zamknięcie pozycji", params={"cancel_orders": "true"}
        )
        return CloseResult.parse_list(raw if raw is not None else [], "zamknięcie pozycji")

    def suspend_trading(self, *, suspended: bool) -> None:
        """Blokada nowych zleceń po stronie Alpaki; działa bez względu na stan bota."""
        body = {"suspend_trade": suspended}
        self._call("PATCH", "/account/configurations", "blokada handlu", body=body)

    def _call(
        self,
        method: Method,
        path: str,
        name: str,
        *,
        params: Params | None = None,
        body: Mapping[str, Any] | None = None,
    ) -> Any:
        return self._http.request(method, f"/v2{path}", name=name, params=params, body=body)


def _plain(value: Decimal) -> str:
    """Zapis bez wykładnika, np. ``100`` zamiast ``1E+2``."""
    return format(value.normalize(), "f")


__all__ = ["AlpacaTradingClient", "OrderTicket"]
