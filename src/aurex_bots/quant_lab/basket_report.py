"""Raport z badania na koszyku: werdykt, kryteria, źródła wyniku i wszystkie warianty."""

from __future__ import annotations

import csv
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from datetime import datetime
from decimal import Decimal
from typing import TextIO

from aurex_bots.core import Direction, InstrumentType, Liquidity
from aurex_bots.quant_lab.basket import BasketMarket, BasketTrade
from aurex_bots.quant_lab.basket_study import BasketStudy, BasketVariant, StrategyStudy
from aurex_bots.quant_lab.markdown import number, percent, table
from aurex_bots.quant_lab.metrics import DAYS_PER_YEAR
from aurex_bots.risk import EXPIRY_REASON, RiskPolicy

_TOP = 5
_KINDS = {
    "stop": "stop-loss",
    "signal": "sygnał",
    "kill_switch": "kill switch",
    "delisted": "para wycofana",
}


def _verdict(study: BasketStudy, *, diagnostic: bool) -> str:
    if diagnostic:
        return (
            "**To diagnostyka, a nie ocena strategii.** Ryzyko na transakcję zmniejszono tak, "
            "żeby limity strat nie zatrzymały bota i było widać sam sygnał na całym okresie. "
            "O przejściu bramki decyduje raport z badania, a wnioski stąd to kolejne próby, które "
            "trzeba doliczyć do Deflated Sharpe Ratio następnej wersji."
        )
    passed = [f"`{s.plan.name}`" for s in study.strategies if s.passed]
    if not passed:
        return (
            "**Żadna strategia nie spełnia wszystkich kryteriów, więc żadna nie idzie do paper "
            "tradingu, a okres zamrożony zostaje nieotwarty.**"
        )
    return (
        f"**Kryteria na okresie badawczym spełnia: {', '.join(passed)}.** Do bramki B2 brakuje "
        "jeszcze dodatniego wyniku na okresie zamrożonym."
    )


def _halts(study: BasketStudy) -> list[str]:
    """Kiedy zatrzymany bot przestał handlować, bo bez tego łatwo źle odczytać tabele."""
    lines = []
    for item in study.strategies:
        halt = item.base.halt
        if halt is not None:
            idle = (study.days[-1] - halt.occurred_at) / (study.days[-1] - study.days[0])
            lines.append(
                f"- `{item.plan.name}`: limit „{halt.trigger}” zatrzymał bota "
                f"{halt.occurred_at:%d.%m.%Y}, więc przez {percent(idle, 0)} okresu nie otwierał "
                "już pozycji."
            )
    return [*lines, ""] if lines else []


def _yearly(total_return: float, days: int) -> float:
    return float((1 + total_return) ** (DAYS_PER_YEAR / days) - 1)


def _halted(variant: BasketVariant) -> str:
    return f"{variant.halt.occurred_at:%d.%m.%Y}" if variant.halt else "nie"


def _summary(study: BasketStudy) -> list[str]:
    days = len(study.days) - 1
    rows = []
    for name, performance, variant in [
        *((f"`{s.plan.name}`", s.base.performance, s.base) for s in study.strategies),
        *((b.name, b.performance, None) for b in study.benchmarks),
    ]:
        average, highest = variant.exposure_share if variant else (1.0, 1.0)
        rows.append(
            [
                name,
                f"{number(performance.final_equity, 0)} USD",
                percent(_yearly(performance.total_return, days)),
                percent(performance.max_drawdown),
                number(performance.sharpe),
                f"{percent(average, 0)} / {percent(highest, 0)}" if variant else "ok. 100%",
                _halted(variant) if variant else "nie dotyczy",
            ]
        )
    return table(
        [
            "",
            f"Kapitał na końcu (start {number(study.config.capital, 0)})",
            "Średnio rocznie",
            "Największe obsunięcie",
            "Sharpe roczny",
            "W monetach średnio / najwięcej",
            "Zatrzymany przez `risk`",
        ],
        rows,
    )


def _criteria(study: BasketStudy) -> list[str]:
    rows = []
    for index, check in enumerate(study.strategies[0].checks):
        cells = [check.name, check.threshold.replace(".", ",")]
        for item in study.strategies:
            result = item.checks[index]
            whole = "Liczba" in result.name or "USD" in result.name
            shown = "brak" if result.value is None else number(result.value, 0 if whole else 2)
            cells.append(f"{shown} {'✓' if result.passed else '✗'}")
        rows.append(cells)
    return table(["Kryterium", "Próg", *(f"`{s.plan.name}`" for s in study.strategies)], rows)


