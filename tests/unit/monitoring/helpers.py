"""Kanał, który zapamiętuje wysyłki i psuje się na życzenie."""

from __future__ import annotations

from aurex_bots.monitoring import DeliveryError, Urgency


class FakeChannel:
    def __init__(
        self, name: str = "test", *, minimum: Urgency = Urgency.QUIET, max_length: int = 4096
    ) -> None:
        self.name = name
        self.minimum = minimum
        self.max_length = max_length
        self.error: Exception | None = None
        self.sent: list[tuple[str, Urgency]] = []
        self.attempts = 0

    def send(self, text: str, urgency: Urgency) -> None:
        self.attempts += 1
        if self.error is not None:
            raise self.error
        self.sent.append((text, urgency))

    @property
    def text(self) -> str:
        return "\n".join(text for text, _ in self.sent)


OFFLINE = DeliveryError("brak odpowiedzi (ConnectError)")
