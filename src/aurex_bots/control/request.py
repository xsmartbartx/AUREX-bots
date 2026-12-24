"""Prośba z konsoli i jej podpis.

Prośba zwiększająca ryzyko jest ważna tylko z podpisem Ed25519. Klucz prywatny powstaje z hasła
właściciela w chwili jego podania i nigdzie nie leży, a bot i strażnik znają tylko klucz publiczny.
Zapis do skrzynki próśb nie wystarcza więc, żeby uruchomić bota albo zdjąć blokadę.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from enum import StrEnum
from typing import Self

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from pydantic import Field, model_validator

from aurex_bots.core.models import DomainModel
from aurex_bots.core.types import Identifier, NonNegativeAmount, UtcDatetime

_CLOCK_SKEW = timedelta(seconds=30)


class ControlAction(StrEnum):
    PAUSE = "pause"
    KILL = "kill"
    STOP = "stop"
    START = "start"
    RELEASE = "release"
    BACKTEST = "backtest"


#: Akcje zwiększające ryzyko: wymagają hasła (zasada asymetrii z docs/risk-policy.md).
SIGNED_ACTIONS = frozenset({ControlAction.START, ControlAction.RELEASE})
#: Akcje zmniejszające ryzyko. Czekają na program, który chwilowo nie czyta skrzynki.
SAFE_ACTIONS = frozenset({ControlAction.PAUSE, ControlAction.KILL, ControlAction.STOP})


def valid_for(action: ControlAction) -> timedelta:
    """Spóźniona pauza jest lepsza niż żadna, a spóźniony start byłby zaskoczeniem."""
    return timedelta(hours=24) if action in SAFE_ACTIONS else timedelta(minutes=2)


class ControlRequest(DomainModel):
    request_id: Identifier
    #: Bot, a przy badaniu nazwa programu badań.
    target: Identifier
    action: ControlAction
    actor: str = Field(min_length=1, max_length=64)
    issued_at: UtcDatetime
    expires_at: UtcDatetime
    #: Zgoda na spadek od szczytu, w procentach z jednym miejscem po przecinku.
    drawdown_consent: NonNegativeAmount | None = None
    study: Identifier | None = None
    signature: str = Field(default="", max_length=128, pattern=r"^[0-9a-f]*$")

    @model_validator(mode="after")
    def _check(self) -> Self:
        longest = valid_for(self.action)
        if not timedelta(0) < self.expires_at - self.issued_at <= longest:
            msg = f"Prośba {self.action.value} może być ważna najwyżej {longest}"
            raise ValueError(msg)
        if (self.study is not None) != (self.action is ControlAction.BACKTEST):
            msg = "Nazwę badania podaje się tylko przy uruchomieniu badania"
            raise ValueError(msg)
        if self.drawdown_consent is not None and self.action is not ControlAction.RELEASE:
            msg = "Zgoda na spadek dotyczy tylko zdjęcia blokady"
            raise ValueError(msg)
        return self

    def expired(self, now: datetime) -> bool:
        return now >= self.expires_at

    def is_early(self, now: datetime) -> bool:
        """Prośba z przyszłości byłaby ważna dłużej, niż wygląda."""
        return now < self.issued_at - _CLOCK_SKEW

    def signed_text(self) -> bytes:
        """Wszystko poza podpisem: działanie, bot, identyfikator, czas, zgoda i autor."""
        return self.model_copy(update={"signature": ""}).model_dump_json().encode()


def sign(request: ControlRequest, key: Ed25519PrivateKey) -> ControlRequest:
    return request.model_copy(update={"signature": key.sign(request.signed_text()).hex()})


def is_signed_by(request: ControlRequest, key: Ed25519PublicKey) -> bool:
    try:
        key.verify(bytes.fromhex(request.signature), request.signed_text())
    except (InvalidSignature, ValueError):
        return False
    return True


__all__ = [
    "SAFE_ACTIONS",
    "SIGNED_ACTIONS",
    "ControlAction",
    "ControlRequest",
    "is_signed_by",
    "sign",
    "valid_for",
]
