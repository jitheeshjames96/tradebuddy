"""Market Structure engine: Swing High/Low, BOS, CHoCH, Equal Highs/Lows, and Liquidity Sweeps."""

from dataclasses import dataclass, field
from typing import List, Optional

import pandas as pd


@dataclass
class SwingPoint:
    """Detected fractal swing high or swing low."""

    index: int
    timestamp: pd.Timestamp
    price: float
    kind: str  # "HIGH" | "LOW"
    label: str = ""  # HH, HL, LH, LL


@dataclass
class StructureEvent:
    """Break of Structure (BOS) or Change of Character (CHoCH)."""

    index: int
    timestamp: pd.Timestamp
    event_type: str  # "BOS" | "CHoCH"
    direction: str  # "BULLISH" | "BEARISH"
    broken_level: float
    broken_timestamp: pd.Timestamp
    close_price: float


@dataclass
class LiquidityLevel:
    """Equal Highs (EQH), Equal Lows (EQL), or Liquidity Sweep event."""

    kind: str  # "EQH" | "EQL" | "BSL_SWEEP" | "SSL_SWEEP"
    price: float
    timestamp: pd.Timestamp
    reference_timestamp: Optional[pd.Timestamp] = None
    note: str = ""


@dataclass
class MarketStructureResult:
    """Complete market structure output for charting and confluence scoring."""

    trend: str  # "BULLISH" | "BEARISH" | "NEUTRAL"
    swings: List[SwingPoint] = field(default_factory=list)
    events: List[StructureEvent] = field(default_factory=list)
    liquidity: List[LiquidityLevel] = field(default_factory=list)
    last_swing_high: Optional[SwingPoint] = None
    last_swing_low: Optional[SwingPoint] = None
    last_event: Optional[StructureEvent] = None


def detect_swings(df: pd.DataFrame, left: int = 3, right: int = 3) -> List[SwingPoint]:
    """Identify pivot swing highs and swing lows using symmetric/asymmetric lookback."""
    if len(df) < left + right + 1:
        return []

    highs = df["high"].to_numpy()
    lows = df["low"].to_numpy()
    timestamps = df.index
    swings: List[SwingPoint] = []

    for i in range(left, len(df) - right):
        window_h = highs[i - left : i + right + 1]
        window_l = lows[i - left : i + right + 1]

        is_swing_high = highs[i] == window_h.max() and (highs[i] > highs[i - left : i]).all()
        is_swing_low = lows[i] == window_l.min() and (lows[i] < lows[i - left : i]).all()

        if is_swing_high:
            swings.append(
                SwingPoint(index=i, timestamp=timestamps[i], price=float(highs[i]), kind="HIGH")
            )
        if is_swing_low:
            swings.append(
                SwingPoint(index=i, timestamp=timestamps[i], price=float(lows[i]), kind="LOW")
            )

    swings.sort(key=lambda s: (s.index, 0 if s.kind == "LOW" else 1))

    # Label HH / HL / LH / LL sequentially
    prev_high: Optional[float] = None
    prev_low: Optional[float] = None
    for s in swings:
        if s.kind == "HIGH":
            if prev_high is None:
                s.label = "SH"
            else:
                s.label = "HH" if s.price > prev_high else "LH"
            prev_high = s.price
        else:
            if prev_low is None:
                s.label = "SL"
            else:
                s.label = "HL" if s.price > prev_low else "LL"
            prev_low = s.price

    return swings


