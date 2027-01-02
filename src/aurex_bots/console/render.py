"""Zapis liczb i dat po polsku, wykres kapitału i raporty z Markdown jako bezpieczny HTML."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from jinja2 import Environment, FileSystemLoader, StrictUndefined
from markupsafe import Markup, escape

from aurex_bots.console.reading import EquityPoint
from aurex_bots.ledger import EntryReport

WARSAW = ZoneInfo("Europe/Warsaw")
NEW_YORK = ZoneInfo("America/New_York")
_HERE = Path(__file__).parent
#: Twarda spacja: liczba nie łamie się w połowie.
_GAP = "\u00a0"
_MINUS = "\u2212"


def number(value: Decimal | float, places: int = 2) -> str:
    """``1234.5`` → ``1 234,50``, a minus jest typograficzny."""
    text = f"{abs(value):,.{places}f}".replace(",", _GAP).replace(".", ",")
    negative = value < 0 and any(c in "123456789" for c in text)
    return f"{_MINUS}{text}" if negative else text


def signed(value: Decimal, places: int = 2) -> str:
    text = number(value, places)
    return text if value <= 0 or text.strip("0,") == "" else f"+{text}"


def quantity(value: Decimal) -> str:
    """Bez zer na końcu: ``45`` zamiast ``45,000``."""
    return number(value, max(0, -int(value.normalize().as_tuple().exponent)))


def local(at: datetime) -> str:
    return f"{at.astimezone(WARSAW):%d.%m.%Y %H:%M:%S}"


def day(at: datetime) -> str:
    return f"{at.astimezone(WARSAW):%d.%m.%Y}"


def minute(at: datetime) -> str:
    return f"{at.astimezone(WARSAW):%d.%m %H:%M}"


#: Dziennik trzyma krótki powód z liczbą, np. ``wybicie 0.1559``. Panel mówi, co ona znaczy.
_SCORED = {
    "wybicie": "wybicie na nowy szczyt o {} zwykłego dziennego ruchu",
    "spadek": "cofnięcie w trendzie o {} zwykłego dziennego ruchu",
    "momentum": "ranking wzrostu, wynik {}",
}


def reason(rationale: str) -> str:
    name, _, score = rationale.partition(" ")
    try:
        return _SCORED[name].format(number(float(score)))
    except (KeyError, ValueError):
        return rationale


#: Czego zabrakło, gdy żadna spółka z koszyka nie dała sygnału.
_NO_SIGNAL = {
    "stock_breakout": "żadna spółka z koszyka nie wybiła się na nowy szczyt",
    "stock_pullback": "żadna spółka z koszyka nie cofnęła się w trendzie wzrostowym",
}


def session_result(report: EntryReport, strategy: str) -> str:
    """Jedno zdanie: czy bot coś kupił, a jeśli nie, to dlaczego."""
    if report.bought:
        return f"Bot kupił akcje. Spółek: {report.bought}."
    if not report.rising_market:
        return (
            "Bot nic nie kupił, bo filtr rynku jest zamknięty: szeroki rynek jest poniżej swojej "
            "długiej średniej, a wtedy strategia nie kupuje niczego."
        )
    if not report.signals:
        reason = _NO_SIGNAL.get(strategy, "żadna spółka z koszyka nie dała sygnału")
        return f"Bot nic nie kupił, bo {reason}."
    if report.blocked:
        return "Bot nic nie kupił, bo trzymała go blokada."
    return "Bot nic nie kupił, choć były sygnały. Poniżej widać, co się z nimi stało."


def session_counts(report: EntryReport) -> list[tuple[str, int]]:
    """Koszyk i sygnały zawsze, a reszta tylko wtedy, gdy kogoś dotyczy."""
    rows = [
        ("Kupione", report.bought),
        ("Brak miejsca w portfelu", report.no_room),
        ("Odrzucone przez kontrolę ryzyka", report.over_limits),
        ("Odrzucone przez Alpakę", report.refused),
        ("Zlecenie bez wykonania", report.unfilled),
        ("Bez zlecenia: blokada, szeroki spread albo za późno", report.not_tried),
    ]
    return [
        ("Spółki w koszyku", report.basket),
        ("Spółki z sygnałem", report.signals),
        *((name, count) for name, count in rows if count),
    ]


def ago(delta: timedelta) -> str:
    seconds = max(0, int(delta.total_seconds()))
    if seconds < 120:
        return f"{seconds} s"
    if seconds < 2 * 3600:
        return f"{seconds // 60} min"
    if seconds < 48 * 3600:
        return f"{seconds // 3600} godz."
    return f"{seconds // 86400} dni"


# --- wykres kapitału ----------------------------------------------------------------------------

_WIDTH, _HEIGHT = 720, 220
_RIGHT, _TOP, _BOTTOM = 12, 14, 26
#: Na telefonie podpisy mają 20 px, a cyfra jest szeroka na nieco ponad pół wysokości.
_DIGIT, _GAP_LEFT = 11.5, 12
_TICKS = 4


@dataclass(frozen=True, slots=True)
class Chart:
    line: str
    area: str
    #: Podziałka: wysokość i podpis.
    ticks: tuple[tuple[float, str], ...]
    first: str
    last: str
    end: tuple[float, float]
    #: Punkty dla podpowiedzi pod kursorem.
    points: str
    left: int
    width: int = _WIDTH
    height: int = _HEIGHT
    right: int = _WIDTH - _RIGHT
    bottom: int = _HEIGHT - _BOTTOM
    top: int = _TOP


def equity_chart(points: Sequence[EquityPoint]) -> Chart | None:
    """``None``, gdy punktów jest za mało na linię."""
    if len(points) < 2 or points[0].at == points[-1].at:
        return None
    values = [float(p.equity) for p in points]
    ticks = _nice_ticks(min(values), max(values))
    low, high = min(ticks[0], *values), max(ticks[-1], *values)
    start, span = points[0].at, (points[-1].at - points[0].at).total_seconds()
    floor = _HEIGHT - _BOTTOM
    labels = [number(t, 0) for t in ticks]
    left = int(max(map(len, labels)) * _DIGIT) + _GAP_LEFT

    def x(at: datetime) -> float:
        share = (at - start).total_seconds() / span
        return round(left + share * (_WIDTH - left - _RIGHT), 1)

    def y(value: float) -> float:
        return round(floor - (value - low) / (high - low) * (floor - _TOP), 1)

    spots = [(x(p.at), y(v)) for p, v in zip(points, values, strict=True)]
    line = "M" + " L".join(f"{a} {b}" for a, b in spots)
    rows = [
        [a, b, minute(p.at), f"{number(p.equity)} USD"]
        for (a, b), p in zip(spots, points, strict=True)
    ]
    return Chart(
        line=line,
        area=f"{line} L{spots[-1][0]} {floor} L{spots[0][0]} {floor} Z",
        ticks=tuple((y(t), text) for t, text in zip(ticks, labels, strict=True)),
        first=minute(points[0].at),
        last=minute(points[-1].at),
        end=spots[-1],
        points=json.dumps(rows, ensure_ascii=False, separators=(",", ":")),
        left=left,
    )


def _nice_ticks(low: float, high: float) -> list[float]:
    """Okrągłe kwoty obejmujące cały zakres."""
    spread = max(high - low, abs(high) * 0.002, 1.0)
    step = 10.0 ** len(str(int(spread)))
    for candidate in (step / 50, step / 20, step / 10, step / 5, step / 2, step):
        if spread / candidate <= _TICKS:
            step = candidate
            break
    step = max(1.0, step)
    first = int(low // step)
    ticks = [first * step]
    while ticks[-1] < high:
        ticks.append(ticks[-1] + step)
    return ticks if len(ticks) > 1 else [ticks[0], ticks[0] + step]


# --- raporty ------------------------------------------------------------------------------------

_INLINE = re.compile(r"\*\*(?P<bold>.+?)\*\*|`(?P<code>[^`]+)`|\[(?P<link>[^\]]+)\]\([^)]*\)")
_RULE = re.compile(r"\|[\s:|-]+\|")


def markdown(text: str) -> Markup:
    """Podzbiór Markdown z naszych raportów; tekst jest zabezpieczony, a linki tracą adres."""
    return Markup("\n").join(_blocks(text.splitlines()))


def _blocks(lines: list[str]) -> Iterator[Markup]:
    i = 0
    while i < len(lines):
        line = lines[i].rstrip()
        if not line:
            i += 1
        elif heading := re.match(r"(#{1,4}) (.+)", line):
            level = min(len(heading[1]) + 1, 4)
            yield Markup("<h{0}>{1}</h{0}>").format(level, _inline(heading[2]))
            i += 1
        elif line.startswith("|"):
            end = _until(lines, i, lambda s: s.startswith("|"))
            yield _table(lines[i:end])
            i = end
        elif re.match(r"(-|\d+\.) ", line):
            end = _until(lines, i, lambda s: bool(re.match(r"(-|\d+\.) |\s+\S", s)))
            items: list[str] = []
            for row in lines[i:end]:
                if match := re.match(r"(?:-|\d+\.) (.*)", row):
                    items.append(match[1])
                else:
                    items[-1] += f" {row.strip()}"
            rows = Markup("").join(Markup("<li>{}</li>").format(_inline(t)) for t in items)
            yield Markup("<ul>{}</ul>").format(rows)
            i = end
        else:
            end = _until(lines, i, lambda s: bool(s.strip()) and not re.match(r"[#|]|- ", s))
            yield Markup("<p>{}</p>").format(_inline(" ".join(lines[i:end])))
            i = end


def _until(lines: list[str], start: int, belongs: Callable[[str], bool]) -> int:
    end = start + 1
    while end < len(lines) and belongs(lines[end]):
        end += 1
    return end


def _table(lines: list[str]) -> Markup:
    rows = [[c.strip() for c in s.strip().strip("|").split("|")] for s in lines]
    ruled = len(lines) > 1 and _RULE.fullmatch(lines[1].strip()) is not None
    head, body = (rows[0], rows[2:]) if ruled else ([], rows)

    def cells(row: list[str], tag: str) -> Markup:
        return Markup("").join(Markup("<{0}>{1}</{0}>").format(tag, _inline(c)) for c in row)

    top = Markup("<thead><tr>{}</tr></thead>").format(cells(head, "th")) if head else Markup("")
    rest = Markup("").join(Markup("<tr>{}</tr>").format(cells(r, "td")) for r in body)
    return Markup('<div class="scroll"><table>{}<tbody>{}</tbody></table></div>').format(top, rest)


def _inline(text: str) -> Markup:
    parts, at = [], 0
    for match in _INLINE.finditer(text):
        parts.append(escape(text[at : match.start()]))
        if match["bold"] is not None:
            parts.append(Markup("<strong>{}</strong>").format(_inline(match["bold"])))
        elif match["code"] is not None:
            parts.append(Markup("<code>{}</code>").format(match["code"]))
        else:
            parts.append(escape(match["link"]))
        at = match.end()
    return Markup("").join([*parts, escape(text[at:])])


# --- szablony -----------------------------------------------------------------------------------


def templates() -> Environment:
    env = Environment(
        loader=FileSystemLoader(_HERE / "templates"),
        autoescape=True,
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    env.filters.update(
        number=number,
        signed=signed,
        quantity=quantity,
        local=local,
        day=day,
        minute=minute,
        ago=ago,
        reason=reason,
        session_result=session_result,
        session_counts=session_counts,
    )
    return env


STATIC = _HERE / "static"

__all__ = [
    "NEW_YORK",
    "STATIC",
    "Chart",
    "ago",
    "equity_chart",
    "local",
    "markdown",
    "minute",
    "number",
    "quantity",
    "session_counts",
    "session_result",
    "signed",
    "templates",
]
