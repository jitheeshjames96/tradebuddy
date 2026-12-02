"""Live NSE India market data: allIndices (Spot, Advances/Declines, India VIX), Gainers/Losers, and OI Spurts."""

from dataclasses import dataclass, field
from typing import Dict, List, Optional

import pandas as pd
import requests


@dataclass
class NSEIndexSnapshot:
    """Official NSE index quote and advance-decline breadth."""

    index_key: str
    nse_name: str
    last: float
    open_price: float
    high: float
    low: float
    prev_close: float
    pct_change: float
    advances: int
    declines: int
    unchanged: int


@dataclass
class NSEMarketOverview:
    """Combined live snapshot of NSE F&O indices and India VIX."""

    indices: Dict[str, NSEIndexSnapshot] = field(default_factory=dict)
    india_vix: Optional[float] = None
    india_vix_chg_pct: Optional[float] = None
    source: str = "nse_live"


NSE_INDEX_NAME_MAP: Dict[str, str] = {
    "NIFTY": "NIFTY 50",
    "BANKNIFTY": "NIFTY BANK",
    "FINNIFTY": "NIFTY FINANCIAL SERVICES",
    "MIDCPNIFTY": "NIFTY MIDCAP SELECT",
}


class NSEMarketClient:
    """Cookie-session HTTP client for nseindia.in live market endpoints."""

    BASE_URL = "https://www.nseindia.in"
    HEADERS = {
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
        ),
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": "https://www.nseindia.in/market-data/live-equity-market",
    }

    def __init__(self, timeout: int = 10) -> None:
        self.timeout = timeout
        self._session: Optional[requests.Session] = None

    def _get_session(self) -> requests.Session:
        if self._session is None:
            s = requests.Session()
            s.headers.update(self.HEADERS)
            s.get(f"{self.BASE_URL}/option-chain", timeout=self.timeout)
            self._session = s
        return self._session

    def get_json(self, path: str) -> dict:
        url = f"{self.BASE_URL}{path}"
        s = self._get_session()
        resp = s.get(url, timeout=self.timeout)
        if resp.status_code in (401, 403):
            self._session = None
            s = self._get_session()
            resp = s.get(url, timeout=self.timeout)
        resp.raise_for_status()
        return resp.json()

    def fetch_market_overview(self) -> NSEMarketOverview:
        """Fetch live Spot, Advances/Declines, and India VIX from NSE /api/allIndices."""
        payload = self.get_json("/api/allIndices")
        return parse_all_indices_payload(payload)

    def fetch_variations(self, kind: str = "gainers") -> dict:
        """Fetch official NSE top gainers or loosers from /api/live-analysis-variations."""
        return self.get_json(f"/api/live-analysis-variations?index={kind}")

    def fetch_oi_spurts(self, limit: int = 15) -> pd.DataFrame:
        """Fetch live NSE F&O Open Interest spurts."""
        payload = self.get_json("/api/live-analysis-oi-spurts-underlyings")
        return parse_oi_spurts_payload(payload, limit=limit)


def parse_all_indices_payload(payload: dict) -> NSEMarketOverview:
    """Parse NSE /api/allIndices JSON into NSEMarketOverview."""
    reverse_map = {v: k for k, v in NSE_INDEX_NAME_MAP.items()}
    overview = NSEMarketOverview()

    for row in payload.get("data", []):
        idx_name = str(row.get("index", "")).strip()
        if idx_name == "INDIA VIX":
            overview.india_vix = float(row.get("last") or 0.0)
            overview.india_vix_chg_pct = float(row.get("percentChange") or 0.0)
            continue

        if idx_name in reverse_map:
            key = reverse_map[idx_name]
            overview.indices[key] = NSEIndexSnapshot(
                index_key=key,
                nse_name=idx_name,
                last=float(row.get("last") or 0.0),
                open_price=float(row.get("open") or 0.0),
                high=float(row.get("high") or 0.0),
                low=float(row.get("low") or 0.0),
                prev_close=float(row.get("previousClose") or 0.0),
                pct_change=float(row.get("percentChange") or 0.0),
                advances=int(row.get("advances") or 0),
                declines=int(row.get("declines") or 0),
                unchanged=int(row.get("unchanged") or 0),
            )
    return overview


def parse_variation_rows(items: List[dict]) -> pd.DataFrame:
    """Normalize NSE gainers/loosers items into a clean DataFrame."""
    rows = []
    for item in items:
        ltp = float(item.get("ltp") or 0.0)
        high = float(item.get("high_price") or ltp)
        low = float(item.get("low_price") or ltp)
        chg = float(item.get("perChange") or item.get("net_price") or 0.0)
        range_pos = ((ltp - low) / (high - low) * 100.0) if high > low else 50.0
        rows.append(
            {
                "Stock": str(item.get("symbol", "")),
                "LTP": round(ltp, 2),
                "Chg %": round(chg, 2),
                "Day Range %": round(range_pos, 1),
                "Volume": str(item.get("trade_quantity", "")),
                "Turnover": str(item.get("turnover", "")),
            }
        )
    return pd.DataFrame(rows)


def parse_oi_spurts_payload(payload: dict, limit: int = 15) -> pd.DataFrame:
    """Parse NSE /api/live-analysis-oi-spurts-underlyings JSON into a DataFrame."""
    rows = []
    for item in payload.get("data", [])[:limit]:
        rows.append(
            {
                "Symbol": str(item.get("symbol", "")),
                "Latest OI": int(item.get("latestOI") or 0),
                "Prev OI": int(item.get("prevOI") or 0),
                "Chg OI": int(item.get("changeInOI") or 0),
                "OI Spurt %": round(float(item.get("avgInOI") or 0.0), 2),
                "Volume": int(item.get("volume") or 0),
            }
        )
    return pd.DataFrame(rows)
