"""ICT / Smart Money Concepts engine: Fair Value Gaps (FVG/IFVG), Order Blocks (OB), and Breaker Blocks (BB)."""

from dataclasses import dataclass, field
from typing import List, Optional, Set

import numpy as np
import pandas as pd

from analysis.market_structure import StructureEvent


@dataclass
class FairValueGap:
    """3-candle Fair Value Gap (FVG) with mitigation & inversion tracking."""

    direction: str  # "BULLISH" | "BEARISH"
    created_index: int
    timestamp: pd.Timestamp
    bottom: float
    top: float
    ce: float  # Consequent Encroachment (50% midpoint)
    status: str = "UNMITIGATED"  # "UNMITIGATED" | "PARTIAL" | "FILLED" | "INVERTED"
    mitigated_timestamp: Optional[pd.Timestamp] = None


@dataclass
class OrderBlock:
    """Institutional Order Block (last opposite candle before impulsive displacement / BOS)."""

    direction: str  # "BULLISH" | "BEARISH"
    created_index: int
    timestamp: pd.Timestamp
    bottom: float
    top: float
    midpoint: float
    status: str = "FRESH"  # "FRESH" | "TESTED" | "BROKEN"
    broken_index: Optional[int] = None
    broken_timestamp: Optional[pd.Timestamp] = None
    reason: str = ""


@dataclass
class BreakerBlock:
    """Failed Order Block that flips polarity into a Breaker Block."""

    direction: str  # "BULLISH" (broken bearish OB -> support) | "BEARISH" (broken bullish OB -> resistance)
    origin_index: int
    timestamp: pd.Timestamp
    broken_index: int
    broken_timestamp: pd.Timestamp
    bottom: float
    top: float
    midpoint: float
    status: str = "ACTIVE"  # "ACTIVE" | "TESTED" | "INVALIDATED"


@dataclass
class SMCAnalysis:
    """Combined ICT/SMC zones for charting and trade confluence."""

    fvgs: List[FairValueGap] = field(default_factory=list)
    order_blocks: List[OrderBlock] = field(default_factory=list)
    breaker_blocks: List[BreakerBlock] = field(default_factory=list)

    @property
    def active_fvgs(self) -> List[FairValueGap]:
        return [f for f in self.fvgs if f.status in ("UNMITIGATED", "PARTIAL")]

    @property
    def inverted_fvgs(self) -> List[FairValueGap]:
        return [f for f in self.fvgs if f.status == "INVERTED"]

    @property
    def active_order_blocks(self) -> List[OrderBlock]:
        return [ob for ob in self.order_blocks if ob.status in ("FRESH", "TESTED")]

    @property
    def active_breaker_blocks(self) -> List[BreakerBlock]:
        return [bb for bb in self.breaker_blocks if bb.status in ("ACTIVE", "TESTED")]


def _compute_atr(df: pd.DataFrame, period: int = 14) -> np.ndarray:
    high = df["high"].to_numpy()
    low = df["low"].to_numpy()
    close = df["close"].to_numpy()
    prev_close = np.roll(close, 1)
    prev_close[0] = close[0]
    tr = np.maximum(high - low, np.maximum(np.abs(high - prev_close), np.abs(low - prev_close)))
    atr = pd.Series(tr).rolling(period, min_periods=1).mean().to_numpy()
    return atr


