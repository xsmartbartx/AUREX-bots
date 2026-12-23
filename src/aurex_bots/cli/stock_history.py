"""Historia akcji do badania: pobieranie z Alpaki i składanie tablicy cen.

Zakres dat pochodzi z pliku badania i nie da się go zmienić z komendy: okres zamrożony nie jest
pobierany. Komendy pokazują nazwy i liczby spółek, a nie ceny ani zwroty.
"""

from __future__ import annotations

import argparse
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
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
        todo = self.store.missing(symbols, version, first=self.first, last=self.last)
        self.echo(f"Świece {version}: spółek {len(symbols)}, do pobrania {len(todo)}")
        unknown: list[str] = []
        for start in range(0, len(todo), _BATCH):
            batch = todo[start : start + _BATCH]
            rows, bad = self._save(batch, version)
            unknown += bad
            self.echo(f"  {start + len(batch)}/{len(todo)}, świec {rows}")
        if unknown:
            self.echo(f"  Alpaca nie przyjęła symboli: {', '.join(unknown)}")

    def _save(self, symbols: Sequence[str], version: BarVersion) -> tuple[int, list[str]]:
        """Gdy Alpaca nie zna symbolu, odrzuca całe zapytanie, więc dzielimy je na pół."""
        first, last = self.first, self.last
        try:
            pages = self.client.daily_bars(symbols, first, last, adjustment=version)
            return self.store.save_batch(symbols, version, pages, first=first, last=last), []
        except AlpacaApiError as exc:
            if exc.status != _BAD_REQUEST:
                raise
            if len(symbols) == 1:
                self.store.save_batch(symbols, version, (), first=first, last=last)
                return 0, list(symbols)
        middle = len(symbols) // 2
        left, bad_left = self._save(symbols[:middle], version)
        right, bad_right = self._save(symbols[middle:], version)
        return left + right, bad_left + bad_right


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
    return assemble(config, store, days, chosen)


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
