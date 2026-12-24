"""Wczytywanie plików YAML z kwotami: liczby ułamkowe trafiają dalej jako tekst z pliku."""

from __future__ import annotations

from pathlib import Path

import yaml

from aurex_bots.core.errors import ConfigurationError


class _TextFloatLoader(yaml.SafeLoader):
    """``SafeLoader``, który nie zamienia ułamków na ``float``.

    Przejście przez ``float`` gubi cyfry powyżej siedemnastej, więc do ``Decimal`` trafiłaby
    inna kwota niż zapisana w pliku.
    """


def _plain_text(_loader: _TextFloatLoader, node: yaml.ScalarNode) -> str:
    return str(node.value)


_TextFloatLoader.add_constructor("tag:yaml.org,2002:float", _plain_text)


def load_yaml(path: Path, *, what: str) -> object:
    """Bezpieczny odczyt YAML z liczbami ułamkowymi jako tekstem, dokładnie jak w pliku."""
    try:
        text = path.read_text(encoding="utf-8")
        raw: object = yaml.load(text, Loader=_TextFloatLoader)  # noqa: S506 - z SafeLoader
    except (OSError, yaml.YAMLError) as exc:
        msg = f"Nie można wczytać {what} z {path}: {exc}"
        raise ConfigurationError(msg) from exc
    return raw


__all__ = ["load_yaml"]
