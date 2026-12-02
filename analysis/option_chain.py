"""Option Chain analytics: PCR, Near-ATM PCR, OI Walls, Change in OI, Max Pain, and IV Skew."""

from dataclasses import dataclass, field
from typing import List, Optional, Tuple

import numpy as np
import pandas as pd

from config import INDICES
from data.base import OptionChainData


@dataclass
class OptionChainMetrics:
    """Derived option chain metrics for Indian index options trading."""

    spot_price: float
    atm_strike: float
    expiry: str
    total_ce_oi: int
    total_pe_oi: int
    total_ce_chg_oi: int
    total_pe_chg_oi: int
    pcr_oi: float
    pcr_chg_oi: Optional[float]
    pcr_volume: float
    near_atm_pcr_oi: float
    max_pain: float
    atm_straddle_price: float
    ce_iv_atm: float
    pe_iv_atm: float
    iv_skew: float  # pe_iv_atm - ce_iv_atm
    call_oi_walls: List[Tuple[float, int]] = field(default_factory=list)  # Top Resistance strikes
    put_oi_walls: List[Tuple[float, int]] = field(default_factory=list)   # Top Support strikes
    top_ce_chg_strike: Optional[Tuple[float, int]] = None
    top_pe_chg_strike: Optional[Tuple[float, int]] = None
    oi_sentiment: str = "NEUTRAL"  # "BULLISH" | "BEARISH" | "NEUTRAL" | "OVERBOUGHT_BULL" | "OVERSOLD_BEAR"
    sentiment_note: str = ""


def compute_max_pain(chain: pd.DataFrame) -> float:
    """Compute Max Pain strike where total option writer payout at expiry is minimized."""
    if chain.empty:
        return 0.0

    strikes = chain["strike"].to_numpy(dtype=float)
    ce_oi = chain["ce_oi"].to_numpy(dtype=float)
    pe_oi = chain["pe_oi"].to_numpy(dtype=float)

    # Payout matrix across candidate settlement strikes
    diff = strikes[:, None] - strikes[None, :]
    call_payout = np.maximum(diff, 0.0) @ ce_oi
    put_payout = np.maximum(-diff, 0.0) @ pe_oi
    total_payout = call_payout + put_payout

    best_idx = int(np.argmin(total_payout))
    return float(strikes[best_idx])


