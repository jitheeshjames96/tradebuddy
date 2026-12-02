"""Production-ready broker adapters (DhanHQ v2 & Zerodha Kite v3) + provider factory."""

import io
import os
from datetime import datetime, timedelta
from typing import Any, Dict, Optional, Tuple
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
    SCRIP_MASTER_DETAILED_URL = "https://images.dhan.co/api-data/api-scrip-master-detailed.csv"
    # Standard Dhan Index Security IDs & Segments
    INDEX_MAP: Dict[str, Dict[str, str]] = {
        "NIFTY": {"securityId": "13", "exchangeSegment": "IDX_I", "fnoSegment": "NSE_FNO"},
        "BANKNIFTY": {"securityId": "25", "exchangeSegment": "IDX_I", "fnoSegment": "NSE_FNO"},
        "FINNIFTY": {"securityId": "27", "exchangeSegment": "IDX_I", "fnoSegment": "NSE_FNO"},
        "MIDCPNIFTY": {"securityId": "442", "exchangeSegment": "IDX_I", "fnoSegment": "NSE_FNO"},
        "SENSEX": {"securityId": "51", "exchangeSegment": "IDX_I", "fnoSegment": "BSE_FNO"},
    }
    _INSTRUMENT_CACHE: Dict[str, Tuple[str, pd.DataFrame]] = {}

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

    def verify_connection(self) -> Dict[str, Any]:
        """Validate 24h Dhan access token via /v2/profile and /v2/fundlimit."""
        try:
            prof_resp = requests.get(
                f"{self.BASE_URL}/profile",
                headers=self._headers(),
                timeout=self.timeout,
            )
            if prof_resp.status_code != 200:
                return {
                    "ok": False,
                    "error": f"Token check failed ({prof_resp.status_code}): {prof_resp.text[:160]}",
                }
            prof = prof_resp.json() or {}
            fund_resp = requests.get(
                f"{self.BASE_URL}/fundlimit",
                headers=self._headers(),
                timeout=self.timeout,
            )
            funds = fund_resp.json() if fund_resp.status_code == 200 else {}
            avail = float(funds.get("availabelBalance") or funds.get("availableBalance") or 0.0)
            utilized = float(funds.get("utilizedAmount") or 0.0)
            return {
                "ok": True,
                "client_id": str(prof.get("dhanClientId") or self.client_id),
                "token_validity": str(prof.get("tokenValidity") or prof.get("status") or "ACTIVE"),
                "data_plan": str(prof.get("dataPlan") or ""),
                "active_segment": str(prof.get("activeSegment") or ""),
                "available_balance": round(avail, 2),
                "utilized_amount": round(utilized, 2),
                "error": "",
            }
        except Exception as exc:
            return {"ok": False, "error": f"Dhan connection error: {exc}"}

    def _load_fno_instruments(self, fno_segment: str) -> pd.DataFrame:
        """Download and daily-cache Dhan F&O instrument master for NSE_FNO / BSE_FNO."""
        today_str = datetime.now(ZoneInfo(IST_TIMEZONE)).strftime("%Y-%m-%d")
        cached = self._INSTRUMENT_CACHE.get(fno_segment)
        if cached and cached[0] == today_str and not cached[1].empty:
            return cached[1]

        resp = requests.get(
            f"{self.BASE_URL}/instrument/{fno_segment}",
            headers=self._headers(),
            timeout=20,
        )
        resp.raise_for_status()
        df = pd.read_csv(io.StringIO(resp.text), low_memory=False)
        self._INSTRUMENT_CACHE[fno_segment] = (today_str, df)
        return df

    @staticmethod
    def _normalize_expiry_iso(expiry: str) -> str:
        exp = str(expiry or "").strip()
        for fmt in ("%Y-%m-%d", "%d-%b-%Y", "%d-%m-%Y"):
            try:
                return datetime.strptime(exp, fmt).strftime("%Y-%m-%d")
            except ValueError:
                continue
        return exp

    def resolve_option_security_id(
        self,
        index_key: str,
        expiry: str,
        strike: float,
        opt_type: str,
    ) -> Tuple[Optional[str], str, str]:
        """Resolve exact Dhan numerical securityId, exchangeSegment & trading symbol."""
        meta = self.INDEX_MAP.get(index_key)
        if not meta:
            return None, "", ""
        fno_seg = meta["fnoSegment"]
        df = self._load_fno_instruments(fno_seg)
        if df.empty:
            return None, fno_seg, ""

        cols = {c.upper(): c for c in df.columns}
        sym_col = cols.get("UNDERLYING_SYMBOL") or cols.get("SYMBOL_NAME") or cols.get("SEM_TRADING_SYMBOL")
        exp_col = cols.get("EXPIRY_DATE") or cols.get("SM_EXPIRY_DATE") or cols.get("SEM_EXPIRY_DATE")
        strike_col = cols.get("STRIKE_PRICE") or cols.get("SEM_STRIKE_PRICE")
        opt_col = cols.get("OPTION_TYPE") or cols.get("SEM_OPTION_TYPE")
        sec_col = cols.get("SECURITY_ID") or cols.get("SEM_SMST_SECURITY_ID")
        trd_col = cols.get("EXCHANGE_TRADE_SYMBOL") or cols.get("SEM_TRADING_SYMBOL") or cols.get("DISPLAY_NAME")
        inst_col = cols.get("INSTRUMENT_TYPE") or cols.get("SEM_EXCH_INSTRUMENT_TYPE")

        if not all([sym_col, exp_col, strike_col, opt_col, sec_col]):
            return None, fno_seg, ""

        sub = df.copy()
        if inst_col:
            sub = sub[sub[inst_col].astype(str).str.upper().str.contains("OPT", na=False)]
        sub = sub[sub[sym_col].astype(str).str.upper() == index_key.upper()]
        sub = sub[sub[opt_col].astype(str).str.upper() == opt_type.upper()]

        sub["_strike_num"] = pd.to_numeric(sub[strike_col], errors="coerce")
        sub = sub[(sub["_strike_num"] - float(strike)).abs() < 0.01]
        if sub.empty:
            return None, fno_seg, ""

        target_iso = self._normalize_expiry_iso(expiry)
        sub["_exp_iso"] = sub[exp_col].astype(str).apply(self._normalize_expiry_iso)
        exp_matched = sub[sub["_exp_iso"] == target_iso]
        if exp_matched.empty and target_iso:
            # Fallback to nearest upcoming expiry if NSE string format differs slightly
            upcoming = sub[sub["_exp_iso"] >= datetime.now(ZoneInfo(IST_TIMEZONE)).strftime("%Y-%m-%d")].sort_values("_exp_iso")
            exp_matched = upcoming.head(1) if not upcoming.empty else sub.head(1)
        if exp_matched.empty:
            return None, fno_seg, ""

        picked = exp_matched.iloc[0]
        sec_id = str(int(float(picked[sec_col]))) if str(picked[sec_col]).replace(".", "", 1).isdigit() else str(picked[sec_col])
        trd_sym = str(picked[trd_col]) if trd_col else f"{index_key} {int(strike)} {opt_type}"
        return sec_id, fno_seg, trd_sym

    def place_option_order(
        self,
        security_id: str,
        exchange_segment: str,
        transaction_type: str,
        quantity: int,
        order_type: str = "MARKET",
        product_type: str = "INTRADAY",
        price: float = 0.0,
        correlation_id: str = "",
    ) -> Dict[str, Any]:
        """Place an F&O BUY/SELL order on DhanHQ v2 /v2/orders."""
        payload = {
            "dhanClientId": self.client_id,
            "correlationId": (correlation_id or f"tb-{int(datetime.now().timestamp())}")[:30],
            "transactionType": transaction_type.upper(),
            "exchangeSegment": exchange_segment,
            "productType": product_type.upper(),
            "orderType": order_type.upper(),
            "validity": "DAY",
            "securityId": str(security_id),
            "quantity": int(quantity),
            "disclosedQuantity": 0,
            "price": round(float(price), 2) if order_type.upper() == "LIMIT" else 0,
            "triggerPrice": 0,
            "afterMarketOrder": False,
        }
        try:
            resp = requests.post(
                f"{self.BASE_URL}/orders",
                json=payload,
                headers=self._headers(),
                timeout=self.timeout,
            )
            data = resp.json() if resp.text.strip().startswith("{") else {"raw": resp.text}
            if resp.status_code in (200, 201, 202) and data.get("orderId"):
                return {
                    "ok": True,
                    "order_id": str(data.get("orderId", "")),
                    "order_status": str(data.get("orderStatus", "TRANSIT")),
                    "error": "",
                    "raw": data,
                }
            err = data.get("errorMessage") or data.get("remarks") or data.get("message") or resp.text[:180]
            return {"ok": False, "order_id": "", "order_status": "REJECTED", "error": str(err), "raw": data}
        except Exception as exc:
            return {"ok": False, "order_id": "", "order_status": "ERROR", "error": str(exc), "raw": {}}

    def get_order_status(self, order_id: str) -> Dict[str, Any]:
        """Fetch live execution details (orderStatus, tradedPrice) for a Dhan orderId."""
        try:
            resp = requests.get(
                f"{self.BASE_URL}/orders/{order_id}",
                headers=self._headers(),
                timeout=self.timeout,
            )
            if resp.status_code != 200:
                return {"ok": False, "error": f"Status {resp.status_code}: {resp.text[:120]}"}
            data = resp.json() or {}
            return {
                "ok": True,
                "order_status": str(data.get("orderStatus") or ""),
                "traded_price": float(data.get("tradedPrice") or data.get("price") or 0.0),
                "filled_qty": int(data.get("filledQty") or 0),
                "raw": data,
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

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
                    "ce_chg": round(float((ce.get("last_price", 0.0) or 0.0) - (ce.get("previous_close_price", ce.get("last_price", 0.0)) or 0.0)), 2),
                    "ce_pchg": 0.0,
                    "pe_oi": int(pe.get("oi", 0) or 0),
                    "pe_chg_oi": int((pe.get("oi", 0) or 0) - (pe.get("previous_oi", 0) or 0)),
                    "pe_vol": int(pe.get("volume", 0) or 0),
                    "pe_iv": float(pe.get("implied_volatility", 0.0) or 0.0),
                    "pe_ltp": float(pe.get("last_price", 0.0) or 0.0),
                    "pe_chg": round(float((pe.get("last_price", 0.0) or 0.0) - (pe.get("previous_close_price", pe.get("last_price", 0.0)) or 0.0)), 2),
                    "pe_pchg": 0.0,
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
