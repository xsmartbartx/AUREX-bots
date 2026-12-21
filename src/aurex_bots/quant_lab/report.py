"""Raport z badania strategii: werdykt, kryteria, źródła wyniku, warianty i transakcje."""

from __future__ import annotations

import importlib.metadata
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from datetime import datetime
from decimal import Decimal

from aurex_bots.core import Liquidity
from aurex_bots.quant_lab.study import InstrumentStudy, StudyConfig, Variant
from aurex_bots.quant_lab.trades import Trade
from aurex_bots.risk import EXPIRY_REASON, RiskPolicy


def _number(value: float | Decimal, digits: int = 2) -> str:
    text = f"{value:,.{digits}f}".replace(",", " ").replace(".", ",")
    # „-0,00” i „-0” to zero, a nie strata.
    return text.removeprefix("-") if not text.strip("-0, ") else text


def _percent(value: float | Decimal, digits: int = 1) -> str:
    return f"{_number(value * 100, digits)}%"


def _table(header: Sequence[str], rows: Iterable[Sequence[str]]) -> list[str]:
    align = ["---", *["---:"] * (len(header) - 1)]
    lines = [header, align, *rows]
    return [f"| {' | '.join(cells)} |" for cells in lines]


def _symbol(study: InstrumentStudy) -> str:
    return study.source.instrument.symbol


def _by_instrument(
    studies: Sequence[InstrumentStudy], rows: Sequence[tuple[str, Callable[[InstrumentStudy], str]]]
) -> list[str]:
    return _table(
        ["", *(_symbol(s) for s in studies)],
        [[label, *(value(s) for s in studies)] for label, value in rows],
    )


def _verdict(studies: Sequence[InstrumentStudy], *, diagnostic: bool) -> str:
    if diagnostic:
        return (
            "**To diagnostyka, a nie ocena strategii.** Ryzyko na transakcję zmniejszono tak, "
            "żeby limit obsunięcia nie zatrzymał bota w połowie okresu. Widać wtedy wszystkie "
            "sygnały, ale o bramce B2 decyduje wyłącznie badanie z właściwym ryzykiem."
        )
    passed = [_symbol(s) for s in studies if s.passed]
    failed = [_symbol(s) for s in studies if not s.passed]
    if not failed:
        return (
            "**Strategia przechodzi kryteria na okresie badawczym.** Do bramki B2 brakuje "
            "jeszcze dodatniego wyniku na okresie zamrożonym."
        )
    if not passed:
        return (
            "**Strategia nie przechodzi bramki B2 na żadnym instrumencie, więc nie idzie do "
            "paper tradingu, a okres zamrożony zostaje nieotwarty.**"
        )
    return (
        f"**Kryteria spełnia tylko {', '.join(passed)}; {', '.join(failed)} ich nie spełnia.** "
        "Do bramki B2 brakuje jeszcze dodatniego wyniku na okresie zamrożonym."
    )


def _halted(variant: Variant) -> str:
    return f"{variant.halted_at:%d.%m.%Y}" if variant.halted_at else "nie"


def _summary(studies: Sequence[InstrumentStudy], capital: Decimal) -> list[str]:
    def pair(pick: Callable[[InstrumentStudy], tuple[str, str]]) -> list[str]:
        return [cell for s in studies for cell in pick(s)]

    header = ["", *(name for s in studies for name in (_symbol(s), f"trzymanie {_symbol(s)}"))]
    rows = [
        [
            f"Kapitał na końcu (start {_number(capital, 0)} USD)",
            *pair(
                lambda s: (
                    f"{_number(s.base.performance.final_equity, 0)} USD",
                    f"{_number(s.benchmark.final_equity, 0)} USD",
                )
            ),
        ],
        [
            "Zysk za cały okres",
            *pair(
                lambda s: (
                    _percent(s.base.performance.total_return),
                    _percent(s.benchmark.total_return),
                )
            ),
        ],
        [
            "Największe obsunięcie",
            *pair(
                lambda s: (
                    _percent(s.base.performance.max_drawdown),
                    _percent(s.benchmark.max_drawdown),
                )
            ),
        ],
        [
            "Sharpe roczny",
            *pair(lambda s: (_number(s.base.performance.sharpe), _number(s.benchmark.sharpe))),
        ],
        ["Bot zatrzymany na stałe przez `risk`", *pair(lambda s: (_halted(s.base), "nie dotyczy"))],
        ["Dni z pozycją", *pair(lambda s: (_percent(s.base.exposed_days, 0), "100%"))],
        [
            "Orientacyjnie: cały kapitał w każdej transakcji",
            *pair(lambda s: (_percent(s.base.compounded_return(), 0), "jak wyżej")),
        ],
    ]
    return _table(header, rows)


