"""Unified Confluence Scorer with precise TradePlan, R:R gating, and trigger readiness."""

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import pandas as pd

from analysis.cvd import CVDAnalysis
from analysis.market_structure import MarketStructureResult
from analysis.option_chain import OptionChainMetrics
from analysis.smc_blocks import SMCAnalysis
from analysis.support_resistance import SRAnalysis


@dataclass
class ChecklistItem:
    """Single rule evaluation inside the trading setup checklist."""

    factor: str
    signal: str  # "BULLISH" | "BEARISH" | "NEUTRAL"
    points: int
    detail: str


@dataclass
class TradePlan:
    """Exact, structured trade execution plan with entry, SL, dual targets, and R:R."""

    action: str  # "BUY CE" | "BUY PE" | "WAIT (PULLBACK)" | "NO TRADE"
    contract: str
    spot_entry_low: Optional[float]
    spot_entry_high: Optional[float]
    spot_sl: Optional[float]
    target_1: Optional[float]
    target_2: Optional[float]
    risk_reward: Optional[float]
    condition: str


@dataclass
class ConfluenceResult:
    """Aggregated directional bias, score, checklist, and precise trade plan."""

    score: int  # -100 to +100
    bias: str  # "STRONG BULLISH" | "BULLISH" | "NEUTRAL / RANGE" | "BEARISH" | "STRONG BEARISH"
    checklist: List[ChecklistItem] = field(default_factory=list)
    option_plan: str = ""
    key_entry_zone: str = ""
    invalidation_level: Optional[float] = None
    target_level: Optional[float] = None
    trigger_ready: bool = False
    trigger_status_note: str = ""
    trade_plan: Optional[TradePlan] = None
    plain_english: Dict[str, str] = field(default_factory=dict)


def _zone_distance_pct(price: float, bottom: float, top: float) -> float:
    """Return 0.0 if price is inside [bottom, top], else percentage distance to nearest edge."""
    if bottom <= price <= top:
        return 0.0
    nearest_edge = bottom if price < bottom else top
    return abs(price - nearest_edge) / max(price, 1e-6) * 100.0