def _mean(values: Sequence[float]) -> str:
    return number(sum(values) / len(values)) if values else "brak"


def _costs(study: StrategyStudy) -> str:
    parts = study.base.result.costs
    fee = sum((c.fee for c in parts), start=Decimal(0))
    rest = sum((c.spread + c.slippage for c in parts), start=Decimal(0))
    return f"{number(fee, 0)} + {number(rest, 0)} USD"


def _holding(trades: Iterable[BasketTrade]) -> str:
    days = [(t.trade.closed_at - t.trade.opened_at).days for t in trades if t.trade.closed_at]
    return _mean(days) if days else "brak"


def _top_share(study: StrategyStudy) -> str:
    ordered = sorted(study.base.r_values, reverse=True)
    return f"{number(sum(ordered[:_TOP]), 1)} R z {number(sum(ordered), 1)} R"


def _interval(study: StrategyStudy) -> str:
    if study.r_interval is None:
        return "brak"
    return f"od {number(study.r_interval[0])} do {number(study.r_interval[1])}"


def _share(study: StrategyStudy, wanted: Callable[[BasketTrade], bool]) -> str:
    trades = study.base.result.trades
    return percent(sum(map(wanted, trades)) / len(trades), 0) if trades else "brak"


def _still_open(study: StrategyStudy, capital: Decimal) -> str:
    """Tych pozycji nie ma w statystykach transakcji, a są w kapitale na końcu."""
    result = study.base.result
    if not result.open_trades:
        return "0"
    closed = sum((t.trade.net_pnl for t in result.trades), start=capital)
    return f"{len(result.open_trades)} ({number(result.equity[-1].equity - closed, 0)} USD)"


def _anatomy(study: BasketStudy) -> list[str]:
    lines: list[tuple[str, Callable[[StrategyStudy], str]]] = [
        ("Zamknięte transakcje", lambda s: str(len(s.base.result.trades))),
        ("Zyskowne", lambda s: _share(s, lambda t: t.trade.net_pnl > 0)),
        ("Średni zysk zyskownej (R)", lambda s: _mean([r for r in s.base.r_values if r > 0])),
        ("Średnia strata stratnej (R)", lambda s: _mean([r for r in s.base.r_values if r <= 0])),
        ("Średni wynik transakcji (R)", lambda s: _mean(s.base.r_values)),
        ("95% przedział ufności tej średniej", _interval),
        (f"{_TOP} najlepszych transakcji w sumie wyniku", _top_share),
        ("Zamknięte przez stop-loss", lambda s: _share(s, lambda t: t.trade.exit_kind == "stop")),
        ("Średni czas trzymania (dni)", lambda s: _holding(s.base.result.trades)),
        (
            "Wynik zamkniętych przed kosztami",
            lambda s: f"{number(sum(_gross(t) for t in s.base.result.trades), 0)} USD",
        ),
        (
            "Wynik zamkniętych po kosztach",
            lambda s: f"{number(sum(t.trade.net_pnl for t in s.base.result.trades), 0)} USD",
        ),
        (
            "Pozycje wciąż otwarte na końcu (wynik na papierze)",
            lambda s: _still_open(s, study.config.capital),
        ),
        ("Koszty: opłaty + spread i poślizg", _costs),
        *(
            [("Zapłacone finansowanie", lambda s: f"{number(s.base.result.funding, 0)} USD")]
            if study.config.market is InstrumentType.PERPETUAL
            else []
        ),
        ("Przycięcia pozycji", lambda s: str(s.base.result.trims)),
        ("Wejścia niewykonane, bo cena uciekła", lambda s: str(s.base.result.missed_entries)),
    ]
    return table(
        ["", *(f"`{s.plan.name}`" for s in study.strategies)],
        [[label, *(value(s) for s in study.strategies)] for label, value in lines],
    )


def _gross(item: BasketTrade) -> Decimal:
    """Wynik samej zmiany ceny, przed kosztami i finansowaniem."""
    return item.trade.net_pnl + item.trade.costs + item.trade.funding


