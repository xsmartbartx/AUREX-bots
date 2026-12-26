"""Ta sama komenda co w obrazie, ale z atrapą Alpaki, Telegrama i Pushovera i z innym zegarem.

Kod bota zna tylko adres konta paper, więc próba podmienia transport, a nie adres.
"""

from __future__ import annotations

import os
import sys
from datetime import UTC, datetime, timedelta

import httpx

from aurex_bots.cli.context import Context
from aurex_bots.cli.main import main
from aurex_bots.integration.alpaca import (
    DATA_URL,
    PAPER_URL,
    AlpacaDataClient,
    AlpacaHttp,
    AlpacaTradingClient,
)

EXCHANGE = httpx.URL(os.environ["TRIAL_EXCHANGE"])
SHIFT = timedelta(seconds=float(os.environ["TRIAL_SHIFT"]))


class ShiftedClock:
    def now(self) -> datetime:
        return datetime.now(UTC) + SHIFT


class ToExchange(httpx.BaseTransport):
    def __init__(self) -> None:
        self._inner = httpx.HTTPTransport()

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        request.url = request.url.copy_with(
            scheme=EXCHANGE.scheme, host=EXCHANGE.host, port=EXCHANGE.port
        )
        request.headers["host"] = EXCHANGE.host
        return self._inner.handle_request(request)


def http(url: str) -> AlpacaHttp:
    return AlpacaHttp(base_url=url, transport=ToExchange())


if __name__ == "__main__":
    context = Context(
        clock=ShiftedClock(),
        trading_factory=lambda _keys: AlpacaTradingClient(http(PAPER_URL)),
        data_factory=lambda _keys: AlpacaDataClient(http(DATA_URL)),
        alert_transport=ToExchange(),
    )
    sys.exit(main(sys.argv[1:], context))
