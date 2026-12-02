"""Deterministic, realistic synthetic data for offline testing & weekend analysis."""

from datetime import datetime, timedelta
from typing import Optional
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from config import INDICES, IST_TIMEZONE
from data.base import OHLCVResult, OptionChainData


def generate_demo_ohlcv(
    index_key: str,
    timeframe: str = "5m",
    bars: int = 180,
) -> OHLCVResult:
    """Generate realistic Indian index OHLCV bars with clear structure, FVG, OB, and volume."""
    cfg = INDICES[index_key]
    seed = sum(ord(c) for c in f"{index_key}-{timeframe}")
    rng = np.random.default_rng(seed)

    tf_minutes = {"1m": 1, "5m": 5, "15m": 15, "1h": 60, "1d": 1440}.get(timeframe, 5)
    ist = ZoneInfo(IST_TIMEZONE)
    now = datetime.now(ist).replace(second=0, microsecond=0)

    timestamps = []
    if timeframe == "1d":
        cur = now.replace(hour=9, minute=15)
        while len(timestamps) < bars:
            if cur.weekday() < 5:
                timestamps.append(cur)
            cur -= timedelta(days=1)
        timestamps.reverse()
    else:
        # Build Indian market session timestamps (09:15 - 15:30 IST)
        cur_date = now.date()
        while len(timestamps) < bars:
            if cur_date.weekday() < 5:
                session_start = datetime(
                    cur_date.year, cur_date.month, cur_date.day, 9, 15, tzinfo=ist
                )
                session_end = datetime(
                    cur_date.year, cur_date.month, cur_date.day, 15, 30, tzinfo=ist
                )
                day_bars = []
                t = session_start
                while t <= session_end and t <= now + timedelta(hours=6):
                    day_bars.append(t)
                    t += timedelta(minutes=tf_minutes)
                timestamps = day_bars + timestamps
            cur_date -= timedelta(days=1)
        timestamps = timestamps[-bars:]

    base = cfg.default_spot
    vol_scale = base * (0.0012 if timeframe == "5m" else 0.0022 if timeframe == "15m" else 0.004)

    # Create a structured price path: pullback -> sweep -> impulsive displacement -> consolidation
    t_idx = np.linspace(0, 1, len(timestamps))
    wave = (
        0.004 * np.sin(2.5 * np.pi * t_idx)
        - 0.003 * np.sin(6 * np.pi * t_idx)
        + 0.006 * np.maximum(0, t_idx - 0.55)
    )
    noise = rng.normal(0, 0.0008, len(timestamps)).cumsum() * 0.15
    closes = base * (1.0 + wave + noise)

    # Inject a crisp bullish displacement window around 70% into the series to create FVG + OB
    disp_start = int(len(timestamps) * 0.70)
    if disp_start + 5 < len(timestamps):
        closes[disp_start] -= vol_scale * 1.4  # Down candle (Order Block candidate)
        closes[disp_start + 1] += vol_scale * 2.6
        closes[disp_start + 2] += vol_scale * 3.1
        closes[disp_start + 3] += vol_scale * 2.2

    rows = []
    prev_close = closes[0]
    for i, ts in enumerate(timestamps):
        c = float(closes[i])
        o = float(prev_close + rng.normal(0, vol_scale * 0.15))
        if i == disp_start:
            o = c + vol_scale * 1.2
        elif i in (disp_start + 1, disp_start + 2):
            o = prev_close
        spread = abs(c - o)
        wick_up = abs(float(rng.normal(0, vol_scale * 0.45)))
        wick_dn = abs(float(rng.normal(0, vol_scale * 0.45)))
        if i in (disp_start + 1, disp_start + 2):
            wick_dn *= 0.2
            wick_up *= 0.25
        h = max(o, c) + wick_up
        l = min(o, c) - wick_dn
        vol = int(max(5000, rng.normal(120000, 35000) + spread / max(vol_scale, 1e-6) * 80000))
        rows.append(
            {
                "open": round(o, 2),
                "high": round(h, 2),
                "low": round(l, 2),
                "close": round(c, 2),
                "volume": vol,
            }
        )
        prev_close = c

    df = pd.DataFrame(rows, index=pd.DatetimeIndex(timestamps, name="timestamp"))
    return OHLCVResult(
        df=df,
        symbol=cfg.yahoo_symbol,
        timeframe=timeframe,
        source="demo",
        volume_source="synthetic",
        note="Synthetic demo data (offline/fallback mode)",
    )


