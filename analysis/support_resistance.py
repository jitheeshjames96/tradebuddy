"""Key Support & Resistance engine: PDH/PDL/PDC, PWH/PWL, ORB, Floor Pivots, and Swing Clusters."""

from dataclasses import dataclass, field
from typing import List, Optional

import pandas as pd

from analysis.market_structure import SwingPoint


@dataclass
class SRLevel:
    """A key horizontal support or resistance price level."""

    name: str
    price: float
    kind: str  # "SUPPORT" | "RESISTANCE" | "PIVOT"
    category: str  # "SESSION" | "WEEKLY" | "ORB" | "FLOOR_PIVOT" | "SWING_CLUSTER"
    strength: int = 1


@dataclass
class SRAnalysis:
    """Structured support and resistance levels relative to current price."""

    spot: float
    levels: List[SRLevel] = field(default_factory=list)
    nearest_support: Optional[SRLevel] = None
    nearest_resistance: Optional[SRLevel] = None
    pdh: Optional[float] = None
    pdl: Optional[float] = None
    pdc: Optional[float] = None
    pwh: Optional[float] = None
    pwl: Optional[float] = None
    orh: Optional[float] = None
    orl: Optional[float] = None


def _cluster_swings(
    swings: List[SwingPoint],
    spot: float,
    tolerance_pct: float = 0.15,
    min_touches: int = 2,
) -> List[SRLevel]:
    """Group nearby swing highs/lows into multi-touch support/resistance zones."""
    if not swings:
        return []

    sorted_prices = sorted(s.price for s in swings)
    clusters: List[List[float]] = []

    for price in sorted_prices:
        if not clusters:
            clusters.append([price])
            continue
        cluster_mean = sum(clusters[-1]) / len(clusters[-1])
        if abs(price - cluster_mean) / max(cluster_mean, 1e-6) * 100 <= tolerance_pct:
            clusters[-1].append(price)
        else:
            clusters.append([price])

    levels: List[SRLevel] = []
    for idx, grp in enumerate(clusters):
        if len(grp) < min_touches:
            continue
        avg_price = round(sum(grp) / len(grp), 2)
        kind = "SUPPORT" if avg_price <= spot else "RESISTANCE"
        levels.append(
            SRLevel(
                name=f"Swing Cluster ({len(grp)}x)",
                price=avg_price,
                kind=kind,
                category="SWING_CLUSTER",
                strength=len(grp),
            )
        )
    return levels


def analyze_support_resistance(
    df: pd.DataFrame,
    swings: Optional[List[SwingPoint]] = None,
    daily_df: Optional[pd.DataFrame] = None,
    orb_minutes: int = 15,
) -> SRAnalysis:
    """Calculate key intraday & positional support/resistance levels."""
    if df.empty:
        return SRAnalysis(spot=0.0)

    spot = float(df["close"].iloc[-1])
    levels: List[SRLevel] = []

    # Use daily_df when provided (ideal for intraday charts so PDH/PWH are exact), else resample df
    ref_daily = daily_df if (daily_df is not None and len(daily_df) >= 2) else df.resample("1D").agg(
        {"open": "first", "high": "max", "low": "min", "close": "last"}
    ).dropna()

    pdh = pdl = pdc = pwh = pwl = orh = orl = None

    if len(ref_daily) >= 2:
        prev_day = ref_daily.iloc[-2]
        pdh = round(float(prev_day["high"]), 2)
        pdl = round(float(prev_day["low"]), 2)
        pdc = round(float(prev_day["close"]), 2)

        levels.extend(
            [
                SRLevel("PDH", pdh, "RESISTANCE" if pdh >= spot else "SUPPORT", "SESSION", strength=3),
                SRLevel("PDL", pdl, "SUPPORT" if pdl <= spot else "RESISTANCE", "SESSION", strength=3),
                SRLevel("PDC", pdc, "PIVOT", "SESSION", strength=2),
            ]
        )

        # Classic Floor Pivots from Previous Day
        pp = round((pdh + pdl + pdc) / 3.0, 2)
        r1 = round(2 * pp - pdl, 2)
        s1 = round(2 * pp - pdh, 2)
        r2 = round(pp + (pdh - pdl), 2)
        s2 = round(pp - (pdh - pdl), 2)
        levels.extend(
            [
                SRLevel("Pivot (PP)", pp, "SUPPORT" if pp <= spot else "RESISTANCE", "FLOOR_PIVOT", strength=2),
                SRLevel("R1", r1, "RESISTANCE" if r1 >= spot else "SUPPORT", "FLOOR_PIVOT", strength=2),
                SRLevel("S1", s1, "SUPPORT" if s1 <= spot else "RESISTANCE", "FLOOR_PIVOT", strength=2),
                SRLevel("R2", r2, "RESISTANCE" if r2 >= spot else "SUPPORT", "FLOOR_PIVOT", strength=1),
                SRLevel("S2", s2, "SUPPORT" if s2 <= spot else "RESISTANCE", "FLOOR_PIVOT", strength=1),
            ]
        )

    # Previous Week High / Low
    ref_weekly = ref_daily.resample("W-FRI").agg(
        {"high": "max", "low": "min"}
    ).dropna()
    if len(ref_weekly) >= 2:
        prev_week = ref_weekly.iloc[-2]
        pwh = round(float(prev_week["high"]), 2)
        pwl = round(float(prev_week["low"]), 2)
        levels.extend(
            [
                SRLevel("PWH", pwh, "RESISTANCE" if pwh >= spot else "SUPPORT", "WEEKLY", strength=3),
                SRLevel("PWL", pwl, "SUPPORT" if pwl <= spot else "RESISTANCE", "WEEKLY", strength=3),
            ]
        )

    # Opening Range High / Low (today's first orb_minutes from 09:15 IST)
    latest_date = df.index[-1].date()
    today_df = df[df.index.date == latest_date]
    if len(today_df) >= 2:
        open_ts = today_df.index[0]
        orb_slice = today_df[today_df.index <= open_ts + pd.Timedelta(minutes=orb_minutes)]
        if not orb_slice.empty:
            orh = round(float(orb_slice["high"].max()), 2)
            orl = round(float(orb_slice["low"].min()), 2)
            levels.extend(
                [
                    SRLevel("ORH", orh, "RESISTANCE" if orh >= spot else "SUPPORT", "ORB", strength=2),
                    SRLevel("ORL", orl, "SUPPORT" if orl <= spot else "RESISTANCE", "ORB", strength=2),
                ]
            )

    if swings:
        levels.extend(_cluster_swings(swings, spot=spot))

    levels.sort(key=lambda lv: lv.price)
    supports = [lv for lv in levels if lv.price < spot]
    resistances = [lv for lv in levels if lv.price > spot]

    return SRAnalysis(
        spot=spot,
        levels=levels,
        nearest_support=supports[-1] if supports else None,
        nearest_resistance=resistances[0] if resistances else None,
        pdh=pdh,
        pdl=pdl,
        pdc=pdc,
        pwh=pwh,
        pwl=pwl,
        orh=orh,
        orl=orl,
    )
