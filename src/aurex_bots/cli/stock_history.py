"""Historia akcji do badania: pobieranie z Alpaki i składanie tablicy cen.

Zakres dat pochodzi z pliku badania i nie da się go zmienić z komendy: okres zamrożony nie jest
pobierany. Komendy pokazują nazwy i liczby spółek, a nie ceny ani zwroty.
"""

from __future__ import annotations

import argparse
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import date, timedelta

import numpy as np

from aurex_bots.cli.context import Context
from aurex_bots.core import ConfigurationError
from aurex_bots.integration.alpaca import (
    AlpacaApiError,
    AlpacaDataClient,
    read_keys,
)
from aurex_bots.market_data.stock_store import (
    BarVersion,
    LiquidityRule,
    StockAsset,
    StockStore,
)
from aurex_bots.processing.stock_history import HistoryNotes, build_panel
from aurex_bots.processing.stock_panel import StockPanel
from aurex_bots.quant_lab.stock_study import StockStudyConfig, load_stock_study

_BATCH = 100
_BAD_REQUEST = 400
#: Zwykłe akcje, także z klasą, np. BRK.B. Pomija akcje uprzywilejowane, warranty i kody wewnętrzne.
_COMMON_STOCK = re.compile(r"[A-Z]{1,5}(\.[A-Z])?")
#: Kandydatów bierzemy z zapasem, bo powtórzone historie zajmują miejsca w rankingu.
_MARGIN = 1.25


def _range(config: StockStudyConfig) -> tuple[date, date]:
    """Od początku rozbiegu do ostatniego dnia okresu badawczego."""
    return config.history_start, config.research.end - timedelta(days=1)


def companies(config: StockStudyConfig, assets: Sequence[StockAsset]) -> list[str]:
    return [
        a.symbol
        for a in assets
        if _COMMON_STOCK.fullmatch(a.symbol)
        and a.symbol != config.market_symbol
        and config.universe.is_company(a.symbol, a.name)
    ]


def candidates(config: StockStudyConfig, store: StockStore) -> tuple[list[str], dict[str, str]]:
    """Spółki, które mogą wejść do koszyka, i pominięte symbole z powtórzoną historią."""
    rules = config.universe
    found = store.liquid(
        companies(config, store.assets()),
        LiquidityRule(
            size=round(rules.size * _MARGIN),
            min_price=rules.min_price,
            turnover_days=rules.turnover_days,
            min_history_days=rules.min_history_days,
        ),
        calendar=config.market_symbol,
    )
    repeated = store.repeated(found)
    return [s for s in found if s not in repeated], repeated


