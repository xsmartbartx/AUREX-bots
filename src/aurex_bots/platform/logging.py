"""Logi w schemacie repozytorium: timestamp, module, event, severity, details.

Każdy wpis to jedna linia JSON. Pola, których nazwa wskazuje na sekret (klucz,
token, hasło, podpis), są zastępowane znacznikiem ``[REDACTED]`` na każdym
poziomie zagnieżdżenia, zanim wpis opuści proces.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import Decimal
from enum import Enum
from typing import Any

from aurex_bots.core.enums import Severity

#: Własny poziom dla zdarzeń bezpieczeństwa, powyżej ERROR.
SECURITY_LEVEL = 45
logging.addLevelName(SECURITY_LEVEL, Severity.SECURITY.value)

_LEVELS = {
    Severity.INFO: logging.INFO,
    Severity.WARN: logging.WARNING,
    Severity.ERROR: logging.ERROR,
    Severity.SECURITY: SECURITY_LEVEL,
}
_SEVERITY_BY_LEVEL = {level: severity for severity, level in _LEVELS.items()}

REDACTED = "[REDACTED]"
_SECRET_KEY = re.compile(
    r"(secret|token|password|passwd|passphrase|api[_-]?key|private[_-]?key|signature|"
    r"authorization|cookie|otp|totp|seed|mnemonic)",
    re.IGNORECASE,
)


def redact(value: Any) -> Any:
    """Zwraca kopię struktury z zamaskowanymi wartościami pól wrażliwych."""
    if isinstance(value, Mapping):
        return {
            str(k): REDACTED if _SECRET_KEY.search(str(k)) else redact(v) for k, v in value.items()
        }
    if isinstance(value, list | tuple | set | frozenset):
        return [redact(v) for v in value]
    return value


def _json_default(value: object) -> object:
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat()
    if isinstance(value, Enum):
        return value.value
    return repr(value)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        details = getattr(record, "details", None) or {}
        payload = {
            "timestamp": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "module": getattr(record, "aurex_module", record.name),
            "event": getattr(record, "event", record.getMessage()),
            "severity": _SEVERITY_BY_LEVEL.get(record.levelno, Severity.INFO).value,
            "details": redact(details),
        }
        return json.dumps(payload, default=_json_default, ensure_ascii=False, sort_keys=True)


class EventLogger:
    """Logger modułu. Użycie: ``log.event("risk.decision", Severity.INFO, outcome=...)``."""

    def __init__(self, module: str, logger: logging.Logger | None = None) -> None:
        self._module = module
        self._logger = logger or logging.getLogger(f"aurex_bots.{module}")

    def event(self, event: str, severity: Severity = Severity.INFO, **details: Any) -> None:
        self._logger.log(
            _LEVELS[severity],
            event,
            extra={"aurex_module": self._module, "event": event, "details": details},
        )


def configure_logging(level: int = logging.INFO, stream: Any = None) -> logging.Handler:
    """Ustawia logowanie JSON na korzeniu hierarchii ``aurex_bots``."""
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger("aurex_bots")
    root.handlers[:] = [handler]
    root.setLevel(level)
    root.propagate = False
    return handler


def get_logger(module: str) -> EventLogger:
    return EventLogger(module)
