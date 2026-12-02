"""Best-moving constituent stocks scanner (NSE official live first, yfinance/demo fallback)."""

from dataclasses import dataclass, field
from typing import Dict, List, Optional

import numpy as np
import pandas as pd
import yfinance as yf

from config import INDEX_CONSTITUENTS
from data.nse_market_data import (
    NSEMarketClient,
    NSEMarketOverview,
    parse_variation_rows,
)


@dataclass
class MoversResult:
    """Top bullish & bearish constituent movers plus official advance-decline breadth."""

    index_key: str
    advancing: int
    declining: int
    breadth_summary: str
    bullish_movers: pd.DataFrame = field(default_factory=pd.DataFrame)
    bearish_movers: pd.DataFrame = field(default_factory=pd.DataFrame)
    all_movers: pd.DataFrame = field(default_factory=pd.DataFrame)
    source: str = "nse_live"


def _format_breadth(adv: int, dec: int) -> str:
    if adv >= dec * 1.5 and adv > 0:
        return f"{adv} Advancing / {dec} Declining — Broad Bullish Breadth"
    if dec >= adv * 1.5 and dec > 0:
        return f"{adv} Advancing / {dec} Declining — Broad Bearish Breadth"
    return f"{adv} Advancing / {dec} Declining — Mixed / Sector Rotation"


def _compute_stock_row(symbol: str, df: pd.DataFrame) -> Dict:
    """Compute % change, intraday range position, volume surge, and momentum score."""
    df = df.dropna(subset=["Close"]).copy()
    if len(df) < 2:
        return {}

    last_close = float(df["Close"].iloc[-1])
    prev_close = float(df["Close"].iloc[-2])
    pct_chg = ((last_close - prev_close) / prev_close) * 100.0 if prev_close > 0 else 0.0

    day_high = float(df["High"].iloc[-1])
    day_low = float(df["Low"].iloc[-1])
    range_pos = ((last_close - day_low) / (day_high - day_low) * 100.0) if day_high > day_low else 50.0

    vols = df["Volume"].astype(float)
    avg_vol = float(vols.iloc[:-1].tail(10).mean()) if len(vols) > 2 else float(vols.mean())
    vol_ratio = (float(vols.iloc[-1]) / avg_vol) if avg_vol > 0 else 1.0

    score = pct_chg * (1.0 + min(vol_ratio, 3.0) * 0.25)
    direction = "BULLISH" if pct_chg > 0.1 else "BEARISH" if pct_chg < -0.1 else "FLAT"

    return {
        "Stock": symbol.replace(".NS", ""),
        "LTP": round(last_close, 2),
        "Chg %": round(pct_chg, 2),
        "Day Range %": round(range_pos, 1),
        "Vol Ratio": round(vol_ratio, 2),
        "Trend": direction,
        "Rank Score": round(score, 2),
    }


def _demo_movers(index_key: str) -> MoversResult:
    symbols = INDEX_CONSTITUENTS.get(index_key, INDEX_CONSTITUENTS["NIFTY"])
    rng = np.random.default_rng(sum(ord(c) for c in index_key))
    rows = []
    for sym in symbols:
        ltp = round(float(rng.uniform(450, 3800)), 2)
        chg = round(float(rng.normal(0.0, 1.4)), 2)
        vol_r = round(float(rng.uniform(0.7, 2.3)), 2)
        rows.append(
            {
                "Stock": sym.replace(".NS", ""),
                "LTP": ltp,
                "Chg %": chg,
                "Day Range %": round(float(np.clip(50 + chg * 15, 5, 95)), 1),
                "Vol Ratio": vol_r,
                "Trend": "BULLISH" if chg > 0.1 else "BEARISH" if chg < -0.1 else "FLAT",
                "Rank Score": round(chg * (1 + vol_r * 0.25), 2),
            }
        )
    return _package_movers(index_key, rows, source="demo")


