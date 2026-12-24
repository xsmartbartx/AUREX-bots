"""Ceny akcji z Alpaki: świece z całego rynku (SIP) i bieżące kwotowania z IEX.

Darmowy plan daje historię SIP od 2016 r. bez ostatnich 15 minut, a na żywo tylko giełdę IEX.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any, Literal

from aurex_bots.integration.alpaca.errors import AlpacaParseError
from aurex_bots.integration.alpaca.http import AlpacaHttp
from aurex_bots.integration.alpaca.wire import AlpacaQuote

Adjustment = Literal["raw", "split", "all"]

_PAGE_SIZE = 10_000
_ACTIONS_PAGE_SIZE = 1_000


@dataclass(frozen=True, slots=True)
class StockBar:
    """Świeca dzienna. ``float``, bo służy do badań; kwoty zleceń powstają z ``Decimal``."""

    symbol: str
    day: date
    open: float
    high: float
    low: float
    close: float
    volume: float


@dataclass(frozen=True, slots=True)
class CorporateAction:
    """Zdarzenie spółki: rodzaj według Alpaki, np. ``forward_splits``, i dzień wejścia w życie."""

    kind: str
    symbol: str
    day: date
    #: Ile nowych akcji zastępuje jedną starą; ``None``, gdy zdarzenie nie jest podziałem.
    ratio: Decimal | None = None


class AlpacaDataClient:
    def __init__(self, http: AlpacaHttp) -> None:
        self._http = http

    def close(self) -> None:
        self._http.close()

    def daily_bars(
        self,
        symbols: Sequence[str],
        start: date,
        end: date,
        *,
        adjustment: Adjustment,
        follow_renames: bool = True,
    ) -> Iterator[list[StockBar]]:
        """Kolejne strony świec dziennych. Oba dni włącznie.

        ``follow_renames`` dokleja historię sprzed zmiany symbolu, np. FB do META.
        """
        params: dict[str, str | int] = {
            "symbols": ",".join(symbols),
            "timeframe": "1Day",
            "start": start.isoformat(),
            "end": end.isoformat(),
            "adjustment": adjustment,
            "feed": "sip",
            "limit": _PAGE_SIZE,
        }
        if not follow_renames:
            params["asof"] = "-"
        for payload in self._pages("/v2/stocks/bars", params, "świece dzienne"):
            bars = payload.get("bars") or {}
            try:
                yield [_bar(symbol, row) for symbol, rows in bars.items() for row in rows]
            except (KeyError, TypeError, ValueError) as exc:
                msg = f"świece dzienne: nieoczekiwany wpis ({type(exc).__name__})"
                raise AlpacaParseError(msg) from exc

    def latest_quotes(self, symbols: Sequence[str]) -> dict[str, AlpacaQuote]:
        """Ostatnie kwotowania IEX. Brakuje w nich symboli, których IEX nie notuje."""
        params = {"symbols": ",".join(symbols), "feed": "iex"}
        name = "kwotowania"
        payload = self._http.request("GET", "/v2/stocks/quotes/latest", name=name, params=params)
        quotes = payload.get("quotes") if isinstance(payload, Mapping) else None
        if not isinstance(quotes, Mapping):
            msg = f"{name}: brak pola quotes"
            raise AlpacaParseError(msg)
        return {s: AlpacaQuote.parse({**q, "symbol": s}, name) for s, q in quotes.items()}

    def corporate_actions(
        self, symbols: Sequence[str], start: date, end: date, *, types: Sequence[str]
    ) -> tuple[CorporateAction, ...]:
        """Zdarzenia spółek z dniem wejścia w życie w podanym zakresie (oba dni włącznie)."""
        name = "zdarzenia spółek"
        params: dict[str, str | int] = {
            "symbols": ",".join(symbols),
            "types": ",".join(types),
            "start": start.isoformat(),
            "end": end.isoformat(),
            "limit": _ACTIONS_PAGE_SIZE,
        }
        found: list[CorporateAction] = []
        for payload in self._pages("/v1/corporate-actions", params, name):
            groups = payload.get("corporate_actions") or {}
            for kind, rows in groups.items():
                for row in rows:
                    symbol = next((row[k] for k in _ACTION_SYMBOL if row.get(k)), None)
                    day = next((row[k] for k in _ACTION_DAY if row.get(k)), None)
                    if symbol is None or day is None:
                        msg = f"{name}: wpis {kind} bez symbolu albo daty"
                        raise AlpacaParseError(msg)
                    ratio = _share_ratio(kind, row, name)
                    found.append(CorporateAction(kind, symbol, date.fromisoformat(day), ratio))
        return tuple(found)

    def _pages(
        self, path: str, params: Mapping[str, str | int], name: str
    ) -> Iterator[Mapping[str, Any]]:
        query = dict(params)
        while True:
            payload = self._http.request("GET", path, name=name, params=query, exact=False)
            if not isinstance(payload, Mapping):
                msg = f"{name}: odpowiedź nie jest obiektem JSON"
                raise AlpacaParseError(msg)
            yield payload
            token = payload.get("next_page_token")
            if not token:
                return
            query["page_token"] = str(token)


#: Pole z symbolem spółki, której dotyczy zdarzenie; przy przejęciu to spółka przejmowana.
_ACTION_SYMBOL = ("symbol", "source_symbol", "acquiree_symbol", "old_symbol")
_ACTION_DAY = ("ex_date", "effective_date", "process_date")


def _share_ratio(kind: str, row: Mapping[str, Any], name: str) -> Decimal | None:
    if kind not in {"forward_splits", "reverse_splits", "stock_dividends"}:
        return None
    try:
        # W dywidendzie w akcjach ``rate`` 1,05 oznacza 5% nowych akcji.
        old = 1 if kind == "stock_dividends" else row["old_rate"]
        new = row["rate"] if kind == "stock_dividends" else row["new_rate"]
        ratio = Decimal(str(new)) / Decimal(str(old))
    except (KeyError, ArithmeticError) as exc:
        msg = f"{name}: podział {row.get('symbol')} bez poprawnego stosunku akcji"
        raise AlpacaParseError(msg) from exc
    if ratio <= 0:
        msg = f"{name}: podział {row.get('symbol')} w stosunku {ratio}"
        raise AlpacaParseError(msg)
    return ratio


def _bar(symbol: str, row: Mapping[str, Any]) -> StockBar:
    # Początek świecy dziennej to północ w Nowym Jorku zapisana w UTC, czyli ten sam dzień.
    return StockBar(
        symbol=symbol,
        day=date.fromisoformat(row["t"][:10]),
        open=float(row["o"]),
        high=float(row["h"]),
        low=float(row["l"]),
        close=float(row["c"]),
        volume=float(row["v"]),
    )


__all__ = ["Adjustment", "AlpacaDataClient", "CorporateAction", "StockBar"]
