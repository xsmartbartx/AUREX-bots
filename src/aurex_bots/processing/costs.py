"""Model kosztów transakcyjnych do backtestu i paper tradingu.

Koszt jednego wykonania = opłata giełdy + połowa spreadu + poślizg (+ finansowanie dla
kontraktów perpetual). Model nie ma wartości domyślnych: backtest bez jawnych założeń
kosztowych nie wystartuje (zasada z metodologii walidacji). Opłaty pochodzą z
harmonogramu giełdy (Kraken AssetPairs), spread kalibruje się z kwotowań.
"""

from __future__ import annotations

import statistics
from collections.abc import Iterable
from decimal import Decimal
from pathlib import Path
from typing import Self

from pydantic import Field, model_validator

from aurex_bots.core import (
    ConfigurationError,
    FeeSchedule,
    InstrumentType,
    Liquidity,
    OrderSide,
    Quote,
)
from aurex_bots.core.config import load_yaml
from aurex_bots.core.models import DomainModel
from aurex_bots.core.types import Amount, InstrumentId, NonNegativeAmount, PositiveAmount

_BPS = Decimal(10_000)
_FUNDING_PERIOD_HOURS = Decimal(8)


class SlippageModel(DomainModel):
    """Poślizg w punktach bazowych: ``base + impact * sqrt(nominał / średni dzienny obrót)``.

    Pierwiastkowy wpływ na cenę to standardowe przybliżenie (Almgren i in.); współczynnik
    trzeba skalibrować na własnych wykonaniach z paper/pilota.
    """

    base_bps: NonNegativeAmount
    impact_bps: NonNegativeAmount

    def bps(self, notional: Decimal, adv_notional: Decimal) -> Decimal:
        if adv_notional <= 0:
            msg = "Średni dzienny obrót musi być dodatni"
            raise ValueError(msg)
        return self.base_bps + self.impact_bps * (abs(notional) / adv_notional).sqrt()


class CostBreakdown(DomainModel):
    notional: NonNegativeAmount
    fill_price: PositiveAmount
    fee: NonNegativeAmount
    spread: NonNegativeAmount
    slippage: NonNegativeAmount
    funding: Amount
    total: Amount

    @property
    def total_bps(self) -> Decimal:
        return self.total / self.notional * _BPS if self.notional else Decimal(0)


class CostModel(DomainModel):
    instrument_id: InstrumentId
    instrument_type: InstrumentType
    fees: FeeSchedule
    volume_30d: NonNegativeAmount
    half_spread_bps: NonNegativeAmount
    slippage: SlippageModel
    latency_ms: int = Field(ge=0, description="Opóźnienie od decyzji do wykonania w backteście")
    funding_rate_per_8h: Amount

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.instrument_type is InstrumentType.SPOT and self.funding_rate_per_8h != 0:
            msg = "Rynek spot nie ma finansowania: funding_rate_per_8h musi być 0"
            raise ValueError(msg)
        return self

    def fee_rate(self, liquidity: Liquidity) -> Decimal:
        return self.fees.tier_for(self.volume_30d).rate(liquidity)

    def estimate(
        self,
        side: OrderSide,
        quantity: Decimal,
        reference_price: Decimal,
        *,
        liquidity: Liquidity,
        adv_notional: Decimal,
        holding_hours: Decimal = Decimal(0),
        multiplier: Decimal = Decimal(1),
    ) -> CostBreakdown:
        """Koszt wykonania ``quantity`` po cenie odniesienia (środek rynku).

        Zlecenie taker płaci połowę spreadu i poślizg; maker tylko opłatę (zakładamy
        wykonanie po swojej cenie limit). Finansowanie: long płaci dodatnią stopę.
        """
        if quantity <= 0 or reference_price <= 0:
            msg = "Ilość i cena odniesienia muszą być dodatnie"
            raise ValueError(msg)
        if holding_hours < 0:
            msg = "Czas trzymania nie może być ujemny"
            raise ValueError(msg)
        notional = quantity * reference_price * multiplier
        if liquidity is Liquidity.TAKER:
            spread_bps = self.half_spread_bps
            slip_bps = self.slippage.bps(notional, adv_notional)
        else:
            spread_bps = slip_bps = Decimal(0)
        direction = Decimal(1) if side is OrderSide.BUY else Decimal(-1)
        fill_price = reference_price * (1 + direction * (spread_bps + slip_bps) / _BPS)
        fee = quantity * fill_price * multiplier * self.fee_rate(liquidity)
        spread = notional * spread_bps / _BPS
        slippage = notional * slip_bps / _BPS
        periods = holding_hours / _FUNDING_PERIOD_HOURS
        funding = direction * notional * self.funding_rate_per_8h * periods
        return CostBreakdown(
            notional=notional,
            fill_price=fill_price,
            fee=fee,
            spread=spread,
            slippage=slippage,
            funding=funding,
            total=fee + spread + slippage + funding,
        )

    def round_trip_bps(self, notional: Decimal, *, adv_notional: Decimal) -> Decimal:
        """Koszt wejścia i wyjścia zleceniami taker, w punktach bazowych nominału."""
        price = Decimal(1)
        entry = self.estimate(
            OrderSide.BUY, notional, price, liquidity=Liquidity.TAKER, adv_notional=adv_notional
        )
        exit_ = self.estimate(
            OrderSide.SELL, notional, price, liquidity=Liquidity.TAKER, adv_notional=adv_notional
        )
        return (entry.total + exit_.total) / notional * _BPS


def calibrate_half_spread_bps(quotes: Iterable[Quote]) -> Decimal:
    """Mediana połowy spreadu z kwotowań (odporna na chwilowe rozjechanie arkusza)."""
    values = [q.half_spread_bps for q in quotes]
    if not values:
        msg = "Do kalibracji spreadu potrzeba co najmniej jednego kwotowania"
        raise ValueError(msg)
    return statistics.median(values)


class CostAssumptions(DomainModel):
    """Założenia z pliku YAML; opłaty dochodzą osobno z harmonogramu giełdy."""

    instrument_id: InstrumentId
    instrument_type: InstrumentType
    volume_30d: NonNegativeAmount
    half_spread_bps: NonNegativeAmount
    slippage: SlippageModel
    latency_ms: int = Field(ge=0)
    funding_rate_per_8h: Amount
    source: str = Field(min_length=1, description="Skąd wzięły się liczby (kalibracja, data)")


def load_cost_assumptions(path: Path) -> list[CostAssumptions]:
    raw = load_yaml(path, what="założeń kosztowych")
    items = raw.get("instruments") if isinstance(raw, dict) else None
    if not isinstance(items, list) or not items:
        msg = f"{path}: oczekiwano niepustej listy 'instruments'"
        raise ConfigurationError(msg)
    return [CostAssumptions.model_validate(item) for item in items]


def build_cost_model(assumptions: CostAssumptions, fees: FeeSchedule) -> CostModel:
    return CostModel(
        instrument_id=assumptions.instrument_id,
        instrument_type=assumptions.instrument_type,
        fees=fees,
        volume_30d=assumptions.volume_30d,
        half_spread_bps=assumptions.half_spread_bps,
        slippage=assumptions.slippage,
        latency_ms=assumptions.latency_ms,
        funding_rate_per_8h=assumptions.funding_rate_per_8h,
    )


__all__ = [
    "CostAssumptions",
    "CostBreakdown",
    "CostModel",
    "SlippageModel",
    "build_cost_model",
    "calibrate_half_spread_bps",
    "load_cost_assumptions",
]