def _package_movers(index_key: str, rows: List[Dict], source: str) -> MoversResult:
    if not rows:
        return MoversResult(index_key, 0, 0, "No constituent data", source=source)

    all_df = pd.DataFrame(rows).sort_values("Chg %", ascending=False).reset_index(drop=True)
    adv = int((all_df["Chg %"] > 0).sum())
    dec = int((all_df["Chg %"] < 0).sum())

    bull_df = (
        all_df[all_df["Chg %"] > 0]
        .sort_values("Rank Score", ascending=False)
        .head(5)
        .reset_index(drop=True)
    )
    bear_df = (
        all_df[all_df["Chg %"] < 0]
        .sort_values("Rank Score", ascending=True)
        .head(5)
        .reset_index(drop=True)
    )

    return MoversResult(
        index_key=index_key,
        advancing=adv,
        declining=dec,
        breadth_summary=_format_breadth(adv, dec),
        bullish_movers=bull_df,
        bearish_movers=bear_df,
        all_movers=all_df,
        source=source,
    )


def _fetch_nse_movers(
    index_key: str,
    client: Optional[NSEMarketClient] = None,
    overview: Optional[NSEMarketOverview] = None,
) -> Optional[MoversResult]:
    """Use official NSE allIndices breadth + live-analysis-variations gainers/losers."""
    if index_key == "SENSEX":
        return None  # BSE index

    cli = client or NSEMarketClient()
    ov = overview or cli.fetch_market_overview()
    snap = ov.indices.get(index_key)
    adv = snap.advances if snap else 0
    dec = snap.declines if snap else 0

    gainers_json = cli.fetch_variations("gainers")
    losers_json = cli.fetch_variations("loosers")

    if index_key in ("NIFTY", "BANKNIFTY"):
        g_items = gainers_json.get(index_key, {}).get("data", [])
        l_items = losers_json.get(index_key, {}).get("data", [])
    else:
        constituents = {s.replace(".NS", "") for s in INDEX_CONSTITUENTS.get(index_key, [])}
        g_pool = gainers_json.get("FOSec", {}).get("data", []) + gainers_json.get("allSec", {}).get("data", [])
        l_pool = losers_json.get("FOSec", {}).get("data", []) + losers_json.get("allSec", {}).get("data", [])
        seen_g, g_items = set(), []
        for it in g_pool:
            sym = it.get("symbol")
            if sym in constituents and sym not in seen_g:
                seen_g.add(sym)
                g_items.append(it)
        seen_l, l_items = set(), []
        for it in l_pool:
            sym = it.get("symbol")
            if sym in constituents and sym not in seen_l:
                seen_l.add(sym)
                l_items.append(it)

    bull_df = parse_variation_rows(g_items).head(5)
    bear_df = parse_variation_rows(l_items).head(5)

    # Supplement from yfinance if NSE variations returned empty for FINNIFTY/MIDCPNIFTY constituents
    if bull_df.empty and bear_df.empty:
        return None

    return MoversResult(
        index_key=index_key,
        advancing=adv,
        declining=dec,
        breadth_summary=_format_breadth(adv, dec),
        bullish_movers=bull_df,
        bearish_movers=bear_df,
        all_movers=pd.concat([bull_df, bear_df], ignore_index=True),
        source="nse_live",
    )


def fetch_index_movers(index_key: str, demo_mode: bool = False) -> MoversResult:
    """Fetch top bullish and bearish moving stocks (NSE live first, yfinance/demo fallback)."""
    if demo_mode:
        return _demo_movers(index_key)

    try:
        nse_res = _fetch_nse_movers(index_key)
        if nse_res is not None:
            return nse_res
    except Exception:
        pass

    symbols = INDEX_CONSTITUENTS.get(index_key, INDEX_CONSTITUENTS["NIFTY"])
    try:
        raw = yf.download(
            tickers=symbols,
            period="1mo",
            interval="1d",
            group_by="ticker",
            progress=False,
            threads=True,
            auto_adjust=False,
        )
        if raw is None or raw.empty:
            return _demo_movers(index_key)

        rows = []
        for sym in symbols:
            if isinstance(raw.columns, pd.MultiIndex):
                if sym not in raw.columns.get_level_values(0):
                    continue
                sub = raw[sym]
            else:
                sub = raw
            row = _compute_stock_row(sym, sub)
            if row:
                rows.append(row)

        if not rows:
            return _demo_movers(index_key)
        return _package_movers(index_key, rows, source="yfinance")
    except Exception:
        return _demo_movers(index_key)
