"""Raport z badania na akcjach: werdykt, kryteria, źródła wyniku i wszystkie warianty."""

from __future__ import annotations

import csv
from collections import defaultdict
from collections.abc import Callable, Collection
from datetime import datetime
from decimal import Decimal
from typing import TextIO

from aurex_bots.core import Liquidity
from aurex_bots.processing.stock_history import HistoryNotes
from aurex_bots.quant_lab import report_parts as parts
from aurex_bots.quant_lab.markdown import number, percent, table
from aurex_bots.quant_lab.metrics import SESSIONS_PER_YEAR
from aurex_bots.quant_lab.stock_study import StockStrategyStudy, StockStudy, StockStudyConfig
from aurex_bots.quant_lab.stocks import StockMarket
from aurex_bots.risk import RiskPolicy

_KINDS = {
    "stop": "stop-loss",
    "signal": "sygnał",
    "kill_switch": "kill switch",
    "delisted": "spółka wycofana",
}


def _verdict(study: StockStudy, *, diagnostic: bool) -> str:
    if diagnostic:
        return (
            "**To diagnostyka, a nie ocena strategii.** Ryzyko na transakcję jest inne niż w "
            "karcie. O przejściu bramki decyduje raport z badania, a wnioski stąd to kolejne "
            "próby, które trzeba doliczyć do Deflated Sharpe Ratio następnej wersji."
        )
    passed = [f"`{s.plan.name}`" for s in study.strategies if s.passed]
    if not passed:
        return (
            "**Żadna strategia nie spełnia wszystkich kryteriów, więc żadna nie idzie na konto "
            "paper jako sprawdzona, a okres zamrożony zostaje nieotwarty.**"
        )
    return (
        f"**Kryteria na okresie badawczym spełnia: {', '.join(passed)}.** Do bramki B2 brakuje "
        "jeszcze dodatniego wyniku na okresie zamrożonym."
    )


def _title(name: str) -> str:
    """Wielka litera na początku, a reszta bez zmian, bo w nazwie jest symbol."""
    return name[:1].upper() + name[1:]


def _yearly(total_return: float, sessions: int) -> float:
    return float((1 + total_return) ** (SESSIONS_PER_YEAR / sessions) - 1)


def _summary(study: StockStudy) -> list[str]:
    sessions, benchmark = len(study.days) - 1, study.benchmark
    rows = []
    for name, performance, variant in [
        *((f"`{s.plan.name}`", s.base.performance, s.base) for s in study.strategies),
        (_title(benchmark.name), benchmark.performance, None),
    ]:
        shares = "100%"
        if variant is not None:
            shares = " / ".join(percent(v, 0) for v in variant.exposure_share)
        rows.append(
            [
                name,
                f"{number(performance.final_equity, 0)} USD",
                percent(_yearly(performance.total_return, sessions)),
                percent(performance.max_drawdown),
                number(performance.sharpe),
                shares,
                parts.halted(variant) if variant else "nie dotyczy",
            ]
        )
    return table(
        [
            "",
            f"Kapitał na końcu (start {number(study.config.capital, 0)})",
            "Średnio rocznie",
            "Największe obsunięcie",
            "Sharpe roczny",
            "W akcjach średnio / najwięcej",
            "Zatrzymany przez `risk`",
        ],
        rows,
    )


def _costs(study: StockStrategyStudy) -> str:
    paid = study.base.result.costs
    fee = sum((c.fee for c in paid), start=Decimal(0))
    rest = sum((c.spread + c.slippage for c in paid), start=Decimal(0))
    return f"{number(fee, 0)} + {number(rest, 0)} USD"


