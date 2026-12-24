"""Modele domeny (załącznik C dokumentacji).

Wszystkie modele są niezmienne (``frozen``) i odrzucają nieznane pola. Kwoty są
``Decimal``, czas jest w UTC. Modele nie zawierają logiki biznesowej poza
niezmiennikami samych danych.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from datetime import date, timedelta
from decimal import Decimal
from types import MappingProxyType
from typing import Annotated, Literal, Self

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, PlainSerializer, model_validator

from aurex_bots.core.enums import (
    BotMode,
    Direction,
    Initiator,
    InstrumentStatus,
    InstrumentType,
    IntentAction,
    KillSwitchLevel,
    Lifecycle,
    OrderSide,
    OrderStatus,
    OrderType,
    ParseStatus,
    RiskOutcome,
    SourceStatus,
    TimeInForce,
)
from aurex_bots.core.money import ZERO, ceil_to_step, floor_to_step, is_multiple_of
from aurex_bots.core.types import (
    Amount,
    ContentHash,
    Fraction,
    Identifier,
    InstrumentId,
    NonNegativeAmount,
    Percent,
    PositiveAmount,
    SemVer,
    Symbol,
    UtcDatetime,
    VaultRef,
    VenueName,
    make_instrument_id,
)


def _freeze_map(value: Mapping[str, str]) -> Mapping[str, str]:
    return MappingProxyType(dict(value))


#: Mapa tylko do odczytu (np. odnośniki do modeli bota); serializowana jako zwykły słownik.
FrozenStrMap = Annotated[
    Mapping[str, str],
    AfterValidator(_freeze_map),
    PlainSerializer(dict, return_type=dict[str, str]),
]


class DomainModel(BaseModel):
    """Baza modeli domeny: niezmienne, bez nieznanych pól."""

    model_config = ConfigDict(frozen=True, extra="forbid", validate_default=True)


# --- Instrument i konto ------------------------------------------------------


class Instrument(DomainModel):
    instrument_id: InstrumentId
    venue: VenueName
    symbol: Symbol
    type: InstrumentType
    base_currency: str = Field(min_length=1, max_length=16)
    quote_currency: str = Field(min_length=1, max_length=16)
    price_increment: PositiveAmount
    size_increment: PositiveAmount
    min_quantity: PositiveAmount
    min_notional: NonNegativeAmount = ZERO
    multiplier: PositiveAmount = Decimal(1)
    #: Wymagane: zero po cichu zaniżałoby ryzyko liczone przez silnik ryzyka.
    taker_fee_rate: NonNegativeAmount
    status: InstrumentStatus = InstrumentStatus.ACTIVE

    @model_validator(mode="after")
    def _check_consistency(self) -> Self:
        if self.instrument_id != make_instrument_id(self.symbol, self.venue):
            msg = f"instrument_id {self.instrument_id} != {self.symbol}.{self.venue}"
            raise ValueError(msg)
        if not is_multiple_of(self.min_quantity, self.size_increment):
            msg = "min_quantity musi być wielokrotnością size_increment"
            raise ValueError(msg)
        if self.taker_fee_rate >= Decimal("0.01"):
            msg = "taker_fee_rate podaje się jako ułamek (0.0026 = 0,26%), nie procent"
            raise ValueError(msg)
        return self

    def floor_quantity(self, quantity: Decimal) -> Decimal:
        """Ilość zaokrąglona w dół do kroku ilości."""
        return floor_to_step(quantity, self.size_increment)

    def round_price(self, price: Decimal, *, up: bool) -> Decimal:
        """Cena zaokrąglona do kroku ceny w górę (``up=True``) albo w dół."""
        if up:
            return ceil_to_step(price, self.price_increment)
        return floor_to_step(price, self.price_increment)

    def notional(self, quantity: Decimal, price: Decimal) -> Decimal:
        """Wartość nominalna ``|quantity| * price * multiplier``."""
        return abs(quantity) * price * self.multiplier


class Account(DomainModel):
    """Konto lub subkonto na giełdzie. Przechowuje tylko odnośnik do klucza."""

    account_id: Identifier
    venue: VenueName
    vault_key_ref: VaultRef
    allocated_capital: PositiveAmount
    currency: str = Field(min_length=1, max_length=16)
    is_paper: bool = True


# --- Bot ---------------------------------------------------------------------


class BotRiskConfig(DomainModel):
    """Limity bota. Nie mogą przekraczać polityki ryzyka (sprawdza moduł risk)."""

    risk_per_trade_pct: Percent
    daily_loss_limit_pct: Percent
    max_drawdown_pct: Percent
    max_effective_leverage: PositiveAmount
    max_orders_per_minute: int = Field(gt=0, le=600)


class BotSignalsConfig(DomainModel):
    sources: tuple[Identifier, ...] = ()
    min_source_status: SourceStatus = SourceStatus.APPROVED


_TRIAL_STAGES = frozenset({Lifecycle.DRAFT, Lifecycle.PAPER})


class TechnicalTrial(DomainModel):
    """Zgoda na konto paper bez bramki B2: sprawdza program, a nie strategię."""

    decided_on: date
    reason: str = Field(min_length=1)


class BotConfig(DomainModel):
    """Konfiguracja bota (załącznik E)."""

    bot_id: Identifier
    strategy: Identifier
    strategy_version: SemVer
    mode: BotMode = BotMode.L1
    lifecycle: Lifecycle = Lifecycle.DRAFT
    venue: VenueName
    account: Identifier
    instruments: tuple[Symbol, ...] = Field(min_length=1)
    risk: BotRiskConfig
    signals: BotSignalsConfig = BotSignalsConfig()
    models: FrozenStrMap = Field(default_factory=lambda: MappingProxyType({}))
    technical_trial: TechnicalTrial | None = None

    @model_validator(mode="after")
    def _check(self) -> Self:
        paper_only = self.account == "paper" and self.lifecycle in _TRIAL_STAGES
        if self.technical_trial is not None and not paper_only:
            msg = "Próba techniczna jest możliwa tylko na koncie paper i na etapie paper"
            raise ValueError(msg)
        if len(set(self.instruments)) != len(self.instruments):
            msg = "Instrumenty bota nie mogą się powtarzać"
            raise ValueError(msg)
        if self.signals.min_source_status in {SourceStatus.QUARANTINE, SourceStatus.SUSPENDED}:
            msg = "Bot może korzystać tylko ze źródeł obserwowanych lub zatwierdzonych"
            raise ValueError(msg)
        return self

    @property
    def instrument_ids(self) -> tuple[str, ...]:
        return tuple(make_instrument_id(symbol, self.venue) for symbol in self.instruments)


# --- Sygnał ------------------------------------------------------------------


class SignalEntry(DomainModel):
    type: Literal["limit", "market"]
    price: PositiveAmount | None = None

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.type == "limit" and self.price is None:
            msg = "Wejście typu limit wymaga ceny"
            raise ValueError(msg)
        return self


class Signal(DomainModel):
    """Sygnał we wspólnym formacie (załącznik D).

    Do oceny źródła liczy się wyłącznie ``received_at`` (nasz zegar);
    ``source_claimed_at`` jest zapisywane tylko informacyjnie.
    """

    signal_id: Identifier
    source_id: Identifier
    received_at: UtcDatetime
    source_claimed_at: UtcDatetime | None = None
    instrument_id: InstrumentId
    direction: Direction
    entry: SignalEntry
    stop_loss: PositiveAmount | None = None
    targets: tuple[PositiveAmount, ...] = ()
    horizon: timedelta | None = None
    confidence: Fraction | None = None
    content_hash: ContentHash
    parse_status: ParseStatus

    @staticmethod
    def hash_content(raw: bytes) -> str:
        """Odcisk treści wiadomości źródłowej (wykrywa edycje i usunięcia)."""
        return "sha256:" + hashlib.sha256(raw).hexdigest()


# --- Intencja i decyzja ryzyka ---------------------------------------------


class PositionIntent(DomainModel):
    """Wynik strategii: czego bot chce, nie zlecenie.

    Strategia nie podaje wielkości nowej pozycji. Wielkość liczy silnik ryzyka
    z ryzyka na transakcję, odległości stop-lossa i pewności (``confidence``).
    """

    intent_id: Identifier
    bot_id: Identifier
    instrument_id: InstrumentId
    created_at: UtcDatetime
    action: IntentAction
    direction: Direction
    entry_price: PositiveAmount | None = None
    stop_loss: PositiveAmount | None = None
    take_profit: PositiveAmount | None = None
    confidence: Fraction = Decimal(1)
    quantity: PositiveAmount | None = None
    rationale: str = Field(min_length=1, max_length=2000)
    signal_ids: tuple[Identifier, ...] = ()
    feature_refs: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.action is IntentAction.OPEN:
            if self.stop_loss is None:
                msg = "Intencja otwarcia wymaga stop-lossa"
                raise ValueError(msg)
            if self.quantity is not None:
                msg = "Wielkość nowej pozycji ustala silnik ryzyka, nie strategia"
                raise ValueError(msg)
            if self.entry_price is not None:
                self._check_levels(self.entry_price)
        elif any(v is not None for v in (self.entry_price, self.stop_loss, self.take_profit)):
            msg = "Intencja zamknięcia nie ma ceny wejścia, stop-lossa ani take-profitu"
            raise ValueError(msg)
        return self

    def _check_levels(self, entry: Decimal) -> None:
        long = self.direction is Direction.LONG
        stop = self.stop_loss
        if stop is not None and ((long and stop >= entry) or (not long and stop <= entry)):
            msg = "Stop-loss po złej stronie ceny wejścia"
            raise ValueError(msg)
        tp = self.take_profit
        if tp is not None and ((long and tp <= entry) or (not long and tp >= entry)):
            msg = "Take-profit po złej stronie ceny wejścia"
            raise ValueError(msg)

    @property
    def order_side(self) -> OrderSide:
        opening_long = (self.action is IntentAction.OPEN) == (self.direction is Direction.LONG)
        return OrderSide.BUY if opening_long else OrderSide.SELL


class RiskCheck(DomainModel):
    name: str
    passed: bool
    detail: str = ""


class KillSwitchTrigger(DomainModel):
    """Żądanie podniesienia poziomu kill switcha zgłoszone przez silnik ryzyka."""

    level: KillSwitchLevel
    scope: Literal["bot", "account"]
    reason: str
    #: Pauza czasowa (np. do północy UTC po dziennej stracie); ``None`` = do ręcznego zdjęcia.
    expires_at: UtcDatetime | None = None


class RiskDecision(DomainModel):
    decision_id: Identifier
    intent_id: Identifier
    bot_id: Identifier
    instrument_id: InstrumentId
    outcome: RiskOutcome
    side: OrderSide | None = None
    quantity: NonNegativeAmount = ZERO
    limit_price: PositiveAmount | None = None
    stop_loss: PositiveAmount | None = None
    reduce_only: bool = False
    checks: tuple[RiskCheck, ...] = ()
    reasons: tuple[str, ...] = ()
    kill_switch_triggers: tuple[KillSwitchTrigger, ...] = ()
    policy_version: str
    decided_at: UtcDatetime

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.outcome is RiskOutcome.REJECTED:
            if self.quantity != ZERO:
                msg = "Odrzucona decyzja nie może mieć ilości"
                raise ValueError(msg)
            if not self.reasons:
                msg = "Odrzucenie wymaga podania powodu"
                raise ValueError(msg)
        elif self.quantity <= ZERO or self.limit_price is None or self.side is None:
            msg = "Zaakceptowana decyzja wymaga strony, ilości i ceny granicznej"
            raise ValueError(msg)
        return self

    @property
    def approved(self) -> bool:
        return self.outcome is not RiskOutcome.REJECTED


# --- Zlecenia, transakcje, pozycje -----------------------------------------


#: Po tym przedrostku bot poznaje zlecenia złożone przez ``watchdog``.
_EMERGENCY_PREFIX = "wd"


class Order(DomainModel):
    client_order_id: str = Field(min_length=1, max_length=64)
    bot_id: Identifier
    decision_id: Identifier
    instrument_id: InstrumentId
    side: OrderSide
    type: OrderType
    quantity: PositiveAmount
    price: PositiveAmount | None = None
    stop_price: PositiveAmount | None = None
    #: Stop-loss zatwierdzony przez risk, który execution stawia po stronie giełdy
    #: zaraz po wejściu. To nie jest cena aktywacji samego zlecenia (``stop_price``).
    protective_stop: PositiveAmount | None = None
    time_in_force: TimeInForce = TimeInForce.GTC
    reduce_only: bool = False
    status: OrderStatus
    created_at: UtcDatetime
    venue_order_id: str | None = None

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.type is OrderType.LIMIT and self.price is None:
            msg = "Zlecenie z limitem wymaga ceny"
            raise ValueError(msg)
        if self.type is OrderType.STOP_MARKET and self.stop_price is None:
            msg = "Zlecenie stop wymaga ceny aktywacji"
            raise ValueError(msg)
        if not self.reduce_only and self.type is OrderType.LIMIT and self.protective_stop is None:
            msg = "Zlecenie otwierające pozycję wymaga stop-lossa ochronnego"
            raise ValueError(msg)
        return self

    @staticmethod
    def client_id_for(decision_id: str) -> str:
        """Deterministyczny identyfikator klienta: ta sama decyzja = to samo zlecenie.

        Ponowne wysłanie po błędzie sieci nie złoży więc drugiego zlecenia (idempotencja).
        """
        return "ax" + hashlib.sha256(decision_id.encode()).hexdigest()[:30]

    @staticmethod
    def emergency_id_for(key: str) -> str:
        """Identyfikator zamknięcia, które ``watchdog`` składa z pominięciem bota."""
        return _EMERGENCY_PREFIX + hashlib.sha256(key.encode()).hexdigest()[:30]

    @staticmethod
    def is_emergency_id(client_order_id: str) -> bool:
        return client_order_id.startswith(_EMERGENCY_PREFIX)

    @classmethod
    def from_decision(
        cls, decision: RiskDecision, *, created_at: UtcDatetime, requires_approval: bool
    ) -> Order:
        if not decision.approved or decision.side is None or decision.limit_price is None:
            msg = "Zlecenie powstaje tylko z decyzji zaakceptowanej przez risk"
            raise ValueError(msg)
        return cls(
            client_order_id=cls.client_id_for(decision.decision_id),
            bot_id=decision.bot_id,
            decision_id=decision.decision_id,
            instrument_id=decision.instrument_id,
            side=decision.side,
            type=OrderType.LIMIT,
            quantity=decision.quantity,
            price=decision.limit_price,
            protective_stop=decision.stop_loss,
            reduce_only=decision.reduce_only,
            status=OrderStatus.PENDING_APPROVAL if requires_approval else OrderStatus.SUBMITTED,
            created_at=created_at,
        )


class Fill(DomainModel):
    """Transakcja (wykonanie zlecenia)."""

    fill_id: str = Field(min_length=1, max_length=64)
    client_order_id: str = Field(min_length=1, max_length=64)
    instrument_id: InstrumentId
    side: OrderSide
    price: PositiveAmount
    quantity: PositiveAmount
    fee: NonNegativeAmount
    fee_currency: str = Field(min_length=1, max_length=16)
    exchange_ts: UtcDatetime
    received_ts: UtcDatetime


class Position(DomainModel):
    """Pozycja netto. ``quantity`` > 0 to pozycja długa, < 0 krótka."""

    account_id: Identifier
    instrument_id: InstrumentId
    quantity: Amount
    avg_price: NonNegativeAmount
    mark_price: PositiveAmount | None = None

    @property
    def direction(self) -> Direction | None:
        if self.quantity > ZERO:
            return Direction.LONG
        if self.quantity < ZERO:
            return Direction.SHORT
        return None

    def unrealized_pnl(self, multiplier: Decimal = Decimal(1)) -> Decimal:
        if self.mark_price is None or self.quantity == ZERO:
            return ZERO
        return (self.mark_price - self.avg_price) * self.quantity * multiplier


class PnLSnapshot(DomainModel):
    account_id: Identifier
    bot_id: Identifier | None = None
    ts: UtcDatetime
    equity: Amount
    realized_pnl: Amount
    unrealized_pnl: Amount


# --- Kill switch i audyt -----------------------------------------------------


class KillSwitchEvent(DomainModel):
    event_id: Identifier
    scope: Literal["bot", "account"]
    bot_id: Identifier | None = None
    previous_level: KillSwitchLevel
    level: KillSwitchLevel
    trigger: str = Field(min_length=1)
    initiator: Initiator
    reauthenticated: bool = False
    expires_at: UtcDatetime | None = None
    #: Przy zdjęciu blokady: kiedy właściciel się na nie zdecydował. Późniejsza pauza jest ważna,
    #: nawet jeśli przyszła, zanim program skończył zdejmować blokadę.
    decided_at: UtcDatetime | None = None
    occurred_at: UtcDatetime

    @model_validator(mode="after")
    def _check(self) -> Self:
        if (self.scope == "bot") != (self.bot_id is not None):
            msg = "bot_id jest wymagane wyłącznie dla zdarzeń o zakresie bota"
            raise ValueError(msg)
        return self


class AuditEvent(DomainModel):
    event_id: Identifier
    actor: str = Field(min_length=1)
    action: str = Field(min_length=1)
    object: str = Field(min_length=1)
    result: Literal["success", "denied", "error"]
    occurred_at: UtcDatetime
