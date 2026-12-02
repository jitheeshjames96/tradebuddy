"""Production-ready broker adapters (DhanHQ v2 & Zerodha Kite v3) + provider factory."""

import os
from datetime import datetime, timedelta
from typing import Dict, Optional, Tuple
from zoneinfo import ZoneInfo

import pandas as pd
import requests
from dotenv import load_dotenv

from config import INDICES, IST_TIMEZONE
from data.base import MarketDataProvider, OHLCVResult, OptionChainData, OptionChainProvider
from data.nse_option_chain import NSEOptionChainProvider
from data.yahoo_provider import YahooMarketDataProvider

load_dotenv()


def get_config_value(key: str, default: str = "") -> str:
    """Read configuration from environment variables or Streamlit secrets."""
    val = os.getenv(key)
    if val:
        return val.strip()
    try:
        import streamlit as st

        if key in st.secrets:
            return str(st.secrets[key]).strip()
    except Exception:
        pass
    return default


class DhanBrokerAdapter(MarketDataProvider, OptionChainProvider):
    """DhanHQ v2 REST API adapter for Indian indices OHLCV and Option Chain.

    Requires DHAN_CLIENT_ID and DHAN_ACCESS_TOKEN in .env or Streamlit secrets.
    Docs: https://dhanhq.co/docs/v2/
    """

    BASE_URL = "https://api.dhan.co/v2"
    # Standard Dhan Index Security IDs & Segments
    INDEX_MAP: Dict[str, Dict[str, str]] = {
        "NIFTY": {"securityId": "13", "exchangeSegment": "IDX_I"},
        "BANKNIFTY": {"securityId": "25", "exchangeSegment": "IDX_I"},
        "FINNIFTY": {"securityId": "27", "exchangeSegment": "IDX_I"},
        "MIDCPNIFTY": {"securityId": "442", "exchangeSegment": "IDX_I"},
        "SENSEX": {"securityId": "51", "exchangeSegment": "IDX_I"},
    }

    def __init__(self, client_id: str, access_token: str, timeout: int = 10) -> None:
        if not client_id or not access_token:
            raise ValueError("DHAN_CLIENT_ID and DHAN_ACCESS_TOKEN must be configured.")
        self.client_id = client_id
        self.access_token = access_token
        self.timeout = timeout

    def _headers(self) -> Dict[str, str]:
        return {
            "Content-Type": "application/json",
            "access-token": self.access_token,
            "client-id": self.client_id,
        }

    def fetch_ohlcv(
        self,
        index_key: str,
        timeframe: str = "5m",
        period: Optional[str] = None,
    ) -> OHLCVResult:
        meta = self.INDEX_MAP[index_key]
        ist = ZoneInfo(IST_TIMEZONE)
        now = datetime.now(ist)

        if timeframe == "1d":
            url = f"{self.BASE_URL}/charts/historical"
            from_dt = (now - timedelta(days=365)).strftime("%Y-%m-%d")
            payload = {
                "securityId": meta["securityId"],
                "exchangeSegment": meta["exchangeSegment"],
                "instrument": "INDEX",
                "expiryCode": 0,
                "fromDate": from_dt,
                "toDate": now.strftime("%Y-%m-%d"),
            }
        else:
            interval_map = {"1m": "1", "5m": "5", "15m": "15", "1h": "60"}
            days = 3 if timeframe == "1m" else 10 if timeframe == "5m" else 20
            url = f"{self.BASE_URL}/charts/intraday"
            payload = {
                "securityId": meta["securityId"],
                "exchangeSegment": meta["exchangeSegment"],
                "instrument": "INDEX",
                "interval": interval_map.get(timeframe, "5"),
                "fromDate": (now - timedelta(days=days)).strftime("%Y-%m-%d 09:15:00"),
                "toDate": now.strftime("%Y-%m-%d %H:%M:%S"),
            }

        resp = requests.post(url, json=payload, headers=self._headers(), timeout=self.timeout)
        resp.raise_for_status()
        data = resp.json()

        timestamps = pd.to_datetime(data.get("timestamp", []), unit="s", utc=True).tz_convert(IST_TIMEZONE)
        df = pd.DataFrame(
            {
                "open": data.get("open", []),
                "high": data.get("high", []),
                "low": data.get("low", []),
                "close": data.get("close", []),
                "volume": data.get("volume", [0] * len(timestamps)),
            },
            index=pd.DatetimeIndex(timestamps, name="timestamp"),
        )
        vol_src = "direct" if (not df.empty and (df["volume"] > 0).any()) else "unavailable"
        return OHLCVResult(
            df=df,
            symbol=f"DHAN:{index_key}",
            timeframe=timeframe,
            source="dhan_v2",
            volume_source=vol_src,
        )

    def fetch_option_chain(
        self,
        index_key: str,
        expiry: Optional[str] = None,
        spot_override: Optional[float] = None,
    ) -> OptionChainData:
        _ = spot_override
        meta = self.INDEX_MAP[index_key]
        exp_resp = requests.post(
            f"{self.BASE_URL}/optionchain/expirylist",
            json={"UnderlyingScrip": int(meta["securityId"]), "UnderlyingSeg": meta["exchangeSegment"]},
            headers=self._headers(),
            timeout=self.timeout,
        )
        exp_resp.raise_for_status()
        expiries = exp_resp.json().get("data", [])
        if not expiries:
            raise ValueError(f"Dhan returned no expiries for {index_key}")

        selected_expiry = expiry if expiry in expiries else expiries[0]
        oc_resp = requests.post(
            f"{self.BASE_URL}/optionchain",
            json={
                "UnderlyingScrip": int(meta["securityId"]),
                "UnderlyingSeg": meta["exchangeSegment"],
                "Expiry": selected_expiry,
            },
            headers=self._headers(),
            timeout=self.timeout,
        )
        oc_resp.raise_for_status()
        oc_json = oc_resp.json().get("data", {})
        spot = float(oc_json.get("last_price") or INDICES[index_key].default_spot)

        rows = []
        for strike_str, leg in (oc_json.get("oc") or {}).items():
            ce = leg.get("ce", {}) or {}
            pe = leg.get("pe", {}) or {}
            rows.append(
                {
                    "strike": float(strike_str),
                    "ce_oi": int(ce.get("oi", 0) or 0),
                    "ce_chg_oi": int((ce.get("oi", 0) or 0) - (ce.get("previous_oi", 0) or 0)),
                    "ce_vol": int(ce.get("volume", 0) or 0),
                    "ce_iv": float(ce.get("implied_volatility", 0.0) or 0.0),
                    "ce_ltp": float(ce.get("last_price", 0.0) or 0.0),
                    "pe_oi": int(pe.get("oi", 0) or 0),
                    "pe_chg_oi": int((pe.get("oi", 0) or 0) - (pe.get("previous_oi", 0) or 0)),
                    "pe_vol": int(pe.get("volume", 0) or 0),
                    "pe_iv": float(pe.get("implied_volatility", 0.0) or 0.0),
                    "pe_ltp": float(pe.get("last_price", 0.0) or 0.0),
                }
            )
        chain = pd.DataFrame(rows).sort_values("strike").reset_index(drop=True)
        return OptionChainData(
            symbol=index_key,
            spot_price=spot,
            expiry=selected_expiry,
            available_expiries=expiries,
            chain=chain,
            source="dhan_v2",
        )


