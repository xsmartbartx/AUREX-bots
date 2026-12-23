"""Wskaźniki dla Prometheusa i Grafany.

Program raz na sekundę podaje gotową migawkę, a serwer HTTP w osobnym wątku tylko ją
wypisuje. Odczyt z Prometheusa nie dotyka więc dziennika, giełdy ani pętli bota.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from types import TracebackType
from typing import Self

from prometheus_client import CollectorRegistry, start_http_server
from prometheus_client.metrics_core import CounterMetricFamily, GaugeMetricFamily, Metric
from prometheus_client.registry import Collector

from aurex_bots.core import OrderSide
from aurex_bots.core.money import ZERO
from aurex_bots.ledger import EventKind, Ledger

Number = Decimal | float | int

#: Nazwa → opis. Nazwy z końcówką ``_total`` to liczniki, reszta to bieżące wartości.
METRICS: Mapping[str, str] = {
    "aurex_updated_timestamp_seconds": "Kiedy program ostatnio podał wskaźniki (czas uniksowy)",
    "aurex_equity": "Kapitał w walucie konta",
    "aurex_day_start_equity": "Kapitał o północy UTC",
    "aurex_position": "Pozycja w walucie bazowej",
    "aurex_open_positions": "Liczba otwartych pozycji",
    "aurex_unprotected_positions": "Pozycje bez pełnego stop-lossa w czasie sesji",
    "aurex_exposure": "Wartość pozycji w walucie konta",
    "aurex_limit_used_ratio": "Wykorzystanie limitu, 1 oznacza osiągnięty próg",
    "aurex_kill_switch_level": "Blokada: 0 brak, 1 bot, 2 konto, 3 zamknięcie pozycji",
    "aurex_open_orders": "Zlecenia czekające na giełdzie",
    "aurex_quote_age_seconds": "Wiek ostatniej ceny",
    "aurex_mismatch": "1, gdy zapis bota nie zgadza się z giełdą",
    "aurex_order_rejections_in_row": "Zlecenia odrzucone jedno po drugim",
    "aurex_alert_channel_failing": "1, gdy ostatnia wysyłka alertu się nie udała",
    "aurex_bot_silence_seconds": "Od kiedy strażnik nie słyszy bota",
    "aurex_decisions_total": "Decyzje silnika ryzyka",
    "aurex_traded_notional_total": "Obrót w walucie konta",
    "aurex_fees_total": "Zapłacone opłaty",
    "aurex_slippage_cost": "Suma kosztu poślizgu; ujemna, gdy ceny były lepsze od rynku",
    "aurex_stream_disconnects_total": "Zerwane połączenia ze strumieniem cen",
    "aurex_api_errors_total": "Nieudane pobrania świec",
}


@dataclass(frozen=True, slots=True)
class Reading:
    name: str
    value: Number
    labels: Mapping[str, str] = field(default_factory=dict)


class MetricsServer(Collector):
    """Serwer ``/metrics``. Etykiety ``common`` dostaje każdy odczyt."""

    def __init__(self, *, host: str, port: int, common: Mapping[str, str]) -> None:
        self._common = dict(common)
        self._readings: tuple[Reading, ...] = ()
        registry = CollectorRegistry(auto_describe=False)
        registry.register(self)
        self._server, self._thread = start_http_server(port, addr=host, registry=registry)

    @property
    def port(self) -> int:
        return int(self._server.server_port)

    def update(self, readings: Iterable[Reading]) -> None:
        self._readings = tuple(readings)

    def collect(self) -> Iterator[Metric]:
        groups: dict[str, list[Reading]] = {}
        for reading in self._readings:
            groups.setdefault(reading.name, []).append(reading)
        for name, readings in groups.items():
            names = [*self._common, *readings[0].labels]
            kind = CounterMetricFamily if name.endswith("_total") else GaugeMetricFamily
            family = kind(name, METRICS[name], labels=names)
            for reading in readings:
                family.add_metric(
                    [*self._common.values(), *reading.labels.values()], float(reading.value)
                )
            yield family

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        self.close()


class LedgerTotals:
    """Sumy od początku dziennika; każde wywołanie czyta tylko nowe zdarzenia."""

    def __init__(self, ledger: Ledger, bot_id: str) -> None:
        self._ledger = ledger
        self._bot_id = bot_id
        self._cursor = 0
        self._decisions: Counter[str] = Counter({"approved": 0, "rejected": 0})
        self._notional = self._fees = self._slippage = ZERO
        #: Cena odniesienia zlecenia: środek rynku przy składaniu, a dla stop-lossa jego próg.
        self._reference: dict[str, Decimal] = {}

    def readings(self) -> Sequence[Reading]:
        kinds = (EventKind.DECISION, EventKind.ORDER, EventKind.FILL)
        for event in self._ledger.events(*kinds, bot_id=self._bot_id, after=self._cursor):
            self._cursor = event.seq
            body = event.body
            if event.kind is EventKind.DECISION:
                rejected = body["decision"]["outcome"] == "rejected"
                self._decisions["rejected" if rejected else "approved"] += 1
            elif event.kind is EventKind.ORDER:
                order = body["order"]
                reference = order["stop_price"] or body.get("mid")
                if reference is not None:
                    self._reference.setdefault(order["client_order_id"], Decimal(reference))
            else:
                self._add_fill(body["fill"])
        return [
            *(
                Reading("aurex_decisions_total", n, {"outcome": k})
                for k, n in self._decisions.items()
            ),
            Reading("aurex_traded_notional_total", self._notional),
            Reading("aurex_fees_total", self._fees),
            Reading("aurex_slippage_cost", self._slippage),
        ]

    def _add_fill(self, fill: Mapping[str, str]) -> None:
        price, quantity = Decimal(fill["price"]), Decimal(fill["quantity"])
        self._notional += price * quantity
        self._fees += Decimal(fill["fee"])
        reference = self._reference.get(fill["client_order_id"])
        if reference is not None:
            worse = price - reference if fill["side"] == OrderSide.BUY.value else reference - price
            self._slippage += worse * quantity


__all__ = ["METRICS", "LedgerTotals", "MetricsServer", "Reading"]
