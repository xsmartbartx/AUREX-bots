"""Bot na akcje z USA na koncie paper w Alpace: składa go z modułów i prowadzi konto."""

from aurex_bots.stocks.liquidation import (
    Liquidation,
    LiquidationStatus,
    OpenPosition,
    liquidate,
)

#: Łącze z poleceniami dla działającego bota, w jego katalogu.
CHANNEL_FILE = "channel.sqlite"

__all__ = ["CHANNEL_FILE", "Liquidation", "LiquidationStatus", "OpenPosition", "liquidate"]