def analyze_option_chain(
    oc: OptionChainData,
    near_atm_steps: int = 5,
) -> OptionChainMetrics:
    """Compute PCR, Max Pain, OI Walls, IV Skew, and intraday OI buildup sentiment."""
    df = oc.chain.copy()
    if df.empty:
        raise ValueError("Cannot analyze an empty option chain.")

    cfg = INDICES.get(oc.symbol)
    step = cfg.strike_step if cfg else 50
    spot = float(oc.spot_price)
    atm_idx = int((df["strike"] - spot).abs().idxmin())
    atm_strike = float(df.loc[atm_idx, "strike"])

    total_ce_oi = int(df["ce_oi"].sum())
    total_pe_oi = int(df["pe_oi"].sum())
    total_ce_chg = int(df["ce_chg_oi"].sum())
    total_pe_chg = int(df["pe_chg_oi"].sum())
    total_ce_vol = int(df["ce_vol"].sum())
    total_pe_vol = int(df["pe_vol"].sum())

    pcr_oi = round(total_pe_oi / total_ce_oi, 2) if total_ce_oi > 0 else 0.0
    pcr_vol = round(total_pe_vol / total_ce_vol, 2) if total_ce_vol > 0 else 0.0
    pcr_chg_oi: Optional[float] = None
    if total_ce_chg > 0:
        pcr_chg_oi = round(total_pe_chg / total_ce_chg, 2)

    # Near-ATM PCR (± near_atm_steps strikes) is sharper for intraday direction
    near_df = df[(df["strike"] >= atm_strike - near_atm_steps * step) & (df["strike"] <= atm_strike + near_atm_steps * step)]
    near_ce = int(near_df["ce_oi"].sum())
    near_pe = int(near_df["pe_oi"].sum())
    near_atm_pcr = round(near_pe / near_ce, 2) if near_ce > 0 else pcr_oi

    max_pain = compute_max_pain(df)

    atm_row = df.loc[atm_idx]
    atm_straddle = round(float(atm_row["ce_ltp"] + atm_row["pe_ltp"]), 2)
    ce_iv_atm = round(float(atm_row["ce_iv"]), 2)
    pe_iv_atm = round(float(atm_row["pe_iv"]), 2)
    iv_skew = round(pe_iv_atm - ce_iv_atm, 2)

    # Top 3 Call OI Walls (at or above ATM-1 step) and Put OI Walls (at or below ATM+1 step)
    call_candidates = df[df["strike"] >= atm_strike - step].nlargest(3, "ce_oi")
    put_candidates = df[df["strike"] <= atm_strike + step].nlargest(3, "pe_oi")
    call_walls = [(float(r["strike"]), int(r["ce_oi"])) for _, r in call_candidates.iterrows()]
    put_walls = [(float(r["strike"]), int(r["pe_oi"])) for _, r in put_candidates.iterrows()]

    top_ce_chg_row = df.loc[df["ce_chg_oi"].idxmax()]
    top_pe_chg_row = df.loc[df["pe_chg_oi"].idxmax()]
    top_ce_chg = (float(top_ce_chg_row["strike"]), int(top_ce_chg_row["ce_chg_oi"]))
    top_pe_chg = (float(top_pe_chg_row["strike"]), int(top_pe_chg_row["pe_chg_oi"]))

    # Interpret PCR + Change-in-OI sentiment
    if pcr_oi >= 1.6:
        sentiment = "OVERBOUGHT_BULL"
        note = f"PCR {pcr_oi:.2f} is elevated (>1.60): strong put base, watch for mean-reversion if call writing emerges."
    elif pcr_oi <= 0.65:
        sentiment = "OVERSOLD_BEAR"
        note = f"PCR {pcr_oi:.2f} is depressed (<0.65): heavy call writing, watch for short-covering bounce near support."
    elif near_atm_pcr >= 1.15 and total_pe_chg > total_ce_chg:
        sentiment = "BULLISH"
        note = f"Bullish OI flow: Put writing dominates (Near-ATM PCR {near_atm_pcr:.2f}, PE Chg OI {total_pe_chg:+,} vs CE {total_ce_chg:+,})."
    elif near_atm_pcr <= 0.85 and total_ce_chg > total_pe_chg:
        sentiment = "BEARISH"
        note = f"Bearish OI flow: Call writing dominates (Near-ATM PCR {near_atm_pcr:.2f}, CE Chg OI {total_ce_chg:+,} vs PE {total_pe_chg:+,})."
    else:
        sentiment = "NEUTRAL"
        note = f"Balanced OI positioning (PCR {pcr_oi:.2f}, Near-ATM PCR {near_atm_pcr:.2f})."

    return OptionChainMetrics(
        spot_price=spot,
        atm_strike=atm_strike,
        expiry=oc.expiry,
        total_ce_oi=total_ce_oi,
        total_pe_oi=total_pe_oi,
        total_ce_chg_oi=total_ce_chg,
        total_pe_chg_oi=total_pe_chg,
        pcr_oi=pcr_oi,
        pcr_chg_oi=pcr_chg_oi,
        pcr_volume=pcr_vol,
        near_atm_pcr_oi=near_atm_pcr,
        max_pain=max_pain,
        atm_straddle_price=atm_straddle,
        ce_iv_atm=ce_iv_atm,
        pe_iv_atm=pe_iv_atm,
        iv_skew=iv_skew,
        call_oi_walls=call_walls,
        put_oi_walls=put_walls,
        top_ce_chg_strike=top_ce_chg,
        top_pe_chg_strike=top_pe_chg,
        oi_sentiment=sentiment,
        sentiment_note=note,
    )
