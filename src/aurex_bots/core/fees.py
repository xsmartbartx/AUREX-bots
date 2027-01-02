"""Harmonogram opłat giełdy: progi wolumenu 30-dniowego i stawki maker/taker."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from itertools import pairwise
from pathlib import Path
from typing import Self

from pydantic import Field, model_validator

from aurex_bots.core.config import load_yaml
from aurex_bots.core.enums import Liquidity
from aurex_bots.core.models import DomainModel
from aurex_bots.core.types import NonNegativeAmount

#: Stawka powyżej 1% prawie na pewno oznacza pomyłkę procent/ułamek.
_MAX_RATE = Decimal("0.01")


class FeeTier(DomainModel):
    """Próg opłat. Stawki jako ułamek: ``0.0040`` oznacza 0,40%."""

    min_volume: NonNegativeAmount
    taker_rate: NonNegativeAmount
    maker_rate: NonNegativeAmount

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.taker_rate >= _MAX_RATE or self.maker_rate >= _MAX_RATE:
            msg = "Stawki opłat podaje się jako ułamek (0.0040 = 0,40%), nie procent"
            raise ValueError(msg)
        return self

    def rate(self, liquidity: Liquidity) -> Decimal:
        return self.taker_rate if liquidity is Liquidity.TAKER else self.maker_rate


class FeeSchedule(DomainModel):
    """Progi uporządkowane rosnąco po ``min_volume``; pierwszy zaczyna się od zera.

    ``source`` i ``checked_on`` mówią, skąd i z jakiego dnia są stawki: cenniki giełd się
    zmieniają, a nieaktualny cennik fałszuje cały backtest.
    """

    source: str = Field(min_length=1)
    checked_on: date
    volume_currency: str = Field(min_length=1, max_length=16)
    tiers: tuple[FeeTier, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _check(self) -> Self:
        volumes = [tier.min_volume for tier in self.tiers]
        if volumes[0] != 0:
            msg = "Pierwszy próg opłat musi zaczynać się od wolumenu 0"
            raise ValueError(msg)
        if any(a >= b for a, b in pairwise(volumes)):
            msg = "Progi opłat muszą rosnąć ściśle po wolumenie"
            raise ValueError(msg)
        return self

    def tier_for(self, volume_30d: Decimal) -> FeeTier:
        """Próg obowiązujący przy danym wolumenie z ostatnich 30 dni."""
        if volume_30d < 0:
            msg = "Wolumen nie może być ujemny"
            raise ValueError(msg)
        chosen = self.tiers[0]
        for tier in self.tiers:
            if tier.min_volume <= volume_30d:
                chosen = tier
        return chosen


def load_fee_schedule(path: Path) -> FeeSchedule:
    return FeeSchedule.model_validate(load_yaml(path, what="cennika opłat"))


__all__ = ["FeeSchedule", "FeeTier", "load_fee_schedule"]