def _criteria(studies: Sequence[InstrumentStudy]) -> list[str]:
    rows = []
    for index, check in enumerate(studies[0].checks):
        cells = [check.name, check.threshold.replace(".", ",")]
        for study in studies:
            item = study.checks[index]
            digits = 0 if float(item.value or 0).is_integer() and "Liczba" in item.name else 2
            shown = "brak" if item.value is None else _number(item.value, digits)
            cells.append(f"{shown} {'✓' if item.passed else '✗'}")
        rows.append(cells)
    return _table(["Kryterium", "Próg", *(_symbol(s) for s in studies)], rows)


def _mean(values: Sequence[float]) -> str:
    return _number(sum(values) / len(values)) if values else "brak"


def _r(trades: Iterable[Trade]) -> list[float]:
    return [float(t.r_multiple) for t in trades]


def _anatomy(studies: Sequence[InstrumentStudy]) -> list[str]:
    def trades(s: InstrumentStudy) -> tuple[Trade, ...]:
        return s.base.result.trades

    def interval(s: InstrumentStudy) -> str:
        if s.r_interval is None:
            return "brak"
        return f"od {_number(s.r_interval[0])} do {_number(s.r_interval[1])}"

    def top(s: InstrumentStudy) -> str:
        ordered = sorted(_r(trades(s)), reverse=True)
        return f"{_number(sum(ordered[:3]), 1)} R z {_number(sum(ordered), 1)} R"

    def holding(s: InstrumentStudy) -> str:
        days = [(t.closed_at - t.opened_at).days for t in trades(s) if t.closed_at]
        return _number(sum(days) / len(days), 0) if days else "brak"

    def costs(s: InstrumentStudy) -> str:
        parts = s.base.result.costs
        fee = sum(c.fee for c in parts)
        rest = sum(c.spread + c.slippage for c in parts)
        return f"{_number(fee, 0)} + {_number(rest, 0)} USD"

    return _by_instrument(
        studies,
        [
            ("Zamknięte transakcje", lambda s: str(len(trades(s)))),
            (
                "Zyskowne",
                lambda s: (
                    _percent(sum(t.net_pnl > 0 for t in trades(s)) / len(trades(s)), 0)
                    if trades(s)
                    else "brak"
                ),
            ),
            ("Średni zysk zyskownej (R)", lambda s: _mean([r for r in _r(trades(s)) if r > 0])),
            ("Średnia strata stratnej (R)", lambda s: _mean([r for r in _r(trades(s)) if r <= 0])),
            ("Średni wynik transakcji (R)", lambda s: _mean(_r(trades(s)))),
            ("95% przedział ufności tej średniej", interval),
            ("Trzy najlepsze transakcje w sumie wyniku", top),
            (
                "Zamknięte przez stop-loss",
                lambda s: str(sum(t.exit_kind == "stop" for t in trades(s))),
            ),
            ("Średni czas trzymania (dni)", holding),
            (
                "Wynik zamkniętych przed kosztami",
                lambda s: f"{_number(sum(t.net_pnl + t.costs for t in trades(s)), 0)} USD",
            ),
            (
                "Wynik zamkniętych po kosztach",
                lambda s: f"{_number(sum(t.net_pnl for t in trades(s)), 0)} USD",
            ),
            ("Koszty: opłaty + spread i poślizg", costs),
        ],
    )


