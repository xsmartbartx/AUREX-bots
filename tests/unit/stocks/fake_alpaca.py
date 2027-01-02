"""Alpaca na potrzeby testów: konto, zlecenia i zegar w pamięci, za prawdziwym klientem HTTP."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from urllib.parse import unquote

import httpx

from aurex_bots.integration.alpaca import (
    DATA_URL,
    PAPER_URL,
    AlpacaDataClient,
    AlpacaHttp,
    AlpacaTradingClient,
)

FINAL = {"filled", "canceled", "expired", "rejected"}
ZERO = Decimal(0)


@dataclass
class FakeTime:
    """Zegar monotoniczny, który przesuwa tylko ``sleep``."""

    now: float = 1000.0
    on_sleep: Callable[[], None] | None = None

    def sleep(self, seconds: float) -> None:
        self.now += seconds
        if self.on_sleep is not None:
            self.on_sleep()

    def monotonic(self) -> float:
        return self.now


@dataclass
class FakeAlpaca:
    cash: Decimal = Decimal(100_000)
    now: datetime = datetime(2026, 12, 23, 15, 0, tzinfo=UTC)
    is_open: bool = True
    #: Czy zlecenia rynkowe wykonują się od razu po złożeniu.
    fills: bool = True
    suspended: bool = False
    positions: dict[str, Decimal] = field(default_factory=dict)
    quotes: dict[str, tuple[Decimal, Decimal]] = field(default_factory=dict)
    orders: list[dict[str, Any]] = field(default_factory=list)
    requests: list[tuple[str, str]] = field(default_factory=list)
    #: Tyle akcji wykona się z następnego zlecenia, a reszta czeka.
    partial: Decimal | None = None
    #: Podziały akcji: spółka, dzień i ile nowych za jedną starą.
    splits: list[tuple[str, date, float]] = field(default_factory=list)
    #: Dni robocze bez sesji.
    holidays: set[date] = field(default_factory=set)
    #: Odpowiedzi podstawiane w kolejności, zanim zadziała zwykła obsługa.
    faults: list[tuple[str, str, Callable[[], httpx.Response] | None]] = field(default_factory=list)

    # --- sterowanie testem ---------------------------------------------------------------

    def trading(self, time: FakeTime | None = None) -> AlpacaTradingClient:
        return AlpacaTradingClient(self._http(PAPER_URL, time or FakeTime()))

    def data(self, time: FakeTime | None = None) -> AlpacaDataClient:
        return AlpacaDataClient(self._http(DATA_URL, time or FakeTime()))

    def _http(self, url: str, time: FakeTime) -> AlpacaHttp:
        return AlpacaHttp(
            base_url=url,
            transport=httpx.MockTransport(self.handle),
            sleep=time.sleep,
            monotonic=time.monotonic,
            max_retries=1,
        )

    def fail_next(
        self, method: str, path: str, response: Callable[[], httpx.Response] | None = None
    ) -> None:
        """Następne takie zapytanie dostanie ``response`` albo zerwane połączenie."""
        self.faults.append((method, path, response))

    def hold(self, symbol: str, quantity: str, price: str = "100") -> None:
        self.positions[symbol] = Decimal(quantity)
        self.quote(symbol, price)

    def quote(self, symbol: str, price: str) -> None:
        mid = Decimal(price)
        self.quotes[symbol] = (mid - Decimal("0.01"), mid + Decimal("0.01"))
        self.match()

    def add_order(self, symbol: str, side: str, quantity: str, **extra: Any) -> dict[str, Any]:
        order = {
            "id": f"order-{len(self.orders) + 1}",
            "client_order_id": f"client-{len(self.orders) + 1}",
            "symbol": symbol,
            "side": side,
            "type": "market",
            "order_class": "simple",
            "time_in_force": "day",
            "status": "new",
            "qty": quantity,
            "filled_qty": "0",
            "filled_avg_price": None,
            "limit_price": None,
            "stop_price": None,
            "submitted_at": self.now.isoformat(),
            "filled_at": None,
            "legs": None,
            **extra,
        }
        self.orders.append(order)
        return order

    def live(self, symbol: str | None = None) -> list[dict[str, Any]]:
        return [
            o
            for o in self.orders
            if o["status"] not in FINAL and (symbol is None or o["symbol"] == symbol)
        ]

    # --- silnik --------------------------------------------------------------------------

    def match(self) -> None:
        if not (self.is_open and self.fills):
            return
        for order in list(self.orders):
            if order["status"] not in {"new", "accepted", "partially_filled"}:
                continue
            quote = self.quotes.get(order["symbol"])
            if quote is None:
                continue
            bid, ask = quote
            buy = order["side"] == "buy"
            price = ask if buy else bid
            kind = order["type"]
            if kind == "limit":
                limit = Decimal(order["limit_price"])
                if (price > limit) if buy else (price < limit):
                    continue
            if kind == "stop":
                stop = Decimal(order["stop_price"])
                if (price < stop) if buy else (price > stop):
                    continue
            self._fill(order, price)

    def split(self, symbol: str, new_for_one: float) -> None:
        """Księguje podział: nowa liczba akcji i nowa cena. Zleceń nie zmienia, tak jak OTO."""
        ratio = Decimal(str(new_for_one))
        self.positions[symbol] *= ratio
        bid, ask = self.quotes[symbol]
        self.quotes[symbol] = (bid / ratio, ask / ratio)

    def expire_day_orders(self) -> None:
        for order in self.live():
            if order["time_in_force"] == "day":
                self._cancel(order)

    def _fill(self, order: dict[str, Any], price: Decimal) -> None:
        done = Decimal(order["filled_qty"])
        quantity = Decimal(order["qty"]) - done
        if self.partial is not None:
            if done > 0:
                return
            quantity = self.partial
        signed = quantity if order["side"] == "buy" else -quantity
        self.cash -= signed * price
        held = self.positions.get(order["symbol"], ZERO) + signed
        if held == ZERO:
            self.positions.pop(order["symbol"], None)
        else:
            self.positions[order["symbol"]] = held
        complete = done + quantity == Decimal(order["qty"])
        spent = done * Decimal(order["filled_avg_price"] or 0) + quantity * price
        order.update(
            status="filled" if complete else "partially_filled",
            filled_qty=str(done + quantity),
            filled_avg_price=str(spent / (done + quantity)),
            filled_at=self.now.isoformat() if complete else None,
        )
        for leg in (order["legs"] or ()) if complete else ():
            leg["status"] = "new"

    def _cancel(self, order: dict[str, Any]) -> None:
        for item in (order, *(order["legs"] or ())):
            if item["status"] not in FINAL:
                item["status"] = "canceled"

    def _submit(self, body: dict[str, Any]) -> httpx.Response:
        if self.suspended:
            return _error(403, 40310000, "new orders are rejected by user request")
        if any(o["client_order_id"] == body["client_order_id"] for o in self.orders):
            return _error(422, 40010001, "client_order_id must be unique")
        quantity = Decimal(body["qty"])
        if body["side"] == "sell":
            symbol = body["symbol"]
            working = [o for o in self.live(symbol) if o["side"] == "sell"]
            busy = sum((Decimal(o["qty"]) for o in working), start=ZERO)
            if quantity > self.positions.get(symbol, ZERO) - busy:
                return _error(403, 40310000, "insufficient qty available for order")
        order = self.add_order(
            body["symbol"],
            body["side"],
            body["qty"],
            client_order_id=body["client_order_id"],
            type=body["type"],
            time_in_force=body["time_in_force"],
            limit_price=body.get("limit_price"),
            stop_price=body.get("stop_price"),
        )
        if "stop_loss" in body:
            leg = self.add_order(
                body["symbol"],
                "sell" if body["side"] == "buy" else "buy",
                body["qty"],
                type="stop",
                stop_price=body["stop_loss"]["stop_price"],
                time_in_force=body["time_in_force"],
                status="held",
            )
            order.update(order_class="oto", legs=[leg])
        self.match()
        return httpx.Response(200, json=order)

    def _close_all(self) -> httpx.Response:
        for order in self.live():
            self._cancel(order)
        results = []
        for symbol, quantity in list(self.positions.items()):
            order = self.add_order(symbol, "sell" if quantity > 0 else "buy", str(abs(quantity)))
            results.append({"symbol": symbol, "status": 200, "body": order})
        self.match()
        return httpx.Response(207, json=results)

    # --- HTTP ----------------------------------------------------------------------------

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = unquote(request.url.path).removeprefix("/v2")
        self.requests.append((request.method, path))
        for fault in self.faults:
            if fault[:2] == (request.method, path):
                self.faults.remove(fault)
                if fault[2] is None:
                    raise httpx.ConnectError("zerwane połączenie", request=request)
                return fault[2]()
        body = json.loads(request.content) if request.content else {}
        params = request.url.params
        routes: dict[tuple[str, str], Callable[[], httpx.Response]] = {
            ("GET", "/account"): lambda: httpx.Response(200, json=self._account()),
            ("GET", "/clock"): lambda: httpx.Response(200, json=self._clock()),
            ("GET", "/positions"): lambda: httpx.Response(
                200, json=[self._position(s) for s in self.positions]
            ),
            ("GET", "/orders"): lambda: self._list_orders(params),
            ("GET", "/calendar"): lambda: self._calendar(params["start"], params["end"]),
            ("GET", "/v1/corporate-actions"): lambda: self._actions(params),
            ("GET", "/orders:by_client_order_id"): lambda: self._find(params["client_order_id"]),
            ("GET", "/stocks/quotes/latest"): lambda: httpx.Response(
                200, json={"quotes": self._quotes(params["symbols"])}
            ),
            ("POST", "/orders"): lambda: self._submit(body),
            ("DELETE", "/orders"): self._cancel_all,
            ("DELETE", "/positions"): self._close_all,
            ("PATCH", "/account/configurations"): lambda: self._suspend(body["suspend_trade"]),
        }
        if request.method == "DELETE" and path.startswith("/orders/"):
            return self._cancel_one(path.rsplit("/", 1)[-1])
        missing = f"{request.method} {path}"
        return routes.get((request.method, path), lambda: _error(404, 0, missing))()

    def _calendar(self, start: str, end: str) -> httpx.Response:
        first, last = date.fromisoformat(start), date.fromisoformat(end)
        days = (first + timedelta(days=i) for i in range((last - first).days + 1))
        hours = {"open": "09:30", "close": "16:00"}
        sessions = [d for d in days if d.weekday() < 5 and d not in self.holidays]
        return httpx.Response(200, json=[{"date": d.isoformat(), **hours} for d in sessions])

    def _actions(self, params: httpx.QueryParams) -> httpx.Response:
        rows = [
            {"symbol": s, "ex_date": d.isoformat(), "new_rate": n, "old_rate": 1}
            for s, d, n in self.splits
            if s in params["symbols"].split(",") and params["start"] <= str(d) <= params["end"]
        ]
        return httpx.Response(200, json={"corporate_actions": {"forward_splits": rows}})

    def _list_orders(self, params: httpx.QueryParams) -> httpx.Response:
        if params["status"] == "closed":
            closed = [
                o
                for o in self.orders
                if o["symbol"] == params["symbols"]
                and o["status"] in FINAL
                and o["submitted_at"] >= params["after"]
            ]
            return httpx.Response(200, json=closed)
        nested = {id(leg) for o in self.orders for leg in o["legs"] or ()}
        live = [o for o in self.orders if self._visible(o) and id(o) not in nested]
        return httpx.Response(200, json=live)

    def _find(self, client_order_id: str) -> httpx.Response:
        found = [o for o in self.orders if o["client_order_id"] == client_order_id]
        if not found:
            return _error(404, 40410000, "order not found")
        return httpx.Response(200, json=found[0])

    def _cancel_all(self) -> httpx.Response:
        for order in self.live():
            self._cancel(order)
        return httpx.Response(207, json=[])

    def _cancel_one(self, order_id: str) -> httpx.Response:
        order = next((o for o in self.live() if o["id"] == order_id), None)
        if order is None:
            return _error(422, 42210000, "order is not cancelable")
        self._cancel(order)
        return httpx.Response(204)

    def _suspend(self, suspended: bool) -> httpx.Response:
        self.suspended = suspended
        return httpx.Response(200, json={"suspend_trade": suspended})

    @staticmethod
    def _visible(order: dict[str, Any]) -> bool:
        """Zlecenie główne jest na liście, dopóki czeka ono albo jego stop-loss."""
        return any(o["status"] not in FINAL for o in (order, *(order["legs"] or ())))

    def _price(self, symbol: str) -> Decimal:
        bid, ask = self.quotes[symbol]
        return (bid + ask) / 2

    def _account(self) -> dict[str, Any]:
        equity = self.cash + sum((q * self._price(s) for s, q in self.positions.items()), ZERO)
        return {
            "id": "ukryty",
            "account_number": "PA0000000",
            "status": "ACTIVE",
            "currency": "USD",
            "cash": str(self.cash),
            "equity": str(equity),
            "last_equity": str(equity),
            "buying_power": str(max(self.cash, ZERO)),
            "trading_blocked": False,
            "account_blocked": False,
            "trade_suspended_by_user": self.suspended,
        }

    def _clock(self) -> dict[str, Any]:
        return {
            "timestamp": self.now.isoformat(),
            "is_open": self.is_open,
            "next_open": (self.now + timedelta(hours=18)).isoformat(),
            "next_close": (self.now + timedelta(hours=6)).isoformat(),
        }

    def _position(self, symbol: str) -> dict[str, Any]:
        quantity, price = self.positions[symbol], self._price(symbol)
        return {
            "symbol": symbol,
            "qty": str(quantity),
            "side": "long" if quantity > 0 else "short",
            "avg_entry_price": str(price),
            "current_price": str(price),
            "market_value": str(quantity * price),
        }

    def _quotes(self, symbols: str) -> dict[str, Any]:
        return {
            s: {"bp": float(b), "ap": float(a), "bs": 1, "as": 1, "t": self.now.isoformat()}
            for s, (b, a) in self.quotes.items()
            if s in symbols.split(",")
        }


def _error(status: int, code: int, message: str) -> httpx.Response:
    return httpx.Response(status, json={"code": code, "message": message})
