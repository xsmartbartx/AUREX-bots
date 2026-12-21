"""Wczytywanie plików YAML z kwotami: liczby ułamkowe trafiają dalej jako tekst."""

from __future__ import annotations

from pathlib import Path

import yaml

from aurex_bots.core.errors import ConfigurationError


def floats_as_text(value: object) -> object:
    """YAML zamienia ``0.25`` na float; kwoty przekazujemy dalej jako tekst do ``Decimal``."""
    if isinstance(value, float):
        return repr(value)
    if isinstance(value, dict):
        return {k: floats_as_text(v) for k, v in value.items()}
    if isinstance(value, list):
        return [floats_as_text(v) for v in value]
    return value


def load_yaml(path: Path, *, what: str) -> object:
    """Bezpieczny odczyt YAML (``safe_load``) z liczbami ułamkowymi jako tekstem."""
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        msg = f"Nie można wczytać {what} z {path}: {exc}"
        raise ConfigurationError(msg) from exc
    return floats_as_text(raw)


__all__ = ["floats_as_text", "load_yaml"]