def _anatomy(study: StockStudy) -> list[str]:
    lines: list[tuple[str, Callable[[StockStrategyStudy], str]]] = [
        ("Zamknięte transakcje", lambda s: str(len(s.base.result.trades))),
        ("Zyskowne", lambda s: parts.share(s, lambda t: t.net_pnl > 0)),
        ("Średni zysk zyskownej (R)", lambda s: parts.mean([r for r in s.base.r_values if r > 0])),
        (
            "Średnia strata stratnej (R)",
            lambda s: parts.mean([r for r in s.base.r_values if r <= 0]),
        ),
        ("Średni wynik transakcji (R)", lambda s: parts.mean(s.base.r_values)),
        ("95% przedział ufności tej średniej", parts.interval),
        (f"{parts.TOP} najlepszych transakcji w sumie wyniku", parts.top_share),
        ("Zamknięte przez stop-loss", lambda s: parts.share(s, lambda t: t.exit_kind == "stop")),
        (
            "Zamknięte, bo spółka zniknęła z giełdy",
            lambda s: str(sum(t.exit_kind == "delisted" for t in parts.trades_of(s))),
        ),
        ("Średni czas trzymania (dni)", lambda s: parts.holding(parts.trades_of(s))),
        (
            "Wynik zamkniętych: sama zmiana ceny",
            lambda s: f"{number(sum(map(parts.gross, parts.trades_of(s))), 0)} USD",
        ),
        (
            "Wynik zamkniętych: po kosztach i z dywidendami",
            lambda s: f"{number(sum(t.net_pnl for t in parts.trades_of(s)), 0)} USD",
        ),
        (
            "Pozycje wciąż otwarte na końcu (wynik na papierze)",
            lambda s: parts.still_open(s, study.config.capital),
        ),
        ("Koszty: opłaty + spread i poślizg", _costs),
        ("Dywidendy po podatku", lambda s: f"{number(s.base.result.dividends, 0)} USD"),
    ]
    return table(
        ["", *(f"`{s.plan.name}`" for s in study.strategies)],
        [[label, *(value(s) for s in study.strategies)] for label, value in lines],
    )


def _years(study: StockStudy) -> list[str]:
    columns = [
        *(
            (f"`{s.plan.name}`", [float(p.equity) for p in s.base.result.equity])
            for s in study.strategies
        ),
        (_title(study.benchmark.name), list(study.benchmark.equity)),
    ]
    returns = [parts.by_year(study.days, equity) for _, equity in columns]
    return table(
        ["Rok", *(name for name, _ in columns)],
        [[str(year), *(percent(r[year]) for r in returns)] for year in returns[0]],
    )


def _companies(study: StockStrategyStudy) -> str:
    totals: defaultdict[str, float] = defaultdict(float)
    for item in study.base.result.trades:
        totals[item.symbol] += float(item.trade.r_multiple)
    if not totals:
        return f"- `{study.plan.name}`: brak zamkniętych transakcji."
    ranked = sorted(totals.items(), key=lambda pair: (-pair[1], pair[0]))
    best = ", ".join(f"{name} {number(value, 1)}" for name, value in ranked[: parts.TOP])
    worst = ", ".join(f"{name} {number(value, 1)}" for name, value in ranked[-parts.TOP :])
    positive = sum(value > 0 for value in totals.values())
    return (
        f"- `{study.plan.name}`: zysk na {positive} z {len(totals)} spółek. Najwięcej R: {best}. "
        f"Najmniej: {worst}."
    )


def _data(
    config: StockStudyConfig, market: StockMarket, notes: HistoryNotes, unlisted: Collection[str]
) -> list[str]:
    ever = market.eligible.any(axis=0)
    members = [s for s, was in zip(market.panel.symbols, ever, strict=True) if was]
    gone = sum(s in unlisted for s in members)
    return [
        f"- Spółek, które choć raz były w koszyku: {len(members)}, "
        f"w tym dziś nienotowanych: {gone}.",
        f"- Splitów: {notes.splits}, dywidend i wydzieleń: {notes.dividends}.",
        f"- Świec poprawionych: {notes.repaired}, pominiętych jako błędne: {notes.dropped}.",
        *(f"- {line}" for line in config.describe_gaps(notes.gaps)),
    ]


