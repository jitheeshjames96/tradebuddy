"""Configuration for Indian indices, constituent stocks, timeframes, and analysis defaults."""

from dataclasses import dataclass
from datetime import datetime
from typing import Dict, List, Optional


@dataclass(frozen=True)
class IndexConfig:
    """Metadata and ticker mappings for an Indian index."""

    key: str
    display_name: str
    exchange: str
    yahoo_symbol: str
    volume_proxy_symbol: str
    nse_oc_symbol: str
    strike_step: int
    lot_size: int
    default_spot: float


# Revised lot sizes per NSE Circular NSE/FAOP/70616 (effective Jan 2026 expiries)
# and BSE Notice 20260930-58 (SENSEX 20 through Dec 2026, 25 from Jan 2027 expiries)
INDICES: Dict[str, IndexConfig] = {
    "NIFTY": IndexConfig(
        key="NIFTY",
        display_name="NIFTY 50",
        exchange="NSE",
        yahoo_symbol="^NSEI",
        volume_proxy_symbol="NIFTYBEES.NS",
        nse_oc_symbol="NIFTY",
        strike_step=50,
        lot_size=65,
        default_spot=25600.0,
    ),
    "BANKNIFTY": IndexConfig(
        key="BANKNIFTY",
        display_name="BANK NIFTY",
        exchange="NSE",
        yahoo_symbol="^NSEBANK",
        volume_proxy_symbol="BANKBEES.NS",
        nse_oc_symbol="BANKNIFTY",
        strike_step=100,
        lot_size=30,
        default_spot=63400.0,
    ),
    "FINNIFTY": IndexConfig(
        key="FINNIFTY",
        display_name="FINNIFTY",
        exchange="NSE",
        yahoo_symbol="NIFTY_FIN_SERVICE.NS",
        volume_proxy_symbol="NIFTYBEES.NS",
        nse_oc_symbol="FINNIFTY",
        strike_step=50,
        lot_size=60,
        default_spot=28500.0,
    ),
    "MIDCPNIFTY": IndexConfig(
        key="MIDCPNIFTY",
        display_name="NIFTY MIDCAP SELECT",
        exchange="NSE",
        yahoo_symbol="NIFTY_MID_SELECT.NS",
        volume_proxy_symbol="MID150BEES.NS",
        nse_oc_symbol="MIDCPNIFTY",
        strike_step=25,
        lot_size=120,
        default_spot=14400.0,
    ),
    "SENSEX": IndexConfig(
        key="SENSEX",
        display_name="BSE SENSEX",
        exchange="BSE",
        yahoo_symbol="^BSESN",
        volume_proxy_symbol="SENSEXIETF.NS",
        nse_oc_symbol="",  # BSE option chain is not served by NSE API
        strike_step=100,
        lot_size=20,
        default_spot=83300.0,
    ),
}


def get_effective_lot_size(index_key: str, expiry: Optional[str] = None) -> int:
    """Return active SEBI/exchange market lot size, handling BSE SENSEX Jan 2027 transition."""
    cfg = INDICES.get(index_key)
    if cfg is None:
        return 1
    if index_key == "SENSEX" and expiry:
        for fmt in ("%d-%b-%Y", "%Y-%m-%d", "%d-%m-%Y"):
            try:
                exp_dt = datetime.strptime(expiry.strip(), fmt)
                if exp_dt >= datetime(2027, 1, 1):
                    return 25
                break
            except ValueError:
                continue
    return cfg.lot_size

# Liquid heavyweight constituents driving each Indian index (Yahoo NSE symbols)
INDEX_CONSTITUENTS: Dict[str, List[str]] = {
    "NIFTY": [
        "RELIANCE.NS", "HDFCBANK.NS", "ICICIBANK.NS", "INFY.NS",
        "TCS.NS", "BHARTIARTL.NS", "SBIN.NS", "ITC.NS",
        "LT.NS", "AXISBANK.NS", "KOTAKBANK.NS", "BAJFINANCE.NS",
        "HINDUNILVR.NS", "MARUTI.NS", "SUNPHARMA.NS", "TITAN.NS",
    ],
    "BANKNIFTY": [
        "HDFCBANK.NS", "ICICIBANK.NS", "SBIN.NS", "KOTAKBANK.NS",
        "AXISBANK.NS", "INDUSINDBK.NS", "BANKBARODA.NS", "PNB.NS",
        "FEDERALBNK.NS", "IDFCFIRSTB.NS", "AUBANK.NS", "CANBK.NS",
    ],
    "FINNIFTY": [
        "HDFCBANK.NS", "ICICIBANK.NS", "SBIN.NS", "KOTAKBANK.NS",
        "AXISBANK.NS", "BAJFINANCE.NS", "BAJAJFINSV.NS", "SBILIFE.NS",
        "HDFCLIFE.NS", "SHRIRAMFIN.NS", "PFC.NS", "RECLTD.NS",
    ],
    "MIDCPNIFTY": [
        "PERSISTENT.NS", "COFORGE.NS", "MAXHEALTH.NS", "INDHOTEL.NS",
        "CUMMINSIND.NS", "POLYCAB.NS", "DIXON.NS", "MPHASIS.NS",
        "ASHOKLEY.NS", "ASTRAL.NS", "VOLTAS.NS", "AUROPHARMA.NS",
    ],
    "SENSEX": [
        "RELIANCE.NS", "HDFCBANK.NS", "ICICIBANK.NS", "INFY.NS",
        "TCS.NS", "BHARTIARTL.NS", "SBIN.NS", "ITC.NS",
        "LT.NS", "AXISBANK.NS", "M&M.NS", "BAJFINANCE.NS",
    ],
}

TIMEFRAMES: Dict[str, Dict[str, str]] = {
    "1m": {"interval": "1m", "period": "2d", "label": "1 Min (Scalping Entry)"},
    "5m": {"interval": "5m", "period": "5d", "label": "5 Min (Intraday Entry)"},
    "15m": {"interval": "15m", "period": "15d", "label": "15 Min (Intraday Structure)"},
    "1h": {"interval": "60m", "period": "60d", "label": "1 Hour (Swing Structure)"},
    "1d": {"interval": "1d", "period": "1y", "label": "1 Day (HTF Bias & Levels)"},
}

IST_TIMEZONE = "Asia/Kolkata"
MARKET_OPEN_TIME = "09:15"
MARKET_CLOSE_TIME = "15:30"