@dataclass(frozen=True, slots=True)
class StockDownload:
    """Pobieranie jednego zakresu dat partiami spółek."""

    echo: Callable[[str], None]
    client: AlpacaDataClient
    store: StockStore
    first: date
    last: date

    def fetch(self, symbols: Sequence[str], version: BarVersion) -> None:
        todo = self._missing(symbols, version)
        self.echo(f"Świece {version}: spółek {len(symbols)}, do pobrania {len(todo)}")
        unknown: list[str] = []
        for start in range(0, len(todo), _BATCH):
            batch = todo[start : start + _BATCH]
            rows, bad = _divide(batch, lambda s: self._save(s, version, empty_is_final=False))
            self._note_empty(bad, version)
            unknown += bad
            self.echo(f"  {start + len(batch)}/{len(todo)}, świec {sum(rows)}")
        if unknown:
            self.echo(f"  Alpaca nie przyjęła symboli: {', '.join(unknown)}")
        self._recover(self._missing(todo, version), version)

    def _recover(self, lost: Sequence[str], version: BarVersion) -> None:
        """Pyta jeszcze raz o spółki bez żadnej świecy.

        Alpaca łączy historie po zmianach symbolu. Gdy w jednym zapytaniu są dwie spółki z tą samą
        dawną nazwą, np. DOW i DD, oddaje tylko jedną. Osobno oddaje obie.
        """
        for start in range(0, len(lost), _BATCH):
            batch = lost[start : start + _BATCH]
            answers, _ = _divide(batch, lambda s: self._traded(s, version))
            found = sorted(set[str]().union(*answers))
            self._note_empty([s for s in batch if s not in found], version)
            for symbol in found:
                if not self._save([symbol], version, empty_is_final=False):
                    self._save([symbol], version, follow_renames=False)
            self.echo(f"  puste jeszcze raz: {start + len(batch)}/{len(lost)}, jest {len(found)}")

    def _missing(self, symbols: Sequence[str], version: BarVersion) -> list[str]:
        return self.store.missing(symbols, version, first=self.first, last=self.last)

    def _note_empty(self, symbols: Sequence[str], version: BarVersion) -> None:
        if symbols:
            self.store.save_batch(symbols, version, (), first=self.first, last=self.last)

    def _traded(self, symbols: Sequence[str], version: BarVersion) -> set[str]:
        """Które z symboli mają jakąkolwiek świecę pod tą samą nazwą."""
        pages = self.client.daily_bars(
            symbols, self.first, self.last, adjustment=version, follow_renames=False
        )
        return {bar.symbol for page in pages for bar in page}

    def _save(
        self,
        symbols: Sequence[str],
        version: BarVersion,
        *,
        follow_renames: bool = True,
        empty_is_final: bool = True,
    ) -> int:
        first, last = self.first, self.last
        pages = self.client.daily_bars(
            symbols, first, last, adjustment=version, follow_renames=follow_renames
        )
        return self.store.save_batch(
            symbols, version, pages, first=first, last=last, empty_is_final=empty_is_final
        )


def _divide[T](
    symbols: Sequence[str], ask: Callable[[Sequence[str]], T]
) -> tuple[list[T], list[str]]:
    """Odpowiedzi i nieznane symbole.

    Gdy Alpaca nie zna symbolu, odrzuca całe zapytanie, więc dzielimy je na pół.
    """
    try:
        return [ask(symbols)], []
    except AlpacaApiError as exc:
        if exc.status != _BAD_REQUEST:
            raise
        if len(symbols) == 1:
            return [], list(symbols)
    middle = len(symbols) // 2
    left, unknown_left = _divide(symbols[:middle], ask)
    right, unknown_right = _divide(symbols[middle:], ask)
    return left + right, unknown_left + unknown_right


def _gaps(config: StockStudyConfig, store: StockStore, symbols: Sequence[str]) -> tuple[str, ...]:
    """Spółki bez cen skorygowanych; odmawia, gdy którejś nie ma na liście znanych luk.

    Taka spółka znika z koszyka po cichu, a wynik badania jest inny.
    """
    found = store.unadjusted(symbols)
    known = {g.symbol for g in config.known_gaps}
    if unknown := [s for s in found if s not in known]:
        msg = (
            f"Spółki z cenami surowymi, ale bez skorygowanych: {', '.join(unknown)}. "
            "Nie ma ich na liście znanych luk badania. "
            "Pobierz historię od nowa, do innego pliku: stocks history --history PLIK"
        )
        raise ConfigurationError(msg)
    return tuple(found)