def _years(study: InstrumentStudy) -> list[str]:
    by_year: defaultdict[int, list[Trade]] = defaultdict(list)
    for trade in study.base.result.trades:
        if trade.closed_at is not None:
            by_year[trade.closed_at.year].append(trade)
    held: dict[int, tuple[float, float]] = {}
    previous: tuple[datetime, float] | None = None
    for ts, value in study.benchmark_equity:
        if previous is not None:
            # Wartość z północy należy do dnia, który się właśnie skończył.
            year = previous[0].year
            first = held[year][0] if year in held else previous[1]
            held[year] = (first, value)
        previous = (ts, value)
    rows = []
    for year, (first, last) in held.items():
        trades = by_year[year]
        rows.append(
            [
                str(year),
                str(len(trades)),
                _number(sum(_r(trades)), 1),
                f"{_number(sum(t.net_pnl for t in trades), 0)} USD",
                _percent(last / first - 1, 0),
            ]
        )
    return _table(
        ["Rok zamknięcia", "Transakcje", "Suma R", "Wynik netto", f"Trzymanie {_symbol(study)}"],
        rows,
    )


def _variant_row(variant: Variant, *, is_base: bool) -> list[str]:
    params = variant.params
    name = f"{'/'.join(map(str, params.horizons_days))} dni, {params.stop_atr} ATR"
    return [
        f"**{name} (bazowy)**" if is_base else name,
        str(len(variant.result.trades)),
        _number(variant.performance.sharpe),
        "brak" if variant.mean_r is None else _number(variant.mean_r),
        _percent(variant.performance.total_return),
        _percent(variant.performance.max_drawdown),
        _percent(variant.compounded_return(), 0),
        _halted(variant),
    ]


def _variants(study: InstrumentStudy) -> list[str]:
    return _table(
        [
            "Wariant",
            "Transakcje",
            "Sharpe",
            "Średnie R",
            "Zysk",
            "Obsunięcie",
            "Cały kapitał",
            "Zatrzymany",
        ],
        [_variant_row(v, is_base=v is study.base) for v in study.variants],
    )


def _trade_rows(study: InstrumentStudy) -> list[str]:
    reasons = {
        "stop": "stop-loss",
        "signal": "sygnał",
        "kill_switch": "kill switch",
        None: "otwarta na końcu okresu",
    }
    rows = []
    trades = list(study.base.result.trades)
    if study.base.result.open_trade is not None:
        trades.append(study.base.result.open_trade)
    for t in trades:
        closed = t.exit_price is not None
        rows.append(
            [
                f"{t.opened_at:%Y-%m-%d}",
                f"{t.closed_at:%Y-%m-%d}" if t.closed_at else "",
                _number(t.entry_price),
                _number(t.exit_price) if t.exit_price is not None else "",
                reasons[t.exit_kind],
                _number(t.costs),
                _number(t.net_pnl) if closed else "",
                _number(t.r_multiple) if closed else "",
            ]
        )
    return _table(
        ["Otwarcie", "Zamknięcie", "Wejście", "Wyjście", "Powód", "Koszty", "Netto (USD)", "R"],
        rows,
    )


def _events(studies: Sequence[InstrumentStudy]) -> list[str]:
    lines = []
    for study in studies:
        result = study.base.result
        rejected = [d for d in result.decisions if not d.approved]
        events = [e for e in result.kill_switch_events if e.trigger != EXPIRY_REASON]
        lines.append(
            f"- {_symbol(study)}: decyzji `risk` {len(result.decisions)}, w tym odrzuconych "
            f"{len(rejected)}; zdarzeń kill switch {len(events)}; "
            f"zleceń niewykonanych lub odrzuconych {len(result.problems)}."
        )
        lines += [
            f"  - {event.occurred_at:%Y-%m-%d %H:%M}: {event.level.name}, {event.trigger}"
            for event in events
        ]
        lines += [f"  - {problem}" for problem in result.problems]
    return lines