def analyze_market_structure(
    df: pd.DataFrame,
    left: int = 3,
    right: int = 3,
    eq_tolerance_pct: float = 0.08,
) -> MarketStructureResult:
    """Compute trend bias, BOS/CHoCH, EQH/EQL, and wick liquidity sweeps."""
    if df.empty or len(df) < left + right + 2:
        return MarketStructureResult(trend="NEUTRAL")

    swings = detect_swings(df, left=left, right=right)
    events: List[StructureEvent] = []
    liquidity: List[LiquidityLevel] = []

    trend = "NEUTRAL"
    active_high: Optional[SwingPoint] = None
    active_low: Optional[SwingPoint] = None
    broken_high_idx = set()
    broken_low_idx = set()

    # Map confirmed swing points to the bar index where they become confirmed (i + right)
    confirm_map = {}
    for s in swings:
        confirm_bar = min(s.index + right, len(df) - 1)
        confirm_map.setdefault(confirm_bar, []).append(s)

    highs_arr = df["high"].to_numpy()
    lows_arr = df["low"].to_numpy()
    closes_arr = df["close"].to_numpy()
    timestamps = df.index

    for i in range(len(df)):
        for s in confirm_map.get(i, []):
            if s.kind == "HIGH":
                active_high = s
            else:
                active_low = s

        c = float(closes_arr[i])
        h = float(highs_arr[i])
        l = float(lows_arr[i])

        # Bullish break / sweep on active swing high
        if active_high is not None and active_high.index not in broken_high_idx:
            if c > active_high.price:
                event_type = "CHoCH" if trend == "BEARISH" else "BOS"
                events.append(
                    StructureEvent(
                        index=i,
                        timestamp=timestamps[i],
                        event_type=event_type,
                        direction="BULLISH",
                        broken_level=active_high.price,
                        broken_timestamp=active_high.timestamp,
                        close_price=c,
                    )
                )
                trend = "BULLISH"
                broken_high_idx.add(active_high.index)
            elif h > active_high.price >= c:
                liquidity.append(
                    LiquidityLevel(
                        kind="BSL_SWEEP",
                        price=active_high.price,
                        timestamp=timestamps[i],
                        reference_timestamp=active_high.timestamp,
                        note=f"Buy-side liquidity sweep above {active_high.price:.2f}",
                    )
                )
                broken_high_idx.add(active_high.index)

        # Bearish break / sweep on active swing low
        if active_low is not None and active_low.index not in broken_low_idx:
            if c < active_low.price:
                event_type = "CHoCH" if trend == "BULLISH" else "BOS"
                events.append(
                    StructureEvent(
                        index=i,
                        timestamp=timestamps[i],
                        event_type=event_type,
                        direction="BEARISH",
                        broken_level=active_low.price,
                        broken_timestamp=active_low.timestamp,
                        close_price=c,
                    )
                )
                trend = "BEARISH"
                broken_low_idx.add(active_low.index)
            elif l < active_low.price <= c:
                liquidity.append(
                    LiquidityLevel(
                        kind="SSL_SWEEP",
                        price=active_low.price,
                        timestamp=timestamps[i],
                        reference_timestamp=active_low.timestamp,
                        note=f"Sell-side liquidity sweep below {active_low.price:.2f}",
                    )
                )
                broken_low_idx.add(active_low.index)

    # Detect Equal Highs (EQH) & Equal Lows (EQL) across recent swings
    swing_highs = [s for s in swings if s.kind == "HIGH"][-8:]
    swing_lows = [s for s in swings if s.kind == "LOW"][-8:]

    for idx_a in range(len(swing_highs)):
        for idx_b in range(idx_a + 1, len(swing_highs)):
            a, b = swing_highs[idx_a], swing_highs[idx_b]
            if abs(b.price - a.price) / max(a.price, 1e-6) * 100 <= eq_tolerance_pct:
                liquidity.append(
                    LiquidityLevel(
                        kind="EQH",
                        price=round((a.price + b.price) / 2, 2),
                        timestamp=b.timestamp,
                        reference_timestamp=a.timestamp,
                        note=f"Equal Highs liquidity pool ~{(a.price + b.price) / 2:.2f}",
                    )
                )
                break

    for idx_a in range(len(swing_lows)):
        for idx_b in range(idx_a + 1, len(swing_lows)):
            a, b = swing_lows[idx_a], swing_lows[idx_b]
            if abs(b.price - a.price) / max(a.price, 1e-6) * 100 <= eq_tolerance_pct:
                liquidity.append(
                    LiquidityLevel(
                        kind="EQL",
                        price=round((a.price + b.price) / 2, 2),
                        timestamp=b.timestamp,
                        reference_timestamp=a.timestamp,
                        note=f"Equal Lows liquidity pool ~{(a.price + b.price) / 2:.2f}",
                    )
                )
                break

    return MarketStructureResult(
        trend=trend,
        swings=swings,
        events=events,
        liquidity=liquidity,
        last_swing_high=swing_highs[-1] if swing_highs else None,
        last_swing_low=swing_lows[-1] if swing_lows else None,
        last_event=events[-1] if events else None,
    )