def analyze_smc_blocks(
    df: pd.DataFrame,
    structure_events: Optional[List[StructureEvent]] = None,
    min_fvg_atr_ratio: float = 0.15,
    displacement_atr_mult: float = 1.25,
) -> SMCAnalysis:
    """Detect FVGs, IFVGs, Order Blocks, and Breaker Blocks with forward mitigation tracking."""
    if df.empty or len(df) < 5:
        return SMCAnalysis()

    opens = df["open"].to_numpy()
    highs = df["high"].to_numpy()
    lows = df["low"].to_numpy()
    closes = df["close"].to_numpy()
    timestamps = df.index
    atr = _compute_atr(df)

    bos_bars: Set[int] = {ev.index for ev in (structure_events or [])}
    fvgs: List[FairValueGap] = []
    fvg_impulse_bars: Set[int] = set()

    # 1. Detect Fair Value Gaps (3-candle imbalance)
    for i in range(2, len(df)):
        min_gap = float(atr[i - 1]) * min_fvg_atr_ratio

        # Bullish FVG: bar i low > bar i-2 high
        if lows[i] > highs[i - 2] and (lows[i] - highs[i - 2]) >= min_gap:
            bottom = float(highs[i - 2])
            top = float(lows[i])
            fvg = FairValueGap(
                direction="BULLISH",
                created_index=i,
                timestamp=timestamps[i],
                bottom=round(bottom, 2),
                top=round(top, 2),
                ce=round((bottom + top) / 2.0, 2),
            )
            _track_fvg_mitigation(fvg, lows, highs, closes, timestamps, start_idx=i + 1)
            fvgs.append(fvg)
            fvg_impulse_bars.add(i - 1)

        # Bearish FVG: bar i high < bar i-2 low
        elif highs[i] < lows[i - 2] and (lows[i - 2] - highs[i]) >= min_gap:
            bottom = float(highs[i])
            top = float(lows[i - 2])
            fvg = FairValueGap(
                direction="BEARISH",
                created_index=i,
                timestamp=timestamps[i],
                bottom=round(bottom, 2),
                top=round(top, 2),
                ce=round((bottom + top) / 2.0, 2),
            )
            _track_fvg_mitigation(fvg, lows, highs, closes, timestamps, start_idx=i + 1)
            fvgs.append(fvg)
            fvg_impulse_bars.add(i - 1)

    # 2. Detect Order Blocks & promote broken OBs into Breaker Blocks
    order_blocks: List[OrderBlock] = []
    breaker_blocks: List[BreakerBlock] = []
    seen_ob_indices: Set[int] = set()

    for i in range(1, len(df)):
        body = abs(closes[i] - opens[i])
        is_displacement = body >= float(atr[i]) * displacement_atr_mult
        is_trigger = (i in fvg_impulse_bars) or (i in bos_bars) or is_displacement
        if not is_trigger:
            continue

        is_bull_move = closes[i] > opens[i]
        is_bear_move = closes[i] < opens[i]
        if not (is_bull_move or is_bear_move):
            continue

        # Search up to 4 bars prior for the last opposite-colored candle
        ob_idx: Optional[int] = None
        for back in range(1, min(5, i + 1)):
            cand = i - back
            if is_bull_move and closes[cand] < opens[cand]:
                ob_idx = cand
                break
            if is_bear_move and closes[cand] > opens[cand]:
                ob_idx = cand
                break

        if ob_idx is None or ob_idx in seen_ob_indices:
            continue
        seen_ob_indices.add(ob_idx)

        ob_dir = "BULLISH" if is_bull_move else "BEARISH"
        bottom = float(lows[ob_idx])
        top = float(highs[ob_idx])
        reason_parts = []
        if i in bos_bars:
            reason_parts.append("BOS")
        if i in fvg_impulse_bars:
            reason_parts.append("FVG")
        if is_displacement:
            reason_parts.append("Displacement")

        ob = OrderBlock(
            direction=ob_dir,
            created_index=ob_idx,
            timestamp=timestamps[ob_idx],
            bottom=round(bottom, 2),
            top=round(top, 2),
            midpoint=round((bottom + top) / 2.0, 2),
            reason="+".join(reason_parts),
        )
        _track_ob_and_breaker(
            ob,
            highs,
            lows,
            closes,
            timestamps,
            start_idx=i + 1,
            breaker_blocks=breaker_blocks,
        )
        order_blocks.append(ob)

    return SMCAnalysis(
        fvgs=fvgs[-25:],
        order_blocks=order_blocks[-20:],
        breaker_blocks=breaker_blocks[-15:],
    )


