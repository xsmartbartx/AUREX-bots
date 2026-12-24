"""Moduł market-data: świeżość danych, świece, magazyn historii i raport jakości.

Zależy tylko od ``core``. Źródła danych (np. Kraken) podłącza warstwa CLI/runtime przez
protokoły, więc ten moduł nie importuje ``integration``.
"""

from aurex_bots.market_data.backfill import BackfillResult, backfill_trades
from aurex_bots.market_data.candles import (
    CandleCloser,
    Gap,
    TradeAggregator,
    align,
    find_gaps,
    resample,
)
from aurex_bots.market_data.freshness import FreshnessMonitor
from aurex_bots.market_data.ohlcvt import import_ohlcvt, list_entries
from aurex_bots.market_data.quality import QualityReport, QualityThresholds, build_report
from aurex_bots.market_data.store import ImportResult, MarketStore

__all__ = [
    "BackfillResult",
    "CandleCloser",
    "FreshnessMonitor",
    "Gap",
    "ImportResult",
    "MarketStore",
    "QualityReport",
    "QualityThresholds",
    "TradeAggregator",
    "align",
    "backfill_trades",
    "build_report",
    "find_gaps",
    "import_ohlcvt",
    "list_entries",
    "resample",
]
