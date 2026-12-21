"""Import plików historycznych Kraken OHLCVT (ZIP, katalog albo pojedynczy CSV).

Kraken publikuje pełną historię świec jako pliki ``<ALTNAME>_<minuty>.csv`` (np.
``XBTUSD_60.csv``) w archiwach ZIP: pełnym i kwartalnych. Pliki pobiera się ręcznie ze
strony Krakena (Downloadable historical OHLCVT data); ścieżka trafia tu jako argument.
"""

from __future__ import annotations

import re
import shutil
import tempfile
import zipfile
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path, PurePosixPath

from aurex_bots.market_data.store import ImportResult, MarketStore

_NAME = re.compile(r"^(?P<pair>[A-Z0-9]+)_(?P<minutes>\d+)\.csv$", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class OhlcvtEntry:
    """Plik w źródle: ``member`` to nazwa w ZIP albo ścieżka w katalogu."""

    member: str
    pair: str
    minutes: int


def parse_name(name: str) -> tuple[str, int] | None:
    match = _NAME.match(PurePosixPath(name).name)
    if not match:
        return None
    return match["pair"].upper(), int(match["minutes"])


def list_entries(source: Path) -> list[OhlcvtEntry]:
    """Pliki OHLCVT w ZIP, katalogu (bez rekurencji w głąb podkatalogów) albo pojedynczy CSV."""
    if source.is_dir():
        names = [str(p) for p in sorted(source.iterdir()) if p.is_file()]
    elif zipfile.is_zipfile(source):
        with zipfile.ZipFile(source) as archive:
            names = [i.filename for i in archive.infolist() if not i.is_dir()]
    else:
        names = [str(source)]
    entries = []
    for name in names:
        parsed = parse_name(name)
        if parsed:
            entries.append(OhlcvtEntry(member=name, pair=parsed[0], minutes=parsed[1]))
    return entries


@contextmanager
def _materialize(source: Path, entry: OhlcvtEntry) -> Iterator[Path]:
    """Zwraca ścieżkę do CSV; z ZIP wypakowuje tylko ten plik do nowego katalogu tymczasowego."""
    if not zipfile.is_zipfile(source) or source.is_dir():
        yield Path(entry.member)
        return
    with tempfile.TemporaryDirectory(prefix="aurex-ohlcvt-") as tmp:
        target = Path(tmp) / "data.csv"
        with (
            zipfile.ZipFile(source) as archive,
            archive.open(entry.member) as src,
            target.open("wb") as dst,
        ):
            shutil.copyfileobj(src, dst, length=1 << 20)
        yield target


def import_ohlcvt(
    store: MarketStore,
    source: Path,
    *,
    pairs: Mapping[str, str],
    imported_at: datetime,
    intervals: set[int] | None = None,
) -> list[ImportResult]:
    """Importuje pliki par z ``pairs`` (``{"XBTUSD": "BTC/USD.KRAKEN"}``).

    ``intervals`` w minutach ogranicza import (np. ``{60, 1440}``).
    """
    wanted = {k.upper(): v for k, v in pairs.items()}
    results = []
    for entry in list_entries(source):
        instrument_id = wanted.get(entry.pair)
        if instrument_id is None or (intervals and entry.minutes not in intervals):
            continue
        with _materialize(source, entry) as csv_path:
            results.append(
                store.import_ohlcvt_csv(
                    csv_path,
                    instrument_id,
                    entry.minutes * 60,
                    imported_at=imported_at,
                    label=f"{source.name}:{PurePosixPath(entry.member).name}",
                )
            )
    return results


__all__ = ["OhlcvtEntry", "import_ohlcvt", "list_entries", "parse_name"]
