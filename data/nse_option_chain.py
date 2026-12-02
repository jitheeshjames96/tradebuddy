"""NSE India public Option Chain provider (v3 API) with cookie-session handling and fallback."""

from typing import List, Optional

import pandas as pd
import requests

from config import INDICES
from data.base import OptionChainData, OptionChainProvider
from data.demo_data import generate_demo_option_chain


class NSEOptionChainProvider(OptionChainProvider):
    """Fetches NSE index option chains via nseindia.in v3 API."""

    BASE_URL = "https://www.nseindia.in"
    CONTRACT_INFO_URL = "https://www.nseindia.in/api/option-chain-contract-info?symbol={symbol}"
    CHAIN_V3_URL = "https://www.nseindia.in/api/option-chain-v3?type=Indices&symbol={symbol}&expiry={expiry}"

    HEADERS = {
        "User-Agent": (
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
        ),
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": "https://www.nseindia.in/option-chain",
    }

    def __init__(self, allow_demo_fallback: bool = True, timeout: int = 10) -> None:
        self.allow_demo_fallback = allow_demo_fallback
        self.timeout = timeout
        self._session: Optional[requests.Session] = None

    def _get_session(self) -> requests.Session:
        if self._session is None:
            session = requests.Session()
            session.headers.update(self.HEADERS)
            # Warm up NSE cookies directly from option-chain page
            session.get(f"{self.BASE_URL}/option-chain", timeout=self.timeout)
            self._session = session
        return self._session

    def _fetch_json(self, url: str) -> dict:
        session = self._get_session()
        resp = session.get(url, timeout=self.timeout)
        if resp.status_code in (401, 403):
            self._session = None
            session = self._get_session()
            resp = session.get(url, timeout=self.timeout)
        resp.raise_for_status()
        return resp.json()

    def fetch_option_chain(
        self,
        index_key: str,
        expiry: Optional[str] = None,
        spot_override: Optional[float] = None,
    ) -> OptionChainData:
        cfg = INDICES[index_key]
        if not cfg.nse_oc_symbol:
            if self.allow_demo_fallback:
                demo = generate_demo_option_chain(index_key, spot_price=spot_override, expiry=expiry)
                demo.note = (
                    f"{cfg.display_name} trades on {cfg.exchange}; NSE Option Chain API does not list it. "
                    "Showing modeled/demo chain (connect Dhan/Kite broker adapter for live BSE chain)."
                )
                return demo
            raise ValueError(f"NSE Option Chain not available for {index_key}")

        try:
            contract_info = self._fetch_json(
                self.CONTRACT_INFO_URL.format(symbol=cfg.nse_oc_symbol)
            )
            expiries: List[str] = contract_info.get("expiryDates", [])
            if not expiries:
                raise ValueError("NSE contract-info returned no expiryDates")

            selected_expiry = expiry if expiry in expiries else expiries[0]
            payload = self._fetch_json(
                self.CHAIN_V3_URL.format(symbol=cfg.nse_oc_symbol, expiry=selected_expiry)
            )
            return self._parse_nse_payload(
                index_key=index_key,
                payload=payload,
                expiry=selected_expiry,
                fallback_expiries=expiries,
            )
        except Exception as exc:
            if self.allow_demo_fallback:
                demo = generate_demo_option_chain(index_key, spot_price=spot_override, expiry=expiry)
                demo.note = f"NSE Option Chain live fetch failed ({exc}); showing demo chain."
                return demo
            raise

    def _parse_nse_payload(
        self,
        index_key: str,
        payload: dict,
        expiry: Optional[str],
        fallback_expiries: Optional[List[str]] = None,
    ) -> OptionChainData:
        records = payload.get("records", {})
        expiries = records.get("expiryDates") or fallback_expiries or []
        if not expiries:
            raise ValueError("NSE payload returned no expiryDates")

        selected_expiry = expiry if expiry in expiries else expiries[0]
        spot_price = float(records.get("underlyingValue") or INDICES[index_key].default_spot)

        rows = []
        for item in records.get("data", []):
            # v3 uses 'expiryDates' per row; v1 used 'expiryDate'
            row_exp = item.get("expiryDates") or item.get("expiryDate")
            if row_exp and row_exp != selected_expiry:
                continue
            strike = float(item.get("strikePrice", 0))
            ce = item.get("CE", {}) or {}
            pe = item.get("PE", {}) or {}
            rows.append(
                {
                    "strike": strike,
                    "ce_oi": int(ce.get("openInterest", 0) or 0),
                    "ce_chg_oi": int(ce.get("changeinOpenInterest", 0) or 0),
                    "ce_vol": int(ce.get("totalTradedVolume", 0) or 0),
                    "ce_iv": float(ce.get("impliedVolatility", 0.0) or 0.0),
                    "ce_ltp": float(ce.get("lastPrice", 0.0) or 0.0),
                    "ce_chg": round(float(ce.get("change", 0.0) or 0.0), 2),
                    "ce_pchg": round(float(ce.get("pChange", 0.0) or 0.0), 2),
                    "pe_oi": int(pe.get("openInterest", 0) or 0),
                    "pe_chg_oi": int(pe.get("changeinOpenInterest", 0) or 0),
                    "pe_vol": int(pe.get("totalTradedVolume", 0) or 0),
                    "pe_iv": float(pe.get("impliedVolatility", 0.0) or 0.0),
                    "pe_ltp": float(pe.get("lastPrice", 0.0) or 0.0),
                    "pe_chg": round(float(pe.get("change", 0.0) or 0.0), 2),
                    "pe_pchg": round(float(pe.get("pChange", 0.0) or 0.0), 2),
                }
            )

        chain = pd.DataFrame(rows).sort_values("strike").reset_index(drop=True)
        if chain.empty:
            raise ValueError(f"No option chain rows for expiry {selected_expiry}")

        return OptionChainData(
            symbol=index_key,
            spot_price=spot_price,
            expiry=selected_expiry,
            available_expiries=expiries,
            chain=chain,
            source="nse_live",
        )