def _directions(study: BasketStudy) -> list[str]:
    """Pozycje długie i krótkie osobno; na spocie krótkich nie ma, więc i tabeli."""
    if study.config.market is not InstrumentType.PERPETUAL:
        return []
    rows = []
    for item in study.strategies:
        for direction, name in ((Direction.LONG, "długie"), (Direction.SHORT, "krótkie")):
            trades = [t for t in item.base.result.trades if t.trade.direction is direction]
            sums = (
                sum((_gross(t) for t in trades), start=Decimal(0)),
                sum((t.trade.costs for t in trades), start=Decimal(0)),
                sum((t.trade.funding for t in trades), start=Decimal(0)),
                sum((t.trade.net_pnl for t in trades), start=Decimal(0)),
            )
            rows.append(
                [
                    f"`{item.plan.name}`, {name}",
                    str(len(trades)),
                    percent(sum(t.trade.net_pnl > 0 for t in trades) / len(trades), 0)
                    if trades
                    else "brak",
                    _mean([float(t.trade.r_multiple) for t in trades]),
                    *(number(value, 0) for value in sums),
                ]
            )
    gaps = max(s.base.result.funding_gaps for s in study.strategies)
    header = ["Pozycje", "Transakcje", "Zyskowne", "Średnie R", "Przed kosztami (USD)"]
    header += ["Koszty", "Finansowanie", "Po kosztach"]
    return [
        "",
        "## Pozycje długie i krótkie",
        "",
        *table(header, rows),
        "",
        "Finansowanie: liczba dodatnia to zapłacone, ujemna to otrzymane. Godzin z otwartą pozycją "
        f"i bez stawki w archiwum było najwyżej {gaps} na strategię; liczą się jako zero.",
    ]


def _by_year(days: Sequence[datetime], equity: Sequence[float]) -> dict[int, float]:
    """Zwrot w każdym roku; wartość z północy należy do dnia, który się właśnie skończył."""
    edges: dict[int, tuple[float, float]] = {}
    for (previous, before), (_, after) in zip(
        zip(days, equity, strict=True), list(zip(days, equity, strict=True))[1:], strict=False
    ):
        first = edges[previous.year][0] if previous.year in edges else before
        edges[previous.year] = (first, after)
    return {year: last / first - 1 for year, (first, last) in edges.items()}


def _years(study: BasketStudy) -> list[str]:
    columns = [
        *(
            (f"`{s.plan.name}`", [float(p.equity) for p in s.base.result.equity])
            for s in study.strategies
        ),
        *((b.name, list(b.equity)) for b in study.benchmarks),
    ]
    returns = [_by_year(study.days, equity) for _, equity in columns]
    return table(
        ["Rok", *(name for name, _ in columns)],
        [[str(year), *(percent(r[year]) for r in returns)] for year in returns[0]],
    )


def _coins(study: StrategyStudy) -> str:
    totals: defaultdict[str, float] = defaultdict(float)
    for item in study.base.result.trades:
        totals[item.instrument_id.partition("/")[0]] += float(item.trade.r_multiple)
    ranked = sorted(totals.items(), key=lambda pair: -pair[1])

    def show(pairs: Iterable[tuple[str, float]]) -> str:
        return ", ".join(f"{name} {number(value, 1)}" for name, value in pairs)

    positive = sum(value > 0 for value in totals.values())
    return (
        f"- `{study.plan.name}`: zysk na {positive} z {len(totals)} monet. Najwięcej R: "
        f"{show(ranked[:_TOP])}. Najmniej: {show(ranked[_TOP:][-_TOP:]) or 'jak wyżej'}."
    )


def _variants(study: StrategyStudy) -> list[str]:
    rows = []
    for variant in study.variants:
        name = variant.label.replace(".", ",").replace("=", " = ")
        rows.append(
            [
                f"**{name} (bazowy)**" if variant is study.base else name,
                str(len(variant.result.trades)),
                number(variant.performance.sharpe),
                _mean(variant.r_values),
                percent(variant.performance.total_return),
                percent(variant.performance.max_drawdown),
                _halted(variant),
            ]
        )
    return table(
        ["Wariant", "Transakcje", "Sharpe", "Średnie R", "Zysk", "Obsunięcie", "Zatrzymany"], rows
    )


def _events(study: StrategyStudy) -> list[str]:
    result = study.base.result
    rejected = [d for d in result.decisions if not d.approved]
    events = [e for e in result.kill_switch_events if e.trigger != EXPIRY_REASON]
    lines = [
        f"- `{study.plan.name}`: decyzji `risk` {len(result.decisions)}, w tym odrzuconych "
        f"{len(rejected)}; zdarzeń kill switch {len(events)}."
    ]
    lines += [f"  - {e.occurred_at:%Y-%m-%d %H:%M}: {e.level.name}, {e.trigger}" for e in events]
    return lines


def _composition(market: BasketMarket) -> list[str]:
    sizes: defaultdict[int, list[int]] = defaultdict(list)
    for month, basket in market.baskets.items():
        sizes[month.year].append(len(basket))
    return table(
        ["Rok", "Par w koszyku, najmniej", "najwięcej"],
        [[str(y), str(min(n)), str(max(n))] for y, n in sorted(sizes.items())],
    )


