"""Strategie na koszyku akcji: raz na sesję, po zamknięciu, na danych do tej sesji włącznie.

Strategia porównuje spółki między sobą, więc dostaje całą tablicę cen, a nie pojedyncze świece.
Zwraca wyjścia oraz wejścia od najważniejszego, każde z odległością stop-lossa. Wielkości
pozycji nie zna, liczy ją ``risk``. Ten sam kod działa w backteście i na koncie paper.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import ClassVar, Protocol

import numpy as np
from pydantic import Field

from aurex_bots.core.models import DomainModel
from aurex_bots.processing.stock_panel import (
    BoolArray,
    FloatArray,
    StockPanel,
    atr_share,
    previous_extreme,
    relative_strength,
    rolling_mean,
    shifted,
)


class StockUniverseRules(DomainModel):
    """Które spółki wolno kupić danego dnia, na podstawie danych sprzed decyzji."""

    size: int = Field(gt=0)
    min_price: float = Field(gt=0)
    turnover_days: int = Field(gt=0)
    #: Tyle sesji bez przerwy musi mieć za sobą spółka.
    min_history_days: int = Field(gt=0)


def liquid_universe(panel: StockPanel, rules: StockUniverseRules) -> BoolArray:
    """W każdej sesji ``size`` spółek o najwyższym średnim obrocie."""
    turnover = rolling_mean(panel.turnover(), rules.turnover_days)
    seasoned = ~np.isnan(rolling_mean(panel.close, rules.min_history_days))
    with np.errstate(invalid="ignore"):
        allowed = seasoned & (panel.close >= rules.min_price) & ~np.isnan(turnover)
    ranked = np.where(allowed, turnover, -np.inf)
    members = np.zeros_like(allowed)
    count = min(rules.size, ranked.shape[1])
    best = np.argpartition(-ranked, count - 1, axis=1)[:, :count]
    np.put_along_axis(members, best, values=True, axis=1)
    return members & allowed


@dataclass(frozen=True, slots=True)
class StockHoldings:
    """Kolumny tablicy, których dotyczy stan konta w chwili decyzji."""

    #: Otwarte pozycje i liczba zamknięć sesji od wejścia, z sesją wejścia włącznie.
    held: Mapping[int, int] = field(default_factory=dict)
    #: Pozycje zamknięte stop-lossem i liczba zamknięć sesji od tego czasu.
    stopped: Mapping[int, int] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class StockEntry:
    column: int
    #: Odległość stop-lossa od ceny, jako jej ułamek.
    stop_share: float
    rationale: str


@dataclass(frozen=True, slots=True)
class EntryScan:
    """Z czego strategia wybierała wejścia. Tylko do wyjaśnienia, na zlecenia nie wpływa."""

    rising_market: bool
    #: Liczba spółek w koszyku.
    basket: int
    #: Kolumny z sygnałem, także przy zamkniętym filtrze rynku i ponad liczbę wolnych miejsc.
    signals: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class StockDecision:
    exits: Mapping[int, str] = field(default_factory=dict)
    entries: tuple[StockEntry, ...] = ()
    #: ``None``, gdy tego dnia strategia w ogóle nie szukała wejść.
    scan: EntryScan | None = None


class StockSignals(Protocol):
    def decide(self, row: int, holdings: StockHoldings) -> StockDecision:
        """Decyzja po zamknięciu sesji ``row``, do wykonania na następnej."""
        ...


class StockStrategy(Protocol):
    name: ClassVar[str]
    version: ClassVar[str]

    @property
    def warmup(self) -> int:
        """Ile sesji historii potrzeba przed pierwszą decyzją."""
        ...

    def prepare(self, panel: StockPanel, eligible: BoolArray) -> StockSignals: ...


class _Common(DomainModel):
    """Parametry wspólne: filtr rynku, stop-loss i liczba miejsc w portfelu."""

    slots: int = Field(gt=0)
    trend_days: int = Field(gt=1)
    atr_days: int = Field(gt=1)
    stop_atr: float = Field(gt=0)
    cooldown_days: int = Field(ge=0)


#: Stop-loss bliżej niż 1% to szum, a dalej niż 50% nie chroni przed niczym.
_STOP_RANGE = (0.01, 0.50)


@dataclass(frozen=True, slots=True)
class _Base:
    params: _Common
    eligible: BoolArray
    close: FloatArray
    trend: FloatArray
    atr: FloatArray
    rising_market: BoolArray

    @classmethod
    def of(cls, params: _Common, panel: StockPanel, eligible: BoolArray) -> _Base:
        prices = panel.adjusted()
        market_trend = rolling_mean(panel.market, params.trend_days)
        with np.errstate(invalid="ignore"):
            rising = panel.market > market_trend
        return cls(
            params=params,
            eligible=eligible,
            close=prices.close,
            trend=rolling_mean(prices.close, params.trend_days),
            atr=atr_share(prices, params.atr_days),
            rising_market=rising,
        )

    def decision(
        self,
        row: int,
        holdings: StockHoldings,
        exits: Mapping[int, str],
        *,
        candidates: BoolArray,
        score: FloatArray,
        rationale: str,
    ) -> StockDecision:
        """Najlepsi kandydaci na wolne miejsca; przy remisie decyduje kolejność kolumn."""
        with np.errstate(invalid="ignore"):
            allowed = candidates & self.eligible[row] & np.isfinite(score) & (self.atr[row] > 0)
        blocked = {c for c, n in holdings.stopped.items() if n <= self.params.cooldown_days}
        allowed[[*holdings.held, *blocked]] = False
        columns = np.flatnonzero(allowed)
        scan = EntryScan(
            rising_market=bool(self.rising_market[row]),
            basket=int(np.count_nonzero(self.eligible[row])),
            signals=tuple(columns.tolist()),
        )
        free = self.params.slots - (len(holdings.held) - len(exits))
        if free <= 0 or not scan.rising_market:
            return StockDecision(exits, scan=scan)
        best = columns[np.argsort(-score[columns], kind="stable")][:free]
        entries = tuple(
            StockEntry(
                column=int(c),
                stop_share=float(np.clip(self.params.stop_atr * self.atr[row, c], *_STOP_RANGE)),
                rationale=f"{rationale} {score[c]:.4g}",
            )
            for c in best
        )
        return StockDecision(exits, entries, scan)


# --- rotacja momentum ------------------------------------------------------------------------


class MomentumRotationParams(_Common):
    lookback_days: int = Field(gt=1)
    #: Ostatni miesiąc pomijamy: krótkoterminowo zwycięzcy częściej się cofają.
    skip_days: int = Field(ge=0)
    #: Pozycja zostaje, dopóki spółka jest w rankingu nie dalej niż na tej wielokrotności miejsc.
    keep_multiple: int = Field(ge=1)


@dataclass(frozen=True, slots=True)
class _MomentumSignals:
    base: _Base
    params: MomentumRotationParams
    momentum: FloatArray
    new_week: BoolArray

    def decide(self, row: int, holdings: StockHoldings) -> StockDecision:
        if not self.new_week[row]:
            return StockDecision()
        base, score = self.base, self.momentum[row]
        with np.errstate(invalid="ignore"):
            strong = base.eligible[row] & (base.close[row] > base.trend[row]) & (score > 0)
        columns = np.flatnonzero(strong & ~np.isnan(score))
        order = columns[np.argsort(-score[columns], kind="stable")]
        kept = {int(c) for c in order[: self.params.slots * self.params.keep_multiple]}
        exits = {
            c: "spółka wypadła z czołówki"
            for c in sorted(holdings.held)
            if c not in kept and not np.isnan(base.close[row, c])
        }
        return base.decision(
            row, holdings, exits, candidates=strong, score=score, rationale="momentum"
        )


class MomentumRotation:
    """Raz w tygodniu kupuje spółki, które najmocniej urosły w ostatnim roku."""

    name: ClassVar[str] = "stock_momentum"
    version: ClassVar[str] = "0.1.0"

    def __init__(self, params: MomentumRotationParams) -> None:
        self.params = params

    @property
    def warmup(self) -> int:
        return max(self.params.lookback_days + 1, self.params.trend_days)

    def prepare(self, panel: StockPanel, eligible: BoolArray) -> StockSignals:
        p = self.params
        base = _Base.of(p, panel, eligible)
        recent, old = shifted(base.close, p.skip_days), shifted(base.close, p.lookback_days)
        weeks = [d.isocalendar()[:2] for d in panel.days]
        # Pierwsza sesja tygodnia, bo da się ją rozpoznać bez znajomości następnej.
        new_week = np.array([i > 0 and w != weeks[i - 1] for i, w in enumerate(weeks)])
        return _MomentumSignals(base, p, recent / old - 1, new_week)


# --- cofnięcie w trendzie --------------------------------------------------------------------


class PullbackParams(_Common):
    rsi_days: int = Field(gt=0)
    entry_rsi: float = Field(gt=0, lt=50)
    exit_mean_days: int = Field(gt=1)
    max_holding_days: int = Field(gt=0)


@dataclass(frozen=True, slots=True)
class _PullbackSignals:
    base: _Base
    params: PullbackParams
    rsi: FloatArray
    exit_mean: FloatArray

    def decide(self, row: int, holdings: StockHoldings) -> StockDecision:
        base, close = self.base, self.base.close[row]
        exits = {}
        for c, sessions in sorted(holdings.held.items()):
            if np.isnan(close[c]):
                continue  # bez handlu nie ma ani sygnału, ani jak sprzedać
            if close[c] > self.exit_mean[row, c]:
                exits[c] = "cena wróciła ponad krótką średnią"
            elif sessions >= self.params.max_holding_days:
                exits[c] = f"minęło {sessions} sesji"
        with np.errstate(invalid="ignore", divide="ignore"):
            dipped = (close > base.trend[row]) & (self.rsi[row] < self.params.entry_rsi)
            # Najpierw spółki, które spadły najmocniej względem swojej zwykłej zmienności.
            drop = (self.exit_mean[row] / close - 1) / base.atr[row]
        return base.decision(
            row, holdings, exits, candidates=dipped, score=drop, rationale="spadek"
        )


class Pullback:
    """Kupuje krótkie spadki spółek w trendzie wzrostowym i sprzedaje odbicie."""

    name: ClassVar[str] = "stock_pullback"
    version: ClassVar[str] = "0.1.0"

    def __init__(self, params: PullbackParams) -> None:
        self.params = params

    @property
    def warmup(self) -> int:
        return self.params.trend_days

    def prepare(self, panel: StockPanel, eligible: BoolArray) -> StockSignals:
        p = self.params
        base = _Base.of(p, panel, eligible)
        return _PullbackSignals(
            base,
            p,
            relative_strength(base.close, p.rsi_days),
            rolling_mean(base.close, p.exit_mean_days),
        )


# --- wybicie ---------------------------------------------------------------------------------


class BreakoutParams(_Common):
    entry_days: int = Field(gt=1)
    exit_days: int = Field(gt=1)


@dataclass(frozen=True, slots=True)
class _BreakoutSignals:
    base: _Base
    highest: FloatArray
    lowest: FloatArray

    def decide(self, row: int, holdings: StockHoldings) -> StockDecision:
        base, close = self.base, self.base.close[row]
        exits = {
            c: "nowy dołek"
            for c in sorted(holdings.held)
            if not np.isnan(close[c]) and close[c] < self.lowest[row, c]
        }
        with np.errstate(invalid="ignore", divide="ignore"):
            broke = (close > self.highest[row]) & (close > base.trend[row])
            # Najpierw wybicia najsilniejsze względem zwykłej zmienności spółki.
            strength = (close / self.highest[row] - 1) / base.atr[row]
        return base.decision(
            row, holdings, exits, candidates=broke, score=strength, rationale="wybicie"
        )


class Breakout:
    """Kupuje spółki na szczycie z wielu miesięcy i trzyma do nowego dołka."""

    name: ClassVar[str] = "stock_breakout"
    version: ClassVar[str] = "0.1.0"

    def __init__(self, params: BreakoutParams) -> None:
        self.params = params

    @property
    def warmup(self) -> int:
        return max(self.params.entry_days + 1, self.params.trend_days)

    def prepare(self, panel: StockPanel, eligible: BoolArray) -> StockSignals:
        p = self.params
        base = _Base.of(p, panel, eligible)
        return _BreakoutSignals(
            base,
            previous_extreme(base.close, p.entry_days, highest=True),
            previous_extreme(base.close, p.exit_days, highest=False),
        )


__all__ = [
    "Breakout",
    "BreakoutParams",
    "EntryScan",
    "MomentumRotation",
    "MomentumRotationParams",
    "Pullback",
    "PullbackParams",
    "StockDecision",
    "StockEntry",
    "StockHoldings",
    "StockSignals",
    "StockStrategy",
    "StockUniverseRules",
    "liquid_universe",
]