def evaluate_confluence(
    spot: float,
    ltf_structure: MarketStructureResult,
    htf_structure: Optional[MarketStructureResult],
    sr: SRAnalysis,
    smc: SMCAnalysis,
    cvd: CVDAnalysis,
    oc_metrics: Optional[OptionChainMetrics] = None,
    zone_tolerance_pct: float = 0.15,
    index_key: str = "INDEX",
    df: Optional[pd.DataFrame] = None,
) -> ConfluenceResult:
    """Score alignment across Market Structure, HTF Bias, S/R, FVG/OB/BB, CVD, and Option Chain."""
    checklist: List[ChecklistItem] = []
    score = 0

    # 1. Execution Timeframe Market Structure (Weight: ±20)
    if ltf_structure.trend == "BULLISH":
        pts = 20
        last_ev = (
            f" ({ltf_structure.last_event.event_type} @ {ltf_structure.last_event.broken_level:.2f})"
            if ltf_structure.last_event
            else ""
        )
        checklist.append(ChecklistItem("LTF Market Structure", "BULLISH", pts, f"Bullish structure{last_ev}"))
        score += pts
    elif ltf_structure.trend == "BEARISH":
        pts = -20
        last_ev = (
            f" ({ltf_structure.last_event.event_type} @ {ltf_structure.last_event.broken_level:.2f})"
            if ltf_structure.last_event
            else ""
        )
        checklist.append(ChecklistItem("LTF Market Structure", "BEARISH", pts, f"Bearish structure{last_ev}"))
        score += pts
    else:
        checklist.append(ChecklistItem("LTF Market Structure", "NEUTRAL", 0, "Ranging / no confirmed BOS yet"))

    # 2. Higher Timeframe Bias (Weight: ±15)
    if htf_structure is not None:
        if htf_structure.trend == "BULLISH":
            score += 15
            checklist.append(ChecklistItem("HTF Bias", "BULLISH", 15, "Higher timeframe structure is Bullish"))
        elif htf_structure.trend == "BEARISH":
            score -= 15
            checklist.append(ChecklistItem("HTF Bias", "BEARISH", -15, "Higher timeframe structure is Bearish"))
        else:
            checklist.append(ChecklistItem("HTF Bias", "NEUTRAL", 0, "Higher timeframe structure is Neutral"))

    # 3. FVG / Order Block / Breaker Block Proximity (Weight: ±25 max)
    test_tol = min(zone_tolerance_pct, 0.18)
    bull_zones: List[Tuple[float, str]] = []
    bear_zones: List[Tuple[float, str]] = []

    for fvg in smc.active_fvgs:
        dist = _zone_distance_pct(spot, fvg.bottom, fvg.top)
        if dist <= test_tol:
            label = f"{fvg.direction.title()} FVG [{fvg.bottom:.1f}-{fvg.top:.1f}]"
            (bull_zones if fvg.direction == "BULLISH" else bear_zones).append((dist, label))

    for ob in smc.active_order_blocks:
        dist = _zone_distance_pct(spot, ob.bottom, ob.top)
        if dist <= test_tol:
            label = f"{ob.direction.title()} OB [{ob.bottom:.1f}-{ob.top:.1f}]"
            (bull_zones if ob.direction == "BULLISH" else bear_zones).append((dist, label))

    for bb in smc.active_breaker_blocks:
        dist = _zone_distance_pct(spot, bb.bottom, bb.top)
        if dist <= test_tol:
            label = f"{bb.direction.title()} Breaker [{bb.bottom:.1f}-{bb.top:.1f}]"
            (bull_zones if bb.direction == "BULLISH" else bear_zones).append((dist, label))

    bull_zones.sort(key=lambda x: x[0])
    bear_zones.sort(key=lambda x: x[0])

    if bull_zones and not bear_zones:
        pts = min(25, 12 + 6 * len(bull_zones))
        score += pts
        checklist.append(
            ChecklistItem("SMC Zones (FVG/OB/BB)", "BULLISH", pts, "At demand: " + ", ".join(z[1] for z in bull_zones[:3]))
        )
    elif bear_zones and not bull_zones:
        pts = -min(25, 12 + 6 * len(bear_zones))
        score += pts
        checklist.append(
            ChecklistItem("SMC Zones (FVG/OB/BB)", "BEARISH", pts, "At supply: " + ", ".join(z[1] for z in bear_zones[:3]))
        )
    elif bull_zones and bear_zones:
        checklist.append(
            ChecklistItem(
                "SMC Zones (FVG/OB/BB)",
                "NEUTRAL",
                0,
                f"Overlapping zones ({bull_zones[0][1]} vs {bear_zones[0][1]}) — wait for reaction",
            )
        )
    else:
        checklist.append(ChecklistItem("SMC Zones (FVG/OB/BB)", "NEUTRAL", 0, "Spot is between active FVG/OB/Breaker zones"))

    # 4. Key S/R Proximity (Weight: ±10)
    near_sup = sr.nearest_support and abs(spot - sr.nearest_support.price) / max(spot, 1e-6) * 100 <= test_tol
    near_res = sr.nearest_resistance and abs(sr.nearest_resistance.price - spot) / max(spot, 1e-6) * 100 <= test_tol
    if near_sup and not near_res:
        score += 10
        checklist.append(
            ChecklistItem("Key Support/Resistance", "BULLISH", 10, f"Holding near {sr.nearest_support.name} ({sr.nearest_support.price:.2f})")
        )
    elif near_res and not near_sup:
        score -= 10
        checklist.append(
            ChecklistItem("Key Support/Resistance", "BEARISH", -10, f"Testing resistance {sr.nearest_resistance.name} ({sr.nearest_resistance.price:.2f})")
        )
    else:
        sup_txt = f"{sr.nearest_support.name} {sr.nearest_support.price:.1f}" if sr.nearest_support else "N/A"
        res_txt = f"{sr.nearest_resistance.name} {sr.nearest_resistance.price:.1f}" if sr.nearest_resistance else "N/A"
        checklist.append(ChecklistItem("Key Support/Resistance", "NEUTRAL", 0, f"Mid-range between {sup_txt} and {res_txt}"))

    # 5. CVD Flow & Divergence (Weight: ±15)
    if not cvd.volume_available:
        checklist.append(ChecklistItem("CVD Volume Flow", "NEUTRAL", 0, "Volume unavailable on this feed"))
    else:
        cvd_pts = 0
        notes = []
        if cvd.cvd_trend == "BULLISH":
            cvd_pts += 8
            notes.append("CVD above EMA & rising")
        elif cvd.cvd_trend == "BEARISH":
            cvd_pts -= 8
            notes.append("CVD below EMA & falling")

        if cvd.divergence == "BULLISH_DIV":
            cvd_pts += 7
            notes.append("Bullish CVD divergence (absorption)")
        elif cvd.divergence == "BEARISH_DIV":
            cvd_pts -= 7
            notes.append("Bearish CVD divergence (exhaustion)")

        sig = "BULLISH" if cvd_pts > 0 else "BEARISH" if cvd_pts < 0 else "NEUTRAL"
        score += cvd_pts
        checklist.append(ChecklistItem("CVD Volume Flow", sig, cvd_pts, "; ".join(notes) if notes else "Flat CVD flow"))

    # 6. Option Chain PCR & OI Positioning (Weight: ±15)
    if oc_metrics is not None:
        if oc_metrics.oi_sentiment == "BULLISH":
            score += 15
            checklist.append(ChecklistItem("Option Chain & PCR", "BULLISH", 15, oc_metrics.sentiment_note))
        elif oc_metrics.oi_sentiment == "BEARISH":
            score -= 15
            checklist.append(ChecklistItem("Option Chain & PCR", "BEARISH", -15, oc_metrics.sentiment_note))
        elif oc_metrics.oi_sentiment == "OVERBOUGHT_BULL":
            score += 5
            checklist.append(ChecklistItem("Option Chain & PCR", "NEUTRAL", 5, oc_metrics.sentiment_note))
        elif oc_metrics.oi_sentiment == "OVERSOLD_BEAR":
            score -= 5
            checklist.append(ChecklistItem("Option Chain & PCR", "NEUTRAL", -5, oc_metrics.sentiment_note))
        else:
            checklist.append(ChecklistItem("Option Chain & PCR", "NEUTRAL", 0, oc_metrics.sentiment_note))

    score = max(-100, min(100, score))

    if score >= 45:
        bias = "STRONG BULLISH"
    elif score >= 18:
        bias = "BULLISH"
    elif score <= -45:
        bias = "STRONG BEARISH"
    elif score <= -18:
        bias = "BEARISH"
    else:
        bias = "NEUTRAL / RANGE"

    # Build precise entry zone, SL, dual targets, and Risk:Reward ratio
    entry_lo: Optional[float] = None
    entry_hi: Optional[float] = None
    invalidation: Optional[float] = None
    target_1: Optional[float] = None
    target_2: Optional[float] = None
    risk_reward: Optional[float] = None
    entry_zone = "Wait for pullback into nearest unmitigated FVG / OB / Breaker"
    entry_dist_pct = 999.0

    if score >= 18:
        bull_cands = []
        for z in smc.active_order_blocks + smc.active_breaker_blocks:
            if z.direction == "BULLISH" and z.bottom <= spot * 1.002:
                bull_cands.append((_zone_distance_pct(spot, z.bottom, z.top), z.bottom, z.top, "OB/BB"))
        for f in smc.active_fvgs:
            if f.direction == "BULLISH" and f.bottom <= spot * 1.002:
                bull_cands.append((_zone_distance_pct(spot, f.bottom, f.top), f.bottom, f.top, "FVG"))
        bull_cands.sort(key=lambda item: item[0])

        if bull_cands:
            entry_dist_pct, b_lo, b_hi, tag = bull_cands[0]
            entry_lo, entry_hi = round(b_lo, 2), round(b_hi, 2)
            entry_zone = f"{entry_lo:.2f} – {entry_hi:.2f} ({tag})"
            sl_buffer = max(5.0, spot * 0.0004)
            invalidation = round(entry_lo - sl_buffer, 2)
        elif sr.nearest_support:
            entry_dist_pct = abs(spot - sr.nearest_support.price) / max(spot, 1e-6) * 100.0
            entry_lo = round(sr.nearest_support.price, 2)
            entry_hi = round(sr.nearest_support.price * 1.0008, 2)
            entry_zone = f"{entry_lo:.2f} – {entry_hi:.2f} ({sr.nearest_support.name})"
            invalidation = round(entry_lo - max(8.0, spot * 0.0006), 2)

        entry_ref = min(spot, entry_hi) if entry_hi else spot
        risk_pts = max(10.0, entry_ref - invalidation) if invalidation else max(15.0, spot * 0.002)

        up_cands = []
        if oc_metrics and oc_metrics.call_oi_walls:
            up_cands.extend([strike for strike, _ in oc_metrics.call_oi_walls if strike > entry_ref * 1.0005])
        if sr.nearest_resistance and sr.nearest_resistance.price > entry_ref * 1.0005:
            up_cands.append(sr.nearest_resistance.price)
        if oc_metrics and oc_metrics.max_pain > entry_ref * 1.001:
            up_cands.append(oc_metrics.max_pain)
        up_cands = sorted(set(round(x, 2) for x in up_cands))

        target_1 = up_cands[0] if up_cands else round(entry_ref + risk_pts * 1.5, 2)
        target_2 = up_cands[1] if len(up_cands) > 1 else round(max(target_1 + risk_pts, entry_ref + risk_pts * 2.5), 2)
        if (target_1 - entry_ref) < risk_pts * 1.2:
            target_1 = round(entry_ref + risk_pts * 1.5, 2)
            if target_2 <= target_1:
                target_2 = round(entry_ref + risk_pts * 2.5, 2)

        risk_reward = round((target_1 - entry_ref) / risk_pts, 2)
        atm_txt = f"{index_key} {oc_metrics.atm_strike:.0f} CE" if oc_metrics else f"{index_key} ATM CE"

    elif score <= -18:
        bear_cands = []
        for z in smc.active_order_blocks + smc.active_breaker_blocks:
            if z.direction == "BEARISH" and z.top >= spot * 0.998:
                bear_cands.append((_zone_distance_pct(spot, z.bottom, z.top), z.bottom, z.top, "OB/BB"))
        for f in smc.active_fvgs:
            if f.direction == "BEARISH" and f.top >= spot * 0.998:
                bear_cands.append((_zone_distance_pct(spot, f.bottom, f.top), f.bottom, f.top, "FVG"))
        bear_cands.sort(key=lambda item: item[0])

        if bear_cands:
            entry_dist_pct, b_lo, b_hi, tag = bear_cands[0]
            entry_lo, entry_hi = round(b_lo, 2), round(b_hi, 2)
            entry_zone = f"{entry_lo:.2f} – {entry_hi:.2f} ({tag})"
            sl_buffer = max(5.0, spot * 0.0004)
            invalidation = round(entry_hi + sl_buffer, 2)
        elif sr.nearest_resistance:
            entry_dist_pct = abs(sr.nearest_resistance.price - spot) / max(spot, 1e-6) * 100.0
            entry_hi = round(sr.nearest_resistance.price, 2)
            entry_lo = round(sr.nearest_resistance.price * 0.9992, 2)
            entry_zone = f"{entry_lo:.2f} – {entry_hi:.2f} ({sr.nearest_resistance.name})"
            invalidation = round(entry_hi + max(8.0, spot * 0.0006), 2)

        entry_ref = max(spot, entry_lo) if entry_lo else spot
        risk_pts = max(10.0, invalidation - entry_ref) if invalidation else max(15.0, spot * 0.002)

        dn_cands = []
        if oc_metrics and oc_metrics.put_oi_walls:
            dn_cands.extend([strike for strike, _ in oc_metrics.put_oi_walls if strike < entry_ref * 0.9995])
        if sr.nearest_support and sr.nearest_support.price < entry_ref * 0.9995:
            dn_cands.append(sr.nearest_support.price)
        if oc_metrics and oc_metrics.max_pain < entry_ref * 0.999:
            dn_cands.append(oc_metrics.max_pain)
        dn_cands = sorted(set(round(x, 2) for x in dn_cands), reverse=True)

        target_1 = dn_cands[0] if dn_cands else round(entry_ref - risk_pts * 1.5, 2)
        target_2 = dn_cands[1] if len(dn_cands) > 1 else round(min(target_1 - risk_pts, entry_ref - risk_pts * 2.5), 2)
        if (entry_ref - target_1) < risk_pts * 1.2:
            target_1 = round(entry_ref - risk_pts * 1.5, 2)
            if target_2 >= target_1:
                target_2 = round(entry_ref - risk_pts * 2.5, 2)

        risk_reward = round((entry_ref - target_1) / risk_pts, 2)
        atm_txt = f"{index_key} {oc_metrics.atm_strike:.0f} PE" if oc_metrics else f"{index_key} ATM PE"
    else:
        atm_txt = "NO TRADE"

    # Trigger readiness gate
    trigger_ready = False
    trigger_notes: List[str] = []
    if abs(score) >= 18:
        in_entry_window = entry_dist_pct <= max(test_tol, 0.15)
        has_opposing_div = (score > 0 and cvd.divergence == "BEARISH_DIV") or (
            score < 0 and cvd.divergence == "BULLISH_DIV"
        )
        has_opposing_near_pcr = (
            oc_metrics is not None
            and ((score < 0 and oc_metrics.near_atm_pcr_oi >= 1.25) or (score > 0 and oc_metrics.near_atm_pcr_oi <= 0.75))
        )
        is_choch_reversal = (
            ltf_structure.last_event is not None and ltf_structure.last_event.event_type == "CHoCH"
        )
        htf_opposing = (
            htf_structure is not None
            and ((score > 0 and htf_structure.trend == "BEARISH") or (score < 0 and htf_structure.trend == "BULLISH"))
            and not is_choch_reversal
        )

        # Require candle reaction/momentum confirmation when OHLCV df is supplied
        candle_ok = True
        if df is not None and len(df) >= 2:
            last_bar = df.iloc[-1]
            prev_bar = df.iloc[-2]
            o = float(last_bar["open"])
            h = float(last_bar["high"])
            l = float(last_bar["low"])
            c = float(last_bar["close"])
            pc = float(prev_bar["close"])
            upper_wick = h - max(o, c)
            lower_wick = min(o, c) - l
            if score > 0:
                candle_ok = (c > o) or (c > pc) or (lower_wick > upper_wick * 1.25)
            else:
                candle_ok = (c < o) or (c < pc) or (upper_wick > lower_wick * 1.25)

        poor_rr = risk_reward is not None and risk_reward < 1.5
        if not in_entry_window:
            trigger_notes.append(f"Spot is {entry_dist_pct:.2f}% away from entry zone (wait for pullback, don't chase)")
        if htf_opposing:
            trigger_notes.append(f"HTF ({htf_structure.trend}) opposes direction without CHoCH reversal")
        if not candle_ok:
            trigger_notes.append("Waiting for confirming rejection/momentum candle in setup direction")
        if has_opposing_div:
            trigger_notes.append(f"Opposing {cvd.divergence} warning (buyers/sellers absorbing)")
        if has_opposing_near_pcr:
            trigger_notes.append(f"Opposing Near-ATM PCR ({oc_metrics.near_atm_pcr_oi:.2f}) defending spot")
        if poor_rr:
            trigger_notes.append(f"Risk:Reward ({risk_reward:.2f}R) is below 1.5R minimum")

        trigger_ready = in_entry_window and not htf_opposing and candle_ok and not has_opposing_div and not poor_rr

    trigger_status_note = "; ".join(trigger_notes) if trigger_notes else (
        "Price is inside entry zone with clean confirmation" if trigger_ready else ""
    )

    if abs(score) < 18:
        action = "NO TRADE"
        condition = "Wait for liquidity sweep of PDH/PDL/EQH/EQL + CHoCH or clean reaction from an OB/FVG."
        option_plan = condition
    elif trigger_ready:
        action = "BUY CE" if score > 0 else "BUY PE"
        condition = (
            f"Enter **{atm_txt}** inside `{entry_zone}` | Hard Spot SL: `{invalidation:.2f}` | "
            f"T1: `{target_1:.2f}` (1:{risk_reward:.1f} R:R) | T2: `{target_2:.2f}`."
        )
        option_plan = condition
    else:
        action = "WAIT (PULLBACK)"
        condition = (
            f"Bias favors **{atm_txt}**, but hold entry ({trigger_status_note}). "
            f"Watch `{entry_zone}` with SL `{invalidation}` and T1 `{target_1}`."
        )
        option_plan = condition

    trade_plan = TradePlan(
        action=action,
        contract=atm_txt,
        spot_entry_low=entry_lo,
        spot_entry_high=entry_hi,
        spot_sl=invalidation,
        target_1=target_1,
        target_2=target_2,
        risk_reward=risk_reward,
        condition=condition,
    )

    # Plain-English breakdown
    htf_txt = htf_structure.trend.lower() if htf_structure else "neutral"
    struct_ev_txt = (
        f" (last break: {ltf_structure.last_event.direction.lower()} {ltf_structure.last_event.event_type} at {ltf_structure.last_event.broken_level:.1f})"
        if ltf_structure.last_event
        else ""
    )
    structure_plain = (
        f"Price structure is **{ltf_structure.trend.lower()}** on your entry chart{struct_ev_txt}, "
        f"while the higher timeframe is **{htf_txt}**."
    )
    if bull_zones or bear_zones:
        active_here = ", ".join(z[1] for z in (bull_zones + bear_zones)[:2])
        structure_plain += f" Price is currently testing **{active_here}**."

    if not cvd.volume_available:
        cvd_plain = "Volume data is unavailable for this feed, so CVD and Bar Delta cannot confirm buying/selling pressure."
    else:
        delta_dir = (
            "buyers pushed into the close"
            if cvd.latest_delta > 0
            else "sellers pushed into the close"
            if cvd.latest_delta < 0
            else "buying & selling balanced"
        )
        cvd_plain = (
            f"Cumulative Volume Delta (CVD) is **{cvd.cvd_trend.lower()}**, and on the latest candle **{delta_dir}** "
            f"(Bar Delta: {cvd.latest_delta:+,.0f})."
        )
        if cvd.divergence == "BULLISH_DIV":
            cvd_plain += " **Bullish divergence** detected: price dipped lower, but buyers absorbed selling."
        elif cvd.divergence == "BEARISH_DIV":
            cvd_plain += " **Bearish divergence** detected: price pushed higher, but buyers are losing steam."

    if oc_metrics is not None:
        pe_wall = f"{oc_metrics.put_oi_walls[0][0]:.0f}" if oc_metrics.put_oi_walls else "N/A"
        ce_wall = f"{oc_metrics.call_oi_walls[0][0]:.0f}" if oc_metrics.call_oi_walls else "N/A"
        if oc_metrics.near_atm_pcr_oi >= 1.15:
            oc_bias_txt = "Put writers are defending support (bullish tilt)"
        elif oc_metrics.near_atm_pcr_oi <= 0.85:
            oc_bias_txt = "Call writers are capping upside (bearish tilt)"
        else:
            oc_bias_txt = "Call and Put writers are fairly balanced (range-bound tilt)"
        oc_plain = (
            f"{oc_bias_txt} — Overall PCR is **{oc_metrics.pcr_oi:.2f}** (Near-ATM: **{oc_metrics.near_atm_pcr_oi:.2f}**). "
            f"Major Put support sits at **{pe_wall}**, major Call resistance at **{ce_wall}**, and expiry magnet (Max Pain) at **{oc_metrics.max_pain:.0f}**."
        )
    else:
        oc_plain = "Option chain data not loaded."

    plain_english = {
        "Chart Structure & Zones": structure_plain,
        "CVD & Bar Delta": cvd_plain,
        "Option Chain & PCR": oc_plain,
        "Simple Gameplan": option_plan,
    }

    return ConfluenceResult(
        score=score,
        bias=bias,
        checklist=checklist,
        option_plan=option_plan,
        key_entry_zone=entry_zone,
        invalidation_level=invalidation,
        target_level=target_1,
        trigger_ready=trigger_ready,
        trigger_status_note=trigger_status_note,
        trade_plan=trade_plan,
        plain_english=plain_english,
    )
