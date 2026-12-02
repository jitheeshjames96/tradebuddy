"""Base data models and provider interfaces for market data and option chains."""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from typing import List, Optional

import pandas as pd


@dataclass
class OHLCVResult:
    """Normalized OHLCV dataset with volume source metadata."""

    df: pd.DataFrame  # Columns: open, high, low, close, volume (DatetimeIndex in IST)
    symbol: str
    timeframe: str
    source: str
    volume_source: str  # "direct" | "etf_proxy" | "synthetic" | "unavailable"
    fetched_at: datetime = field(default_factory=datetime.now)
    note: str = ""


@dataclass
class OptionChainData:
    """Normalized option chain table and spot metadata."""

    symbol: str
    spot_price: float
    expiry: str
    available_expiries: List[str]
    chain: pd.DataFrame
    # Expected columns in chain:
    # strike, ce_oi, ce_chg_oi, ce_vol, ce_iv, ce_ltp,
    # pe_oi, pe_chg_oi, pe_vol, pe_iv, pe_ltp
    source: str  # "nse_live" | "demo" | "broker"
    fetched_at: datetime = field(default_factory=datetime.now)
    note: str = ""


class MarketDataProvider(ABC):
    """Abstract interface for fetching historical/live OHLCV bars."""

    @abstractmethod
    def fetch_ohlcv(
        self,
        index_key: str,
        timeframe: str = "5m",
        period: Optional[str] = None,
    ) -> OHLCVResult:
        """Return normalized OHLCV candles in IST timezone."""


class OptionChainProvider(ABC):
    """Abstract interface for fetching option chain snapshots."""

    @abstractmethod
    def fetch_option_chain(
        self,
        index_key: str,
        expiry: Optional[str] = None,
    ) -> OptionChainData:
        """Return normalized option chain snapshot for the selected expiry."""
