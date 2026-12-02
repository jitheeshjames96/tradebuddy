"""Pre-Market & Overnight Global Analysis: GIFT Nifty, US Index Futures, VIX, Crude & Levels."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, List, Optional
from zoneinfo import ZoneInfo

import pandas as pd
import yfinance as yf

from analysis.market_structure import analyze_market_structure
from analysis.option_chain import analyze_option_chain
from analysis.smc_blocks import analyze_smc_blocks
from analysis.support_resistance import analyze_support_resistance
from config import IST_TIMEZONE
from data.nse_market_data import NSEMarketClient
from data.nse_option_chain import NSEOptionChainProvider
from data.yahoo_provider import YahooMarketDataProvider


@dataclass
class GlobalCue:
    """Single global index/future/macro instrument quote."""

    name: str
    symbol: str
    last: float
    prev_close: float
    chg_pct: float
    note: str = ""


@dataclass
class PremarketBrief:
    """Complete pre-market / post-15:40 global cue analysis and NIFTY gameplan."""

    generated_at_ist: str
    session_label: str  # "PRE-MARKET (07:45 IST)" | "POST-CLOSE / US FUTURES WATCH"
    gift_nifty: Optional[float]
    gift_nifty_chg: Optional[float]
    gift_nifty_chg_pct: Optional[float]
    gift_nifty_ts: str
    nifty_prev_close: float
    expected_gap_pts: Optional[float]
    expected_gap_label: str
    global_cues: List[GlobalCue] = field(default_factory=list)
    global_score: int = 0
    market_view: str = "NEUTRAL"
    pdh: Optional[float] = None
    pdl: Optional[float] = None
    pwh: Optional[float] = None
    pwl: Optional[float] = None
    key_call_wall: Optional[float] = None
    key_put_wall: Optional[float] = None
    pcr_oi: Optional[float] = None
    smc_levels_summary: str = ""
    recommendation: str = ""
    data_notes: List[str] = field(default_factory=list)


GLOBAL_TICKERS: Dict[str, str] = {
    "S&P 500 Futures": "ES=F",
    "Nasdaq 100 Futures": "NQ=F",
    "Dow Futures": "YM=F",
    "US VIX": "^VIX",
    "Brent Crude": "BZ=F",
    "USD/INR": "INR=X",
    "Nikkei 225": "^N225",
    "Hang Seng": "^HSI",
}


def _extract_last_and_prev(df: pd.DataFrame) -> Optional[tuple[float, float]]:
    if df is None or df.empty:
        return None
    if isinstance(df.columns, pd.MultiIndex):
        closes = df.xs("Close", axis=1, level=0) if "Close" in df.columns.get_level_values(0) else df.iloc[:, 0]
        if isinstance(closes, pd.DataFrame):
            closes = closes.iloc[:, 0]
    else:
        col = "Close" if "Close" in df.columns else "close"
        closes = df[col]
    closes = closes.dropna()
    if len(closes) < 2:
        return None
    return float(closes.iloc[-1]), float(closes.iloc[-2])


def fetch_global_cues() -> List[GlobalCue]:
    """Fetch live US Index Futures, VIX, Crude, USD/INR, and Asian cues via yfinance."""
    cues: List[GlobalCue] = []
    symbols = list(GLOBAL_TICKERS.values())
    try:
        raw = yf.download(
            tickers=symbols,
            period="5d",
            interval="1d",
            group_by="ticker",
            progress=False,
            threads=True,
            auto_adjust=False,
        )
    except Exception:
        return cues

    for name, sym in GLOBAL_TICKERS.items():
        try:
            sub = raw[sym] if (isinstance(raw.columns, pd.MultiIndex) and sym in raw.columns.get_level_values(0)) else raw
            pair = _extract_last_and_prev(sub)
            if not pair:
                continue
            last_v, prev_v = pair
            chg_pct = ((last_v - prev_v) / prev_v * 100.0) if prev_v > 0 else 0.0
            cues.append(
                GlobalCue(
                    name=name,
                    symbol=sym,
                    last=round(last_v, 2),
                    prev_close=round(prev_v, 2),
                    chg_pct=round(chg_pct, 2),
                )
            )
        except Exception:
            continue
    return cues


def fetch_gift_nifty() -> Optional[dict]:
    """Fetch official GIFT Nifty Futures quote from NSE getGiftNifty API."""
    cli = NSEMarketClient(timeout=10)
    payload = cli.get_json("/api/NextApi/apiClient?functionName=getGiftNifty")
    gift = payload.get("data", {}).get("giftNifty")
    if not gift or not gift.get("lastprice"):
        return None
    return {
        "last": float(gift["lastprice"]),
        "daychange": float(gift.get("daychange") or 0.0),
        "perchange": float(gift.get("perchange") or 0.0),
        "timestamp": str(gift.get("timestmp") or ""),
        "expiry": str(gift.get("expirydate") or ""),
        "contracts": int(gift.get("contractstraded") or 0),
    }


def build_premarket_brief(session_label: Optional[str] = None) -> PremarketBrief:
    """Build complete global + GIFT Nifty + NIFTY structural pre-market analysis."""
    now_ist = datetime.now(ZoneInfo(IST_TIMEZONE))
    if not session_label:
        if now_ist.hour < 9 or (now_ist.hour == 9 and now_ist.minute < 15):
            session_label = "PRE-MARKET BRIEF (Before 08:00 / Open)"
        elif now_ist.hour > 15 or (now_ist.hour == 15 and now_ist.minute >= 35):
            session_label = "POST-CLOSE & OVERNIGHT FUTURES WATCH"
        else:
            session_label = "INTRADAY GLOBAL & GIFT NIFTY SNAPSHOT"

    notes: List[str] = []
    cues = fetch_global_cues()

    # Fetch NIFTY daily + 1h structural levels
    mkt = YahooMarketDataProvider(allow_demo_fallback=True)
    daily_res = mkt.fetch_ohlcv("NIFTY", timeframe="1d")
    h1_res = mkt.fetch_ohlcv("NIFTY", timeframe="1h")
    nifty_prev_close = float(daily_res.df["close"].iloc[-1]) if not daily_res.df.empty else 25600.0

    # If during/before market, previous closed trading day is last daily bar
    h1_struct = analyze_market_structure(h1_res.df, left=3, right=3)
    sr = analyze_support_resistance(h1_res.df, swings=h1_struct.swings, daily_df=daily_res.df)
    smc = analyze_smc_blocks(h1_res.df, structure_events=h1_struct.events)

    # Try official NSE GIFT Nifty + Option Chain walls
    gift = None
    try:
        gift = fetch_gift_nifty()
    except Exception as exc:
        notes.append(f"GIFT Nifty NSE endpoint unavailable ({exc}); relying on US futures & NIFTY structure.")

    key_call_wall = key_put_wall = pcr_oi = None
    try:
        oc = NSEOptionChainProvider(allow_demo_fallback=False).fetch_option_chain("NIFTY")
        oc_m = analyze_option_chain(oc)
        key_call_wall = oc_m.call_oi_walls[0][0] if oc_m.call_oi_walls else None
        key_put_wall = oc_m.put_oi_walls[0][0] if oc_m.put_oi_walls else None
        pcr_oi = oc_m.pcr_oi
        if oc.spot_price > 0:
            nifty_prev_close = oc.spot_price
    except Exception:
        notes.append("Live NSE Option Chain skipped (cloud IP or off-hours).")

    # Score Global + GIFT Nifty sentiment (-100 to +100)
    score = 0
    gift_last = gift_chg = gift_chg_pct = None
    gift_ts = ""
    expected_gap_pts = None
    expected_gap_label = "Unknown (GIFT Nifty unavailable)"

    if gift is not None:
        gift_last = gift["last"]
        gift_chg = gift["daychange"]
        gift_chg_pct = gift["perchange"]
        gift_ts = gift["timestamp"]
        expected_gap_pts = round(gift_last - nifty_prev_close, 1)
        if expected_gap_pts >= 40:
            expected_gap_label = f"GAP UP (+{expected_gap_pts:.0f} pts)"
            score += 30
        elif expected_gap_pts <= -40:
            expected_gap_label = f"GAP DOWN ({expected_gap_pts:.0f} pts)"
            score -= 30
        else:
            expected_gap_label = f"FLAT OPEN ({expected_gap_pts:+.0f} pts)"

        if gift_chg_pct >= 0.35:
            score += 15
        elif gift_chg_pct <= -0.35:
            score -= 15

    cue_map = {c.symbol: c for c in cues}
    for sym, weight in (("ES=F", 15), ("NQ=F", 15), ("YM=F", 10), ("^N225", 8), ("^HSI", 7)):
        c = cue_map.get(sym)
        if c:
            if c.chg_pct >= 0.4:
                score += weight
            elif c.chg_pct <= -0.4:
                score -= weight

    # Rising Brent Crude > +1.5% or spiking US VIX > +5% is bearish for Indian equities
    crude = cue_map.get("BZ=F")
    if crude and crude.chg_pct >= 1.5:
        score -= 10
    elif crude and crude.chg_pct <= -1.5:
        score += 8

    us_vix = cue_map.get("^VIX")
    if us_vix and us_vix.chg_pct >= 5.0:
        score -= 10
    elif us_vix and us_vix.chg_pct <= -4.0:
        score += 8

    score = max(-100, min(100, score))
    if score >= 35:
        view = "BULLISH"
    elif score <= -35:
        view = "BEARISH"
    else:
        view = "NEUTRAL / MIXED"

    # Build key active SMC zones summary
    zones_txt: List[str] = []
    if smc.active_order_blocks:
        ob = smc.active_order_blocks[-1]
        zones_txt.append(f"{ob.direction.title()} OB {ob.bottom:.0f}-{ob.top:.0f}")
    if smc.active_fvgs:
        fvg = smc.active_fvgs[-1]
        zones_txt.append(f"{fvg.direction.title()} FVG {fvg.bottom:.0f}-{fvg.top:.0f}")
    if smc.active_breaker_blocks:
        bb = smc.active_breaker_blocks[-1]
        zones_txt.append(f"{bb.direction.title()} Breaker {bb.bottom:.0f}-{bb.top:.0f}")
    smc_summary = ", ".join(zones_txt) if zones_txt else "No unmitigated 1H SMC zones nearby"

    # Actionable opening plan
    ref_open = gift_last or nifty_prev_close
    if view == "BULLISH":
        rec = (
            f"Global + GIFT cues are **BULLISH** (Score {score:+d}). If NIFTY opens near `{ref_open:.0f}`, "
            f"wait for first 15m ORB / pullback into support (`{sr.pdl or 'PDL'}` or `{smc_summary}`) "
            f"before buying ATM CE toward Call Wall `{key_call_wall or sr.pdh or 'PDH'}`."
        )
    elif view == "BEARISH":
        rec = (
            f"Global + GIFT cues are **BEARISH** (Score {score:+d}). If NIFTY gaps down near `{ref_open:.0f}`, "
            f"avoid shorting into immediate demand — wait for dead-cat bounce rejection at 15m ORB / `{sr.pdh or 'PDH'}` "
            f"or `{smc_summary}` for ATM PE toward Put Wall `{key_put_wall or sr.pdl or 'PDL'}`."
        )
    else:
        rec = (
            f"Global cues are **MIXED / RANGE-BOUND** (Score {score:+d}). Trade only liquidity sweeps of "
            f"PDH (`{sr.pdh or 'N/A'}`) / PDL (`{sr.pdl or 'N/A'}`) + 5m CHoCH confirmation after 09:30 IST."
        )

    return PremarketBrief(
        generated_at_ist=now_ist.strftime("%d-%b-%Y %H:%M IST"),
        session_label=session_label,
        gift_nifty=gift_last,
        gift_nifty_chg=gift_chg,
        gift_nifty_chg_pct=gift_chg_pct,
        gift_nifty_ts=gift_ts,
        nifty_prev_close=round(nifty_prev_close, 2),
        expected_gap_pts=expected_gap_pts,
        expected_gap_label=expected_gap_label,
        global_cues=cues,
        global_score=score,
        market_view=view,
        pdh=sr.pdh,
        pdl=sr.pdl,
        pwh=sr.pwh,
        pwl=sr.pwl,
        key_call_wall=key_call_wall,
        key_put_wall=key_put_wall,
        pcr_oi=pcr_oi,
        smc_levels_summary=smc_summary,
        recommendation=rec,
        data_notes=notes,
    )


def format_premarket_telegram(brief: PremarketBrief) -> str:
    """Format PremarketBrief into a crisp HTML Telegram briefing."""
    emoji = "🟢" if brief.market_view == "BULLISH" else "🔴" if brief.market_view == "BEARISH" else "🟡"
    lines = [
        f"{emoji} <b>{brief.session_label}</b>",
        f"<i>{brief.generated_at_ist}</i> | View: <b>{brief.market_view} ({brief.global_score:+d}/100)</b>",
        "",
    ]
    if brief.gift_nifty is not None:
        lines.append(
            f"🇮🇳 <b>GIFT Nifty:</b> <code>{brief.gift_nifty:,.1f}</code> "
            f"({brief.gift_nifty_chg:+.1f} / {brief.gift_nifty_chg_pct:+.2f}%)"
        )
        lines.append(f"📍 <b>Expected Open vs NIFTY ({brief.nifty_prev_close:,.1f}):</b> <code>{brief.expected_gap_label}</code>")
    else:
        lines.append(f"🇮🇳 <b>NIFTY Ref Close:</b> <code>{brief.nifty_prev_close:,.1f}</code> (GIFT Nifty unavailable)")

    lines.append("")
    lines.append("🌍 <b>US Index Futures & Macro (Live):</b>")
    for cue in brief.global_cues:
        c_icon = "🟢" if cue.chg_pct > 0 else "🔴" if cue.chg_pct < 0 else "⚪"
        lines.append(f"• {c_icon} {cue.name}: <code>{cue.last:,.2f}</code> ({cue.chg_pct:+.2f}%)")

    lines.append("")
    lines.append("🧱 <b>Key NIFTY Levels:</b>")
    lines.append(f"• PDH / PDL: <code>{brief.pdh or 'N/A'}</code> / <code>{brief.pdl or 'N/A'}</code>")
    lines.append(f"• PWH / PWL: <code>{brief.pwh or 'N/A'}</code> / <code>{brief.pwl or 'N/A'}</code>")
    if brief.key_call_wall or brief.key_put_wall:
        lines.append(
            f"• OI Walls (CE/PE): <code>{brief.key_call_wall or 'N/A'}</code> / "
            f"<code>{brief.key_put_wall or 'N/A'}</code> (PCR {brief.pcr_oi or 'N/A'})"
        )
    lines.append(f"• 1H SMC Zones: <code>{brief.smc_levels_summary}</code>")
    lines.append("")
    lines.append(f"🎯 <b>Action Plan:</b> {brief.recommendation.replace('**', '')}")
    return "\n".join(lines)