def render_stock_report(
    study: StockStudy,
    market: StockMarket,
    policy: RiskPolicy,
    notes: HistoryNotes,
    *,
    unlisted: Collection[str],
    generated_at: datetime,
    diagnostic: bool = False,
) -> str:
    """Raport w Markdown. Te same dane i konfiguracja dają ten sam tekst poza datą."""
    config = study.config
    fee = market.costs.fee_rate(Liquidity.TAKER)
    variants = sum(len(s.variants) for s in study.strategies)
    lines = [
        f"# {'Diagnostyka' if diagnostic else 'Badanie'} strategii na akcjach z USA",
        "",
        f"Wygenerowano {generated_at:%d.%m.%Y %H:%M} UTC. Sesje od {study.days[1]:%d.%m.%Y} do "
        f"{study.days[-1]:%d.%m.%Y}. Karta badania: `{config.card}`.",
        "",
        _verdict(study, diagnostic=diagnostic),
        "",
        *parts.halts(study.strategies, study.days),
        "Wynik z przeszłości nie gwarantuje zysku. To symulacja, żadne zlecenie nie trafiło "
        "na giełdę.",
        "",
        "## Kryteria",
        "",
        *parts.criteria(study.strategies),
        "",
        f"Deflated Sharpe Ratio liczy {config.trials} prób: {variants} z tego badania i "
        f"{config.earlier_trials} z wcześniejszych. Przedział ufności losuje całe miesiące, bo "
        "akcje rosną i spadają razem. PBO przy wyborze najlepszego wariantu spośród wszystkich "
        f"strategii naraz: {number(study.overall_pbo)}.",
        "",
        "## Wynik wariantów bazowych",
        "",
        *_summary(study),
        "",
        f"Bot ryzykuje {number(config.risk_per_trade_pct, 2)}% kapitału na transakcję, na jedną "
        f"spółkę najwyżej {number(policy.limits.max_instrument_exposure_pct, 0)}% i bez dźwigni. "
        "Gotówka nie zarabia odsetek, a indeks jest liczony z całymi dywidendami i bez kosztów.",
        "",
        "## Skąd wziął się wynik",
        "",
        *_anatomy(study),
        "",
        "1 R to kwota ryzykowana w transakcji (strata przy stop-lossie razem z opłatami).",
        "",
        *(_companies(s) for s in study.strategies),
        "",
        "## Rok po roku",
        "",
        *_years(study),
        "",
        "## Wszystkie warianty",
    ]
    for item in study.strategies:
        lines += ["", f"### `{item.plan.name}` {item.plan.version}", "", *parts.variants(item)]
    lines += [
        "",
        "## Dane",
        "",
        *_data(config, market, notes, unlisted),
        "",
        "## Zdarzenia",
        "",
        *(line for s in study.strategies for line in parts.events(s)),
        "",
        "## Jak to odtworzyć",
        "",
        f"Opłata {percent(fee, 3)}, polityka ryzyka {policy.version}, skrót danych "
        f"`{study.data_fingerprint}`. Założenia wykonania i kosztów opisuje karta badania.",
        "",
    ]
    return "\n".join(lines)


def write_stock_trades(study: StockStudy, out: TextIO) -> int:
    """Wszystkie zamknięte transakcje wariantów bazowych jako CSV; zwraca ich liczbę."""
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(
        ["strategia", "spolka", "otwarcie", "zamkniecie", "wejscie", "wyjscie", "ilosc",
         "powod", "koszty_usd", "dywidendy_usd", "netto_usd", "r"]
    )  # fmt: skip
    count = 0
    for item in study.strategies:
        for row in item.base.result.trades:
            t = row.trade
            if t.closed_at is None or t.exit_price is None or t.exit_kind is None:
                continue
            writer.writerow(
                [
                    item.plan.name,
                    row.symbol,
                    f"{t.opened_at:%Y-%m-%d}",
                    f"{t.closed_at:%Y-%m-%d}",
                    f"{t.entry_price:.8g}",
                    f"{t.exit_price:.8g}",
                    f"{t.quantity.normalize():f}",
                    _KINDS[t.exit_kind],
                    f"{t.costs:.2f}",
                    f"{-t.funding:.2f}",
                    f"{t.net_pnl:.2f}",
                    f"{t.r_multiple:.2f}",
                ]
            )
            count += 1
    return count


__all__ = ["render_stock_report", "write_stock_trades"]
