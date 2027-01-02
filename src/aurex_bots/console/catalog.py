"""Strategie z wynikiem badania: plik, który właściciel widzi w panelu."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from pydantic import Field, ValidationError

from aurex_bots.core import ConfigurationError
from aurex_bots.core.config import load_yaml
from aurex_bots.core.models import DomainModel


class StudiedStrategy(DomainModel):
    name: str = Field(min_length=1)
    title: str = Field(min_length=1)
    market: str
    studied_on: date
    #: Czy strategia przeszła bramkę B2.
    passed: bool
    verdict: str = Field(min_length=1)


class Catalog(DomainModel):
    strategies: tuple[StudiedStrategy, ...] = Field(min_length=1)

    @property
    def none_passed(self) -> bool:
        return not any(s.passed for s in self.strategies)

    def find(self, name: str) -> StudiedStrategy | None:
        return next((s for s in self.strategies if s.name == name), None)


def load_catalog(path: Path) -> Catalog:
    try:
        return Catalog.model_validate(load_yaml(path, what="listy strategii"))
    except ValidationError as exc:
        msg = f"Lista strategii {path} jest niepoprawna: {exc}"
        raise ConfigurationError(msg) from exc


__all__ = ["Catalog", "StudiedStrategy", "load_catalog"]