def render_report(
    config: StudyConfig,
    policy: RiskPolicy,
    studies: Sequence[InstrumentStudy],
    *,
    generated_at: datetime,
    diagnostic: bool = False,
) -> str:
    """Raport w Markdown. Te same dane i konfiguracja dają ten sam tekst poza datą."""
    if not studies:
        msg = "Raport wymaga co najmniej jednego instrumentu"
        raise ValueError(msg)
    trials = len(config.variants())
    last_day = max(p.ts for p in studies[0].base.result.equity)
    risk_pct = studies[0].source.bot.risk.risk_per_trade_pct
    costs = studies[0].source.costs
    fee = _percent(costs.fee_rate(Liquidity.TAKER), 2)
    lines = [
        f"# {'Diagnostyka' if diagnostic else 'Backtest'}: `{config.strategy}` "
        f"{config.strategy_version}",
        "",
        f"Wygenerowano {generated_at:%d.%m.%Y %H:%M} UTC. Okres badawczy: "
        f"{config.research.start:%d.%m.%Y} do północy {last_day:%d.%m.%Y} UTC. "
        f"Karta strategii: `{config.card}`.",
        "",
        _verdict(studies, diagnostic=diagnostic),
        "",
        "Wynik z przeszłości nie gwarantuje zysku. To symulacja, żadne zlecenie nie trafiło "
        "na giełdę.",
        "",
        "## Wynik wariantu bazowego",
        "",
        *_summary(studies, config.capital),
        "",
        f"Bot ryzykuje {_number(risk_pct, 2)}% kapitału na transakcję, więc angażuje tylko małą "
        "część pieniędzy, a reszta leży w gotówce. Dlatego kwoty zysku nie da się wprost "
        "porównać z trzymaniem za cały kapitał; do porównania służą Sharpe i ostatni wiersz. "
        "Ostatni wiersz to rachunek poza limitami `risk`, nie zalecenie.",
        "",
        "## Kryteria",
        "",
        *_criteria(studies),
        "",
        f"Przetestowane warianty: {trials} na instrument. Deflated Sharpe Ratio to "
        "prawdopodobieństwo, że strategia ma prawdziwą przewagę, po odjęciu szczęścia z tylu "
        "prób. PBO to szansa, że wariant najlepszy na jednej połowie danych wypada poniżej "
        "przeciętnej na drugiej. Przy kilku lub kilkunastu transakcjach obie miary mówią "
        "niewiele i mogą wypaść dobrze przypadkiem; dlatego jest osobny próg liczby transakcji.",
        "",
        "## Skąd wziął się wynik",
        "",
        *_anatomy(studies),
        "",
        "1 R to kwota ryzykowana w transakcji (strata przy stop-lossie razem z opłatami).",
        "",
    ]
    for study in studies:
        lines += [f"## {_symbol(study)} rok po roku", "", *_years(study), ""]
    for study in studies:
        lines += [f"## {_symbol(study)}: wszystkie warianty", "", *_variants(study), ""]
    lines += [
        "## Przebieg symulacji",
        "",
        *_events(studies),
        "",
        "## Założenia i ograniczenia",
        "",
        f"- Każde wykonanie jako taker, opłata {fee} z cennika "
        f"sprawdzonego {costs.fees.checked_on:%d.%m.%Y}, także dla lat, gdy opłaty były niższe.",
        f"- Zlecenie z północy wykonuje się po {costs.latency_ms} ms po cenie otwarcia doby. "
        "Stop-loss wykonuje się po cenie aktywacji, a przy luce po cenie otwarcia.",
        "- Limity strat i obsunięcia są sprawdzane co godzinę. Po trwałej pauzie lub kill "
        "switchu poziomu 3 bot nie handluje do końca okresu, bo w symulacji nikt go nie wznawia.",
        "- Spread zmierzono raz, w spokojnym rynku; poślizg to założenie. Oba trzeba "
        "skalibrować w paper tradingu.",
        "- Wewnątrz godziny nie wiadomo, czy najpierw był dołek, czy szczyt; silnik zgaduje "
        "kolejność z kształtu świecy.",
        "- Zasady handlu (krok ceny, minimum zlecenia) są dzisiejsze, a nie historyczne.",
        "- Gotówka nie zarabia odsetek. Podatków nie uwzględniono.",
        "- Wybór BTC i ETH to wiedza po fakcie: to monety, które przetrwały i urosły.",
        "",
        "## Odtworzenie",
        "",
        f"- NautilusTrader {importlib.metadata.version('nautilus-trader')}, "
        f"polityka ryzyka {policy.version}, ziarno losowania {config.bootstrap_seed}.",
        *(
            f"- Dane {_symbol(s)}: {len(s.source.daily)} świec dziennych i "
            f"{len(s.source.hourly)} godzinowych, odcisk `{s.data_fingerprint}`."
            for s in studies
        ),
        "",
    ]
    for study in studies:
        lines += [f"## {_symbol(study)}: transakcje", "", *_trade_rows(study), ""]
    return "\n".join(lines)


__all__ = ["render_report"]
