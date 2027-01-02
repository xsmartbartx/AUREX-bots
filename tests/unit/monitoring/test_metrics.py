"""Wskaźniki: serwer HTTP i sumy z dziennika."""

from __future__ import annotations

import json
import re
from decimal import Decimal
from pathlib import Path

import httpx
from prometheus_client.parser import text_string_to_metric_families

from aurex_bots.core import OrderStatus
from aurex_bots.core.money import ZERO
from aurex_bots.monitoring import METRICS, LedgerTotals, MetricsServer, Reading
from aurex_bots.monitoring.metrics import Number
from tests.unit.paper.helpers import BOT, CLOSE, OPEN, Rig


def scrape(server: MetricsServer) -> dict[tuple[str, str], float]:
    answer = httpx.get(f"http://127.0.0.1:{server.port}/metrics", trust_env=False)
    answer.raise_for_status()
    samples = (s for f in text_string_to_metric_families(answer.text) for s in f.samples)
    return {
        (s.name, s.labels.get("limit") or s.labels.get("outcome", "")): s.value for s in samples
    }


def test_server_shows_the_last_snapshot() -> None:
    with MetricsServer(host="127.0.0.1", port=0, common={"role": "bot"}) as server:
        assert scrape(server) == {}
        server.update([Reading("aurex_equity", Decimal("10000.5"))])
        server.update(
            [
                Reading("aurex_equity", Decimal(9_990)),
                Reading("aurex_limit_used_ratio", Decimal("0.5"), {"limit": "a"}),
                Reading("aurex_limit_used_ratio", 1, {"limit": "b"}),
                Reading("aurex_fees_total", Decimal("5.5")),
            ]
        )
        assert scrape(server) == {
            ("aurex_equity", ""): 9990.0,
            ("aurex_limit_used_ratio", "a"): 0.5,
            ("aurex_limit_used_ratio", "b"): 1.0,
            ("aurex_fees_total", ""): 5.5,
        }


def readings(totals: LedgerTotals) -> dict[str, Number]:
    return {" ".join((r.name, *r.labels.values())): r.value for r in totals.readings()}


def test_totals_match_the_fills(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    totals = LedgerTotals(rig.session.ledger, BOT)
    rig.tick()
    rig.day(OPEN)
    first = readings(totals)
    rig.day(CLOSE)
    after = readings(totals)
    fills = [item.fill for item in rig.session.journal.fills()]
    assert len(fills) == 2
    assert first["aurex_fees_total"] == fills[0].fee
    assert after["aurex_fees_total"] == fills[0].fee + fills[1].fee
    assert after["aurex_traded_notional_total"] == sum(f.price * f.quantity for f in fills)
    assert after["aurex_decisions_total approved"] == 2
    assert after["aurex_decisions_total rejected"] == 0
    # Nowy proces liczy od początku dziennika i dostaje to samo.
    assert readings(LedgerTotals(rig.session.ledger, BOT)) == after
    rig.session.close()


def test_slippage_counts_from_the_first_known_mid(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    rig.tick()
    rig.day(OPEN)
    journal, totals = rig.session.journal, LedgerTotals(rig.session.ledger, BOT)
    before = readings(totals)["aurex_slippage_cost"]
    source, fill = rig.session.orders.orders()[0], journal.fills()[0].fill
    order = source.order.model_copy(update={"client_order_id": "nowe"})
    for status, mid in ((OrderStatus.SUBMITTED, 99_000), (OrderStatus.FILLED, 100_500)):
        journal.record_order(
            order, purpose="entry", status=status, filled=ZERO, reason="", mid=Decimal(mid)
        )
    update = {"fill_id": "nowe", "client_order_id": "nowe", "price": Decimal(99_200)}
    journal.record_fill(fill.model_copy(update=update), purpose="entry")
    assert readings(totals)["aurex_slippage_cost"] - before == 200 * fill.quantity
    rig.session.close()


def test_stop_loss_slippage_counts_from_its_trigger(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    rig.tick()
    rig.day(OPEN)
    before = readings(LedgerTotals(rig.session.ledger, BOT))
    rig.tick(89_000)
    rig.tick()
    (stop,) = (i.fill for i in rig.session.journal.fills() if i.purpose == "stop")
    after = readings(LedgerTotals(rig.session.ledger, BOT))
    cost = after["aurex_slippage_cost"] - before["aurex_slippage_cost"]
    assert cost == (90_000 - stop.price) * stop.quantity
    assert cost > 0
    rig.session.close()


def test_dashboard_uses_only_known_metrics() -> None:
    dashboard = Path(__file__).parents[3] / "ops/monitoring/grafana/dashboards/aurex-bots.json"
    panels = json.loads(dashboard.read_text(encoding="utf-8"))["panels"]
    queries = [target["expr"] for panel in panels for target in panel["targets"]]
    used = {name for query in queries for name in re.findall(r"aurex_\w+", query)}
    assert used <= METRICS.keys()
    # Każdy wskaźnik jest po to, żeby ktoś go widział.
    assert METRICS.keys() - used == {"aurex_position", "aurex_decisions_total", "aurex_open_orders"}