def cmd_stocks_history(args: argparse.Namespace, ctx: Context) -> int:
    """Pobiera historię do badania. Przerwane pobieranie uruchomione ponownie idzie dalej."""
    config = load_stock_study(args.study)
    first, last = _range(config)
    ctx.echo(f"Zakres: {first} do {last}. Późniejszych dni nie pobieram.")
    keys = read_keys(args.secrets)
    trading, client = ctx.trading_factory(keys), ctx.data_factory(keys)
    with StockStore(args.history) as store:
        listed = [
            StockAsset(a.symbol, a.name, a.exchange, active)
            for active, assets in (
                (False, trading.assets("inactive")),
                (True, trading.assets("active")),
            )
            for a in assets
        ]
        ctx.echo(f"Akcji na liście, razem z wycofanymi: {store.replace_assets(listed)}")
        download = StockDownload(ctx.echo, client, store, first, last)
        index = [config.market_symbol]
        download.fetch(index, "raw")
        download.fetch(index, "all")
        download.fetch(companies(config, store.assets()), "raw")
        chosen, repeated = candidates(config, store)
        ctx.echo(f"Spółek, które mogły wejść do koszyka: {len(chosen)}")
        ctx.echo(f"Pominięte symbole z powtórzoną historią: {len(repeated)}")
        download.fetch(chosen, "split")
        download.fetch(chosen, "all")
        for line in config.describe_gaps(_gaps(config, store, chosen)):
            ctx.echo(line)
    ctx.echo("Gotowe. Nazwy do przejrzenia: aurex-bots stocks candidates")
    return 0


def cmd_stocks_candidates(args: argparse.Namespace, ctx: Context) -> int:
    """Nazwy kandydatów do przeglądu, bez cen, żeby wykluczenia nie zależały od wyniku."""
    config = load_stock_study(args.study)
    with StockStore(args.history) as store:
        assets = {a.symbol: a for a in store.assets()}
        chosen, repeated = candidates(config, store)
    for symbol in chosen:
        asset = assets[symbol]
        gone = "" if asset.active else " (dziś nienotowana)"
        ctx.echo(f"{symbol:<7} {asset.name}{gone}")
    withdrawn = sum(not assets[s].active for s in chosen)
    ctx.echo(f"\nRazem {len(chosen)}, w tym dziś nienotowanych: {withdrawn}")
    for shorter, longer in sorted(repeated.items()):
        ctx.echo(f"Pominięte {shorter}: ta sama historia co {longer}")
    return 0


def load_panel(config: StockStudyConfig, store: StockStore) -> tuple[StockPanel, HistoryNotes]:
    """Tablica cen badania z zapisanej historii; odmawia, gdy czegoś brakuje."""
    first, last = _range(config)
    days = store.sessions(config.market_symbol)
    if not days:
        msg = "Brak historii akcji. Najpierw: aurex-bots stocks history"
        raise ConfigurationError(msg)
    if days[-1] > last:
        msg = f"Historia sięga {days[-1]}, a okres badawczy kończy się {last}"
        raise ConfigurationError(msg)
    chosen, _ = candidates(config, store)
    versions: tuple[BarVersion, ...] = ("split", "all")
    lacking = {s for v in versions for s in store.missing(chosen, v, first=first, last=last)}
    if lacking:
        msg = f"Brak cen skorygowanych {len(lacking)} spółek. Uruchom jeszcze raz: stocks history"
        raise ConfigurationError(msg)
    gaps = _gaps(config, store, chosen)
    panel, notes = assemble(config, store, days, chosen)
    return panel, replace(notes, gaps=gaps)


def assemble(
    config: StockStudyConfig, store: StockStore, days: Sequence[date], symbols: Sequence[str]
) -> tuple[StockPanel, HistoryNotes]:
    """Składa tablicę z zapisanych świec; indeks musi mieć cenę w każdej sesji."""
    market = store.matrices([config.market_symbol], days, "all")["close"][:, 0]
    if np.isnan(market).any():
        msg = f"Indeks {config.market_symbol} nie ma ceny w każdej sesji"
        raise ConfigurationError(msg)
    return build_panel(
        days,
        symbols,
        raw=store.matrices(symbols, days, "raw"),
        split=store.matrices(symbols, days, "split"),
        total_close=store.matrices(symbols, days, "all")["close"],
        market=market,
    )


__all__ = [
    "StockDownload",
    "assemble",
    "candidates",
    "cmd_stocks_candidates",
    "cmd_stocks_history",
    "companies",
    "load_panel",
]
