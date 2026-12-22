"""Strategie bazowe: czysta logika bez dostępu do giełdy, konta i wielkości pozycji."""

from aurex_bots.strategies.base import Proposal, Strategy, StrategyContext
from aurex_bots.strategies.carry import CarryParams, FundingCarry
from aurex_bots.strategies.donchian import DonchianParams, DonchianTrend
from aurex_bots.strategies.momentum import MomentumParams, TimeSeriesMomentum
from aurex_bots.strategies.reversion import RangeReversion, ReversionParams
from aurex_bots.strategies.squeeze import SqueezeBreakout, SqueezeParams

__all__ = [
    "CarryParams",
    "DonchianParams",
    "DonchianTrend",
    "FundingCarry",
    "MomentumParams",
    "Proposal",
    "RangeReversion",
    "ReversionParams",
    "SqueezeBreakout",
    "SqueezeParams",
    "Strategy",
    "StrategyContext",
    "TimeSeriesMomentum",
]