def generate_demo_option_chain(
    index_key: str,
    spot_price: Optional[float] = None,
    expiry: Optional[str] = None,
) -> OptionChainData:
    """Generate a realistic Indian index option chain with Call/Put OI walls and PCR."""
    cfg = INDICES[index_key]
    spot = spot_price or cfg.default_spot
    step = cfg.strike_step
    atm = round(spot / step) * step

    seed = sum(ord(c) for c in index_key) + int(atm)
    rng = np.random.default_rng(seed)

    # Next Thursday / Tuesday style upcoming expiries
    now = datetime.now(ZoneInfo(IST_TIMEZONE))
    expiries = [
        (now + timedelta(days=d)).strftime("%d-%b-%Y")
        for d in (2, 9, 16, 23)
    ]
    selected_expiry = expiry or expiries[0]

    strikes = [atm + i * step for i in range(-15, 16)]
    rows = []
    for strike in strikes:
        dist = (strike - spot) / step
        # Calls heavier above spot (resistance), Puts heavier below spot (support)
        ce_base = max(40_000, 1_800_000 * np.exp(-0.04 * (dist - 2.5) ** 2))
        pe_base = max(40_000, 2_150_000 * np.exp(-0.04 * (dist + 2.0) ** 2))

        # Add prominent round-number walls at +4/+6 steps and -4/-5 steps
        if strike % (step * 5) == 0:
            ce_base *= 1.45 if strike >= atm else 1.05
            pe_base *= 1.55 if strike <= atm else 1.05

        ce_oi = int(ce_base * rng.uniform(0.85, 1.15))
        pe_oi = int(pe_base * rng.uniform(0.85, 1.15))
        ce_chg = int(ce_oi * rng.uniform(-0.08, 0.25) * (1.2 if dist > 0 else 0.5))
        pe_chg = int(pe_oi * rng.uniform(-0.05, 0.32) * (1.3 if dist <= 0 else 0.4))

        ce_vol = int(ce_oi * rng.uniform(0.8, 2.4))
        pe_vol = int(pe_oi * rng.uniform(0.9, 2.7))

        iv_base = 13.5 + 0.35 * abs(dist)
        ce_iv = round(iv_base + rng.uniform(-0.4, 0.6), 2)
        pe_iv = round(iv_base + 0.6 + rng.uniform(-0.4, 0.6), 2)

        intrinsic_ce = max(0.0, spot - strike)
        intrinsic_pe = max(0.0, strike - spot)
        time_val = max(2.5, step * 2.2 * np.exp(-0.18 * abs(dist)))
        ce_ltp = round(intrinsic_ce + time_val, 2)
        pe_ltp = round(intrinsic_pe + time_val * 1.03, 2)

        rows.append(
            {
                "strike": float(strike),
                "ce_oi": ce_oi,
                "ce_chg_oi": ce_chg,
                "ce_vol": ce_vol,
                "ce_iv": ce_iv,
                "ce_ltp": ce_ltp,
                "ce_chg": round(float(rng.normal(0, ce_ltp * 0.04)), 2),
                "ce_pchg": round(float(rng.normal(0, 4.0)), 2),
                "pe_oi": pe_oi,
                "pe_chg_oi": pe_chg,
                "pe_vol": pe_vol,
                "pe_iv": pe_iv,
                "pe_ltp": pe_ltp,
                "pe_chg": round(float(rng.normal(0, pe_ltp * 0.04)), 2),
                "pe_pchg": round(float(rng.normal(0, 4.0)), 2),
            }
        )

    chain = pd.DataFrame(rows)
    return OptionChainData(
        symbol=cfg.key,
        spot_price=round(float(spot), 2),
        expiry=selected_expiry,
        available_expiries=expiries,
        chain=chain,
        source="demo",
        note="Synthetic demo option chain (enable Live mode during NSE connectivity)",
    )
