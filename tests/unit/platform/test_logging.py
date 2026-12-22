import dataclasses
import io
import json
import logging
from datetime import UTC, datetime
from decimal import Decimal

from pydantic import BaseModel, Field

from aurex_bots.core import KillSwitchLevel, Severity
from aurex_bots.platform.logging import REDACTED, configure_logging, get_logger, redact


def test_redacts_nested_secrets() -> None:
    data = {
        "venue": "KRAKEN",
        "api_key": "abc",
        "nested": {"apiSecret": "x", "Authorization": "Bearer y", "items": [{"token": "t"}]},
        "otp_code": "123456",
    }
    result = redact(data)
    assert result["venue"] == "KRAKEN"
    assert result["api_key"] == REDACTED
    assert result["nested"]["apiSecret"] == REDACTED
    assert result["nested"]["Authorization"] == REDACTED
    assert result["nested"]["items"][0]["token"] == REDACTED
    assert result["otp_code"] == REDACTED


def test_log_line_follows_repository_schema() -> None:
    stream = io.StringIO()
    configure_logging(stream=stream)
    log = get_logger("risk")
    log.event(
        "risk.decision",
        Severity.INFO,
        outcome="accepted",
        quantity=Decimal("0.01784"),
        at=datetime(2026, 12, 21, tzinfo=UTC),
        level=KillSwitchLevel.NONE,
        password="hunter2",  # noqa: S106
    )
    log.event("webhook.bad_secret", Severity.SECURITY, source="tradingview")

    first, second = (json.loads(line) for line in stream.getvalue().splitlines())
    assert set(first) == {"timestamp", "module", "event", "severity", "details"}
    assert first["module"] == "risk"
    assert first["event"] == "risk.decision"
    assert first["severity"] == "INFO"
    assert first["details"]["quantity"] == "0.01784"
    assert first["details"]["at"] == "2026-12-21T00:00:00+00:00"
    assert first["details"]["level"] == 0
    assert first["details"]["password"] == REDACTED
    assert second["severity"] == "SECURITY"


@dataclasses.dataclass
class _Config:
    venue: str
    api_key: str


class _Creds(BaseModel):
    user: str
    secret: str


class _Opaque:
    def __repr__(self) -> str:
        return "Opaque(token=leaked)"


def test_objects_are_normalized_before_redaction() -> None:
    stream = io.StringIO()
    configure_logging(stream=stream)
    get_logger("integration").event(
        "kraken.config",
        Severity.WARN,
        config=_Config(venue="KRAKEN", api_key="k"),
        creds=_Creds(user="u", secret="s"),  # noqa: S106 - wartość testowa
        error=RuntimeError("api_key=leaked"),
        other=_Opaque(),
    )
    line = stream.getvalue()
    assert "leaked" not in line
    details = json.loads(line)["details"]
    assert details["config"] == {"venue": "KRAKEN", "api_key": REDACTED}
    assert details["creds"] == {"user": "u", "secret": REDACTED}
    assert details["error"] == {"exception": "RuntimeError"}
    assert details["other"] == "<_Opaque>"


class _WithHidden(BaseModel):
    login: str
    credential: str = Field(exclude=True)
    note: str = Field(default="", exclude_if=lambda v: v == "ukryj")


def test_fields_excluded_from_serialization_are_not_logged() -> None:
    stream = io.StringIO()
    configure_logging(stream=stream)
    get_logger("risk").event(
        "risk.x",
        Severity.INFO,
        a=_WithHidden(login="ok", credential="tajne", note="ukryj"),
        b=_WithHidden(login="ok", credential="tajne", note="widoczne"),
    )
    details = json.loads(stream.getvalue())["details"]
    assert details == {"a": {"login": "ok"}, "b": {"login": "ok", "note": "widoczne"}}


def test_critical_maps_to_error() -> None:
    stream = io.StringIO()
    configure_logging(stream=stream)
    logging.getLogger("aurex_bots.risk").critical("risk.failed")
    assert json.loads(stream.getvalue())["severity"] == "ERROR"


@dataclasses.dataclass
class _Node:
    api_key: str
    child: "_Node | None" = None


class _ModelNode(BaseModel):
    api_key: str
    child: "_ModelNode | None" = None


def test_self_referencing_objects_do_not_break_logging() -> None:
    node = _Node(api_key="tajne-1")
    node.child = node
    model = _ModelNode(api_key="tajne-2")
    model.child = model
    stream = io.StringIO()
    configure_logging(stream=stream)
    get_logger("risk").event("risk.cycle", Severity.INFO, node=node, model=model)
    line = stream.getvalue()
    assert json.loads(line)["details"]["node"]["api_key"] == REDACTED
    assert json.loads(line)["details"]["model"]["child"]["api_key"] == REDACTED
    assert "za głęboko" in line
    assert "tajne" not in line