class KiteBrokerAdapter(MarketDataProvider, OptionChainProvider):
    """Zerodha Kite Connect v3 REST adapter for Indian indices OHLCV."""

    BASE_URL = "https://api.kite.trade"
    INDEX_TOKENS: Dict[str, int] = {
        "NIFTY": 256265,
        "BANKNIFTY": 260105,
        "FINNIFTY": 257801,
        "MIDCPNIFTY": 288009,
        "SENSEX": 265,
    }

    def __init__(self, api_key: str, access_token: str, timeout: int = 10) -> None:
        if not api_key or not access_token:
            raise ValueError("KITE_API_KEY and KITE_ACCESS_TOKEN must be configured.")
        self.api_key = api_key
        self.access_token = access_token
        self.timeout = timeout
        self._nse_fallback = NSEOptionChainProvider(allow_demo_fallback=True)

    def _headers(self) -> Dict[str, str]:
        return {
            "X-Kite-Version": "3",
            "Authorization": f"token {self.api_key}:{self.access_token}",
        }

    def fetch_ohlcv(
        self,
        index_key: str,
        timeframe: str = "5m",
        period: Optional[str] = None,
    ) -> OHLCVResult:
        token = self.INDEX_TOKENS[index_key]
        interval_map = {
            "1m": "minute",
            "5m": "5minute",
            "15m": "15minute",
            "1h": "60minute",
            "1d": "day",
        }
        kite_int = interval_map.get(timeframe, "5minute")
        ist = ZoneInfo(IST_TIMEZONE)
        now = datetime.now(ist)
        days = 3 if timeframe == "1m" else 15 if timeframe in ("5m", "15m") else 60 if timeframe == "1h" else 365
        from_dt = (now - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
        to_dt = now.strftime("%Y-%m-%d %H:%M:%S")

        resp = requests.get(
            f"{self.BASE_URL}/instruments/historical/{token}/{kite_int}",
            params={"from": from_dt, "to": to_dt},
            headers=self._headers(),
            timeout=self.timeout,
        )
        resp.raise_for_status()
        candles = resp.json().get("data", {}).get("candles", [])
        rows = [
            {"timestamp": c[0], "open": c[1], "high": c[2], "low": c[3], "close": c[4], "volume": c[5]}
            for c in candles
        ]
        df = pd.DataFrame(rows)
        if not df.empty:
            df["timestamp"] = pd.to_datetime(df["timestamp"]).dt.tz_convert(IST_TIMEZONE)
            df = df.set_index("timestamp")
        return OHLCVResult(
            df=df,
            symbol=f"KITE:{index_key}",
            timeframe=timeframe,
            source="kite_v3",
            volume_source="direct" if (not df.empty and (df["volume"] > 0).any()) else "unavailable",
        )

    def fetch_option_chain(
        self,
        index_key: str,
        expiry: Optional[str] = None,
        spot_override: Optional[float] = None,
    ) -> OptionChainData:
        # Kite Connect exposes individual NFO/BFO quotes rather than a single option-chain endpoint;
        # use NSE v3 option chain or extend with Kite instruments dump filtering here.
        return self._nse_fallback.fetch_option_chain(index_key, expiry=expiry, spot_override=spot_override)


def get_providers(
    mode: str = "free",
    allow_demo_fallback: bool = True,
) -> Tuple[MarketDataProvider, OptionChainProvider]:
    """Factory returning (MarketDataProvider, OptionChainProvider) for the chosen mode."""
    selected = (mode or get_config_value("DATA_PROVIDER", "free")).lower()

    if selected == "dhan":
        adapter = DhanBrokerAdapter(
            client_id=get_config_value("DHAN_CLIENT_ID"),
            access_token=get_config_value("DHAN_ACCESS_TOKEN"),
        )
        return adapter, adapter

    if selected == "kite":
        adapter = KiteBrokerAdapter(
            api_key=get_config_value("KITE_API_KEY"),
            access_token=get_config_value("KITE_ACCESS_TOKEN"),
        )
        return adapter, adapter

    return (
        YahooMarketDataProvider(allow_demo_fallback=allow_demo_fallback),
        NSEOptionChainProvider(allow_demo_fallback=allow_demo_fallback),
    )