def render_basket_report(
    study: BasketStudy,
    market: BasketMarket,
    policy: RiskPolicy,
    *,
    generated_at: datetime,
    diagnostic: bool = False,
) -> str:
    """Raport w Markdown. Te same dane i konfiguracja dają ten sam tekst poza datą."""
    config = study.config
    fee = next(iter(market.costs.values())).fee_rate(Liquidity.TAKER)
    variants = sum(len(s.variants) for s in study.strategies)
    perpetual = config.market is InstrumentType.PERPETUAL
    goods = "kontraktów perpetual" if perpetual else "par"
    lines = [
        f"# {'Diagnostyka' if diagnostic else 'Badanie'} strategii na koszyku {goods}",
        "",
        f"Wygenerowano {generated_at:%d.%m.%Y %H:%M} UTC. Okres badawczy: "
        f"{config.research.start:%d.%m.%Y} do północy {study.days[-1]:%d.%m.%Y} UTC. "
        f"Karta badania: `{config.card}`.",
        "",
        _verdict(study, diagnostic=diagnostic),
        "",
        *_halts(study),
        "Wynik z przeszłości nie gwarantuje zysku. To symulacja, żadne zlecenie nie trafiło "
        "na giełdę.",
        "",
        "## Kryteria",
        "",
        *_criteria(study),
        "",
        f"Deflated Sharpe Ratio liczy {config.trials} prób: {variants} z tego badania i "
        f"{config.earlier_trials} z wcześniejszych. Przedział ufności losuje całe miesiące, bo "
        "monety rosną i spadają razem. PBO przy wyborze najlepszego wariantu spośród wszystkich "
        f"strategii naraz: {number(study.overall_pbo)}.",
        "",
        "## Wynik wariantów bazowych",
        "",
        *_summary(study),
        "",
        f"Bot ryzykuje {number(config.risk_per_trade_pct, 2)}% kapitału na transakcję, a limit "
        f"ekspozycji to {number(policy.limits.max_instrument_exposure_pct, 0)}% kapitału, więc "
        "większość pieniędzy leży w gotówce. Do porównania z trzymaniem monet służy Sharpe, a nie "
        "kwota zysku.",
        "",
        "## Skąd wziął się wynik",
        "",
        *_anatomy(study),
        "",
        "1 R to kwota ryzykowana w transakcji (strata przy stop-lossie razem z opłatami).",
        "",
        *(_coins(s) for s in study.strategies),
        *_directions(study),
        "",
        "## Rok po roku",
        "",
        *_years(study),
        "",
        "## Wszystkie warianty",
    ]
    for item in study.strategies:
        lines += ["", f"### `{item.plan.name}` {item.plan.version}", "", *_variants(item)]
    lines += [
        "",
        "## Skład koszyka",
        "",
        *_composition(market),
        "",
        f"Razem {len(market.instruments)} par, które choć raz weszły do koszyka.",
        "",
        "## Zdarzenia",
        "",
        *(line for s in study.strategies for line in _events(s)),
        "",
        "## Jak to odtworzyć",
        "",
        f"Opłata taker {percent(fee, 2)}, polityka ryzyka {policy.version}, skrót danych "
        f"`{study.data_fingerprint}`. Założenia wykonania i kosztów opisuje karta badania.",
        "",
    ]
    return "\n".join(lines)


def write_trades(study: BasketStudy, out: TextIO) -> int:
    """Wszystkie transakcje wariantów bazowych jako CSV; zwraca ich liczbę."""
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(
        ["strategia", "para", "kierunek", "otwarcie", "zamkniecie", "wejscie", "wyjscie", "ilosc",
         "powod", "koszty_usd", "finansowanie_usd", "netto_usd", "r"]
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
                    row.instrument_id.partition(".")[0],
                    "długa" if t.direction is Direction.LONG else "krótka",
                    f"{t.opened_at:%Y-%m-%d %H:%M}",
                    f"{t.closed_at:%Y-%m-%d %H:%M}",
                    f"{t.entry_price:.8g}",
                    f"{t.exit_price:.8g}",
                    f"{t.quantity.normalize():f}",
                    _KINDS[t.exit_kind],
                    f"{t.costs:.2f}",
                    f"{t.funding:.2f}",
                    f"{t.net_pnl:.2f}",
                    f"{t.r_multiple:.2f}",
                ]
            )
            count += 1
    return count


__all__ = ["render_basket_report", "write_trades"]
