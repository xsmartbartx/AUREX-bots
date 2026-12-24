"""Raport dzienny bota z samego dziennika: kapitał, wynik, zlecenia, odmowy i blokady."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal

from aurex_bots.core import KillSwitchEvent, KillSwitchLevel
from aurex_bots.core.money import ZERO, pct_change
from aurex_bots.ledger.bot import LedgerFill, load_fills
from aurex_bots.ledger.store import EventKind, Ledger
from aurex_bots.processing.pnl import PnlSummary, summarize_pnl

_CENT = Decimal("0.01")
_PURPOSE = {"entry": "wejście", "exit": "wyjście", "stop": "stop-loss", "emergency": "strażnik"}
_SIDE = {"buy": "kupno", "sell": "sprzedaż"}
_LEVEL = {
    KillSwitchLevel.NONE: "zdjęta",
    KillSwitchLevel.PAUSE_BOT: "bot wstrzymany",
    KillSwitchLevel.PAUSE_ACCOUNT: "konto wstrzymane",
    KillSwitchLevel.FLATTEN: "zamknięcie pozycji",
}


@dataclass(frozen=True, slots=True)
class DailyReport:
    bot_id: str
    day: date
    currency: str
    #: Kapitał na początku dnia; ``None``, gdy bot tego dnia nie działał.
    opening: Decimal | None
    #: Pierwszy pomiar kapitału następnego dnia; ``None``, gdy dzień trwa albo bot stał.
    closing: Decimal | None
    fills: tuple[LedgerFill, ...]
    #: Zysk ze sprzedanych tego dnia monet, przed opłatami.
    realized: Decimal
    fees: Decimal
    #: Pozycja i wynik od początku działania bota, na koniec dnia.
    total: PnlSummary
    accepted: int
    #: Kontrola ryzyka → ile razy odmówiła; jedna odmowa może mieć kilka powodów.
    rejections: tuple[tuple[str, int], ...]
    rejected: int
    #: Zlecenia odrzucone przez giełdę albo niewysłane: rodzaj i powód.
    failed_orders: tuple[tuple[str, str], ...]
    kill_switch: tuple[KillSwitchEvent, ...]
    mismatches: tuple[tuple[datetime, tuple[str, ...]], ...]
    starts: int

    @property
    def change(self) -> Decimal | None:
        if self.opening is None or self.closing is None:
            return None
        return self.closing - self.opening

    @property
    def revaluation(self) -> Decimal | None:
        """Część zmiany kapitału, która wynika tylko z wyceny otwartej pozycji."""
        return None if self.change is None else self.change - self.realized + self.fees

    def to_markdown(self) -> str:
        money = self._money
        lines = [
            f"# Raport dzienny: {self.bot_id}, {self.day.isoformat()}",
            "",
            f"**{self._headline()}**",
            "",
            "| Miara | Wartość |",
            "|---|---|",
            f"| Kapitał na początku dnia | {money(self.opening)} |",
            f"| Kapitał na koniec dnia | {money(self.closing)} |",
            f"| Zysk ze sprzedaży przed opłatami | {money(self.realized, sign=True)} |",
            f"| Opłaty | {money(-self.fees, sign=True)} |",
            f"| Zmiana wyceny otwartej pozycji | {money(self.revaluation, sign=True)} |",
            f"| Pozycja na koniec dnia | {self._position()} |",
            f"| Decyzje `risk` | zgody: {self.accepted}, odmowy: {self.rejected} |",
            f"| Zysk ze sprzedaży od startu, po opłatach | "
            f"{money(self.total.realized - self.total.fees, sign=True)} |",
        ]
        lines += self._fills_section()
        if self.rejections:
            lines += ["", "## Powody odmów", ""]
            lines += [f"- `{name}`: {count}" for name, count in self.rejections]
        if self.failed_orders:
            lines += ["", "## Zlecenia bez skutku", ""]
            lines += [f"- {_PURPOSE.get(k, k)}: {reason}" for k, reason in self.failed_orders]
        if self.kill_switch:
            lines += ["", "## Kill switch", ""]
            lines += [f"- {_describe(event)}" for event in self.kill_switch]
        if self.mismatches:
            lines += ["", "## Zgodność z giełdą", ""]
            lines += [
                f"- {at:%H:%M:%S} {'; '.join(problems) or 'znów zgodna'}"
                for at, problems in self.mismatches
            ]
        if self.starts > 1:
            lines += ["", f"Bot był uruchamiany {self.starts} razy."]
        return "\n".join(lines) + "\n"

    def _money(self, value: Decimal | None, *, sign: bool = False) -> str:
        if value is None:
            return "brak danych"
        rounded = value.quantize(_CENT) + ZERO  # + 0 usuwa minus sprzed zera
        return f"{rounded:{'+' if sign else ''},.2f} {self.currency}".replace(",", " ")

    def _headline(self) -> str:
        if self.opening is None:
            return "Bot tego dnia nie działał."
        if self.change is None or self.closing is None:
            return "Dzień jeszcze trwa albo bot stanął przed jego końcem."
        pct = pct_change(self.closing, self.opening) if self.opening > 0 else ZERO
        return f"Wynik dnia: {self._money(self.change, sign=True)} ({pct:+.2f}%)"

    def _position(self) -> str:
        price = self.total.average_price
        if price is None:
            return "brak"
        return f"{self.total.quantity.normalize():f} po średnio {self._money(price)}"

    def _fills_section(self) -> list[str]:
        if not self.fills:
            return ["", "Tego dnia nie było transakcji."]
        lines = [
            "",
            "## Transakcje",
            "",
            "| Czas (UTC) | Co | Ilość | Cena | Opłata |",
            "|---|---|---|---|---|",
        ]
        for item in self.fills:
            f = item.fill
            what = f"{_SIDE[f.side.value]}, {_PURPOSE.get(item.purpose, item.purpose)}"
            quantity = f"{f.quantity.normalize():f}"
            lines.append(
                f"| {f.exchange_ts:%H:%M:%S} | {what} | {quantity} | {self._money(f.price)} "
                f"| {self._money(f.fee)} |"
            )
        return lines


def _describe(event: KillSwitchEvent) -> str:
    text = f"{event.occurred_at:%H:%M:%S} blokada: {_LEVEL[event.level]} ({event.trigger})"
    if event.expires_at is not None:
        text += f", do {event.expires_at:%Y-%m-%d %H:%M}"
    return text


def build_daily_report(
    ledger: Ledger, bot_id: str, day: date, *, quote_currency: str
) -> DailyReport:
    """Dzień liczy się od północy do północy UTC."""
    start = datetime.combine(day, time(), tzinfo=UTC)
    end = start + timedelta(days=1)

    def body(kind: EventKind) -> list[tuple[datetime, dict[str, object]]]:
        events = ledger.events(kind, bot_id=bot_id, since=start, until=end)
        return [(e.occurred_at, e.body) for e in events]

    def capital_at(moment: datetime) -> Decimal | None:
        events = ledger.events(
            EventKind.DAY_STARTED, bot_id=bot_id, since=moment, until=moment + timedelta(days=1)
        )
        return next((Decimal(e.body["equity"]) for e in events), None)

    before = load_fills(ledger, bot_id, until=start)
    today = load_fills(ledger, bot_id, since=start, until=end)
    opening_pnl = summarize_pnl((f.fill for f in before), quote_currency=quote_currency)
    total = summarize_pnl((f.fill for f in (*before, *today)), quote_currency=quote_currency)

    decisions = [
        e.body["decision"]
        for e in ledger.events(EventKind.DECISION, bot_id=bot_id, since=start, until=end)
    ]
    rejected = [d for d in decisions if d["outcome"] == "rejected"]
    reasons = Counter(c["name"] for d in rejected for c in d["checks"] if not c["passed"])
    return DailyReport(
        bot_id=bot_id,
        day=day,
        currency=quote_currency,
        opening=capital_at(start),
        closing=capital_at(end),
        fills=today,
        realized=total.realized - opening_pnl.realized,
        fees=total.fees - opening_pnl.fees,
        total=total,
        accepted=len(decisions) - len(rejected),
        rejections=tuple(reasons.most_common()),
        rejected=len(rejected),
        failed_orders=tuple(
            (str(b["purpose"]), str(b["reason"]) or str(b["status"]))
            for _, b in body(EventKind.ORDER)
            if b["status"] in {"rejected", "expired"}
        ),
        kill_switch=tuple(
            KillSwitchEvent.model_validate(b) for _, b in body(EventKind.KILL_SWITCH)
        ),
        mismatches=tuple(
            (at, tuple(b["problems"]))  # type: ignore[arg-type]
            for at, b in body(EventKind.MISMATCH)
        ),
        starts=len(body(EventKind.BOT_STARTED)),
    )


__all__ = ["DailyReport", "build_daily_report"]
