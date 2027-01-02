"""Raport z etapu 1 badania branż: kryteria, porównanie z rynkiem i wszystkie warianty."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from aurex_bots.quant_lab import report_parts as parts
from aurex_bots.quant_lab.etf_study import Comparison, LongStudy
from aurex_bots.quant_lab.markdown import number, percent, table
from aurex_bots.quant_lab.metrics import SESSIONS_PER_YEAR
from aurex_bots.risk import RiskPolicy


def _verdict(study: LongStudy) -> str:
    if study.study.passed:
        return (
            "**Etap 1 spełnia wszystkie kryteria.** Można liczyć etap 2, na prawdziwych "
            "funduszach. Do bramki B2 brakuje jeszcze jego i okresu zamrożonego."
        )
    failed = [c.name for c in study.study.checks if not c.passed]
    return (
        f"**Etap 1 nie spełnia kryteriów ({'; '.join(failed)}), więc badanie się kończy.** Etapu 2 "
        "nie liczymy, a okres zamrożony zostaje nieotwarty."
    )


def _yearly(final: float, start: Decimal, sessions: int) -> str:
    return percent((final / float(start)) ** (SESSIONS_PER_YEAR / sessions) - 1)


def _summary(study: LongStudy) -> list[str]:
    base, market, sessions = study.study.base, study.benchmark, len(study.days) - 1
    capital = study.config.capital
    usual, most = base.exposure_share
    rows = [
        [
            name,
            _yearly(p.final_equity, capital, sessions),
            number(p.sharpe),
            percent(p.max_drawdown),
        ]
        for name, p in (
            (f"`{study.study.plan.name}`", base.performance),
            ("Cały rynek, bez kosztów", market.performance),
        )
    ]
    return [
        *table(["Ponad stopę wolną od ryzyka", "Średnio rocznie", "Sharpe", "Obsunięcie"], rows),
        "",
        f"W pozycjach było średnio {percent(usual, 0)} kapitału, najwięcej {percent(most, 0)}.",
    ]


def _comparisons(study: LongStudy) -> list[str]:
    rows: list[Comparison] = [*study.halves, *study.decades, study.monthly]
    if study.background is not None:
        rows.append(study.background._replace(label=f"{study.background.label} (informacyjnie)"))
    return table(
        ["Sharpe roczny", f"`{study.study.plan.name}`", "Rynek"],
        [[c.label, number(c.ours), number(c.market)] for c in rows],
    )


def _anatomy(study: LongStudy) -> list[str]:
    item, result = study.study, study.study.base.result
    trades = parts.trades_of(item)
    costs = result.costs
    lines = [
        ("Zamknięte transakcje", str(len(trades))),
        ("Zyskowne", parts.share(item, lambda t: t.net_pnl > 0)),
        ("Średni wynik (R)", parts.mean(item.base.r_values)),
        ("Średni wynik ponad bony (R)", parts.mean(study.r_values)),
        ("95% przedział ufności wyniku ponad bony", parts.interval(item)),
        (f"{parts.TOP} najlepszych transakcji w sumie wyniku", parts.top_share(item)),
        ("Zamknięte przez stop-loss", parts.share(item, lambda t: t.exit_kind == "stop")),
        ("Średni czas trzymania (dni)", parts.holding(trades)),
        ("Koszty", f"{number(sum((c.total for c in costs), start=Decimal(0)), 0)} USD"),
        ("Pozycje otwarte na końcu", parts.still_open(item, study.config.capital)),
    ]
    return table(["", f"`{item.plan.name}`"], lines)


def _variants(study: LongStudy) -> list[str]:
    sessions, capital = len(study.days) - 1, study.config.capital
    return table(
        ["Wariant", "Transakcje", "Sharpe", "Średnio rocznie ponad bony", "Obsunięcie"],
        [
            [
                f"**{v.label} (bazowy)**" if v is study.study.base else v.label,
                str(len(v.result.trades)),
                number(v.performance.sharpe),
                _yearly(v.performance.final_equity, capital, sessions),
                percent(v.performance.max_drawdown),
            ]
            for v in study.study.variants
        ],
    )


def _breaches(study: LongStudy, limit: Decimal) -> list[str]:
    if not study.breaches:
        return [f"Konto ani razu nie spadło o {number(limit, 0)}% od szczytu."]
    return [
        f"Tyle razy konto spadło od szczytu o co najmniej {number(limit, 0)}%. Na koncie każde z "
        "nich zatrzymałoby bota na stałe.",
        "",
        *table(
            ["Przekroczenie", "Najgłębiej", "Powrót na szczyt"],
            [
                [
                    f"{b.started:%d.%m.%Y}",
                    percent(b.deepest),
                    "nie wrócił" if b.recovered is None else f"{b.recovered:%d.%m.%Y}",
                ]
                for b in study.breaches
            ],
        ),
    ]


def render_long_report(
    study: LongStudy, policy: RiskPolicy, *, gaps: int, generated_at: datetime
) -> str:
    """Raport w Markdown. Te same dane i konfiguracja dają ten sam tekst poza datą."""
    stage = study.config
    return "\n".join(
        [
            "# Trend na branżach USA, etap 1: długa historia",
            "",
            f"Wygenerowano {generated_at:%d.%m.%Y %H:%M} UTC. Sesje od {study.days[1]:%d.%m.%Y} do "
            f"{study.days[-1]:%d.%m.%Y}. Karta badania: `{stage.card}`.",
            "",
            _verdict(study),
            "",
            "Wynik z przeszłości nie gwarantuje zysku. To symulacja, żadne zlecenie nie trafiło "
            "na giełdę.",
            "",
            "## Kryteria",
            "",
            *parts.criteria([study.study]),
            "",
            f"Deflated Sharpe Ratio liczy {stage.trials} prób, z rozrzutem nie mniejszym niż z "
            "samego przypadku. Przedział ufności losuje całe miesiące.",
            "",
            "## Wynik wariantu bazowego",
            "",
            *_summary(study),
            "",
            "## Okresy",
            "",
            *_comparisons(study),
            "",
            "Dekady, zwroty miesięczne i lata sprzed okresu oceny nie są kryterium.",
            "",
            "## Skąd wziął się wynik",
            "",
            *_anatomy(study),
            "",
            "1 R to kwota ryzykowana w transakcji (strata przy stop-lossie razem z opłatami).",
            "",
            "## Obsunięcia ponad limit",
            "",
            *_breaches(study, policy.limits.bot_max_drawdown_pct),
            "",
            "## Wszystkie warianty",
            "",
            *_variants(study),
            "",
            "## Dane",
            "",
            f"Źródło: {stage.source}. Sesji bez danych branży w okresie oceny: {gaps}. "
            f"Skrót danych `{study.data_fingerprint}`, polityka ryzyka {policy.version}.",
            "",
            *parts.events(study.study),
            "",
        ]
    )


__all__ = ["render_long_report"]
