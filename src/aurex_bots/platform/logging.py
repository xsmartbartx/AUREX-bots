"""Logi w schemacie repozytorium: timestamp, module, event, severity, details.

Każdy wpis to jedna linia JSON. Pola, których nazwa wskazuje na sekret (klucz,
token, hasło, podpis), są zastępowane znacznikiem ``[REDACTED]`` na każdym
poziomie zagnieżdżenia, zanim wpis opuści proces.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import re
from collections.abc import Mapping
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import Enum
from typing import Any

from pydantic import BaseModel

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
_SEVERITY_BY_LEVEL[logging.CRITICAL] = Severity.ERROR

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


_MAX_DEPTH = 20


def _normalize_scalar(value: Any) -> tuple[bool, Any]:
    """Zwraca ``(True, wynik)`` dla typów prostych, ``(False, None)`` dla pozostałych."""
    if value is None or isinstance(value, bool | int | float | str):
        return True, value
    if isinstance(value, Decimal):
        return True, str(value)
    if isinstance(value, datetime):
        return True, value.astimezone(UTC).isoformat()
    if isinstance(value, date):
        return True, value.isoformat()
    if isinstance(value, BaseException):
        return True, {"exception": type(value).__name__}
    return False, None


def _model_fields(model: BaseModel) -> dict[str, Any]:
    """Pola modelu bez schodzenia w głąb (``model_dump`` pada na odwołaniach cyklicznych).

    Pola wyłączone z serializacji (``exclude``) pomijamy, tak jak robi to ``model_dump``.
    """
    fields = {}
    for name, info in type(model).model_fields.items():
        value = getattr(model, name, None)
        if info.exclude or (info.exclude_if is not None and info.exclude_if(value)):
            continue
        fields[name] = value
    return fields | (model.model_extra or {})


def normalize(value: Any, _depth: int = 0) -> Any:
    """Sprowadza szczegóły zdarzenia do typów JSON przed maskowaniem.

    Modele Pydantic i dataclassy stają się słownikami, więc ich pola wrażliwe też
    zostaną zamaskowane. Wyjątki zostawiają tylko nazwę typu (komunikat może zawierać
    sekret), a nieznane obiekty tylko nazwę typu zamiast ``repr``. Pola obiektów
    przechodzą przez tę samą funkcję, więc limit głębokości obejmuje też cykle.
    """
    if _depth > _MAX_DEPTH:
        return "<za głęboko>"
    handled, result = _normalize_scalar(value)
    if handled:
        return result
    if isinstance(value, Enum):
        result = value.value
    elif isinstance(value, BaseModel):
        result = _model_fields(value)
    elif dataclasses.is_dataclass(value) and not isinstance(value, type):
        result = {f.name: getattr(value, f.name, None) for f in dataclasses.fields(value)}
    elif isinstance(value, Mapping):
        return {str(k): normalize(v, _depth + 1) for k, v in value.items()}
    elif isinstance(value, list | tuple | set | frozenset):
        return [normalize(v, _depth + 1) for v in value]
    else:
        return f"<{type(value).__name__}>"
    return normalize(result, _depth + 1)


def _severity(levelno: int) -> Severity:
    if levelno in _SEVERITY_BY_LEVEL:
        return _SEVERITY_BY_LEVEL[levelno]
    if levelno >= logging.ERROR:
        return Severity.ERROR  # w tym CRITICAL
    if levelno >= logging.WARNING:
        return Severity.WARN
    return Severity.INFO


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        details = getattr(record, "details", None) or {}
        payload = {
            "timestamp": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "module": getattr(record, "aurex_module", record.name),
            "event": getattr(record, "event", record.getMessage()),
            "severity": _severity(record.levelno).value,
            "details": redact(normalize(details)),
        }
        return json.dumps(payload, ensure_ascii=False, sort_keys=True)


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