def _track_fvg_mitigation(
    fvg: FairValueGap,
    lows: np.ndarray,
    highs: np.ndarray,
    closes: np.ndarray,
    timestamps: pd.DatetimeIndex,
    start_idx: int,
) -> None:
    """Update FVG status across subsequent bars."""
    for j in range(start_idx, len(closes)):
        if fvg.direction == "BULLISH":
            if closes[j] < fvg.bottom:
                fvg.status = "INVERTED"
                fvg.mitigated_timestamp = timestamps[j]
                return
            if lows[j] <= fvg.bottom:
                fvg.status = "FILLED"
                fvg.mitigated_timestamp = timestamps[j]
                return
            if lows[j] <= fvg.top:
                fvg.status = "PARTIAL"
                fvg.mitigated_timestamp = timestamps[j]
        else:
            if closes[j] > fvg.top:
                fvg.status = "INVERTED"
                fvg.mitigated_timestamp = timestamps[j]
                return
            if highs[j] >= fvg.top:
                fvg.status = "FILLED"
                fvg.mitigated_timestamp = timestamps[j]
                return
            if highs[j] >= fvg.bottom:
                fvg.status = "PARTIAL"
                fvg.mitigated_timestamp = timestamps[j]


def _track_ob_and_breaker(
    ob: OrderBlock,
    highs: np.ndarray,
    lows: np.ndarray,
    closes: np.ndarray,
    timestamps: pd.DatetimeIndex,
    start_idx: int,
    breaker_blocks: List[BreakerBlock],
) -> None:
    """Track OB touches/breaks and instantiate a Breaker Block if decisively broken."""
    for j in range(start_idx, len(closes)):
        if ob.direction == "BULLISH":
            if closes[j] < ob.bottom:
                ob.status = "BROKEN"
                ob.broken_index = j
                ob.broken_timestamp = timestamps[j]
                bb = BreakerBlock(
                    direction="BEARISH",
                    origin_index=ob.created_index,
                    timestamp=ob.timestamp,
                    broken_index=j,
                    broken_timestamp=timestamps[j],
                    bottom=ob.bottom,
                    top=ob.top,
                    midpoint=ob.midpoint,
                )
                _track_breaker_status(bb, highs, lows, closes, start_idx=j + 1)
                breaker_blocks.append(bb)
                return
            if lows[j] <= ob.top:
                ob.status = "TESTED"
        else:
            if closes[j] > ob.top:
                ob.status = "BROKEN"
                ob.broken_index = j
                ob.broken_timestamp = timestamps[j]
                bb = BreakerBlock(
                    direction="BULLISH",
                    origin_index=ob.created_index,
                    timestamp=ob.timestamp,
                    broken_index=j,
                    broken_timestamp=timestamps[j],
                    bottom=ob.bottom,
                    top=ob.top,
                    midpoint=ob.midpoint,
                )
                _track_breaker_status(bb, highs, lows, closes, start_idx=j + 1)
                breaker_blocks.append(bb)
                return
            if highs[j] >= ob.bottom:
                ob.status = "TESTED"


def _track_breaker_status(
    bb: BreakerBlock,
    highs: np.ndarray,
    lows: np.ndarray,
    closes: np.ndarray,
    start_idx: int,
) -> None:
    """Track whether an active Breaker Block holds on retest or gets invalidated."""
    for j in range(start_idx, len(closes)):
        if bb.direction == "BULLISH":
            if closes[j] < bb.bottom:
                bb.status = "INVALIDATED"
                return
            if lows[j] <= bb.top:
                bb.status = "TESTED"
        else:
            if closes[j] > bb.top:
                bb.status = "INVALIDATED"
                return
            if highs[j] >= bb.bottom:
                bb.status = "TESTED"
