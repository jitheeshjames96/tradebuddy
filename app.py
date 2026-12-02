"""Production-Ready Indian Indices Options Command Center (SMC + OI + CVD + Backtester + Journal)."""

import os
import time
import uuid
from datetime import datetime
from typing import Dict, Optional

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from alerts import (
    detect_telegram_chat_id,
    dispatch_notifications,
    evaluate_trigger,
    format_telegram_alert,
    resolve_telegram_credentials,
    save_env_values,
    send_telegram_message,
)
from analysis.backtester import run_walk_forward_backtest
from analysis.confluence import evaluate_confluence
from analysis.cvd import compute_cvd
from analysis.market_structure import analyze_market_structure
from analysis.movers import fetch_index_movers
from analysis.option_chain import analyze_option_chain
from analysis.premarket import build_premarket_brief, format_premarket_telegram
from analysis.risk_manager import compute_risk_plan, estimate_fno_charges
from analysis.smc_blocks import analyze_smc_blocks
from analysis.support_resistance import analyze_support_resistance
from analysis.trade_manager import (
    manage_open_trades,
    notify_setup_signal,
    notify_trade_executed,
    notify_trade_manual_exit,
    resolve_open_signals,
)
from auth import is_google_oidc_configured, require_google_auth
from config import INDICES, get_effective_lot_size
from data.broker_adapter import DhanBrokerAdapter, get_config_value, get_providers
from data.demo_data import generate_demo_ohlcv, generate_demo_option_chain
from data.nse_market_data import NSEMarketClient, NSEMarketOverview
from data.nse_option_chain import NSEOptionChainProvider
from data.yahoo_provider import YahooMarketDataProvider
from storage import TradingStorage, enrich_journal_with_live_prices
from ui.charts import (
    PLOTLY_CHART_CONFIG,
    create_chg_oi_chart,
    create_equity_chart,
    create_master_chart,
    create_oi_chart,
    create_oi_history_chart,
)

st.set_page_config(
    page_title="Indian Indices Options Setup | Production Suite",
    page_icon="📈",
    layout="wide",
    initial_sidebar_state="expanded",
)

DB = TradingStorage()
current_user = require_google_auth()

if "session_id" not in st.session_state:
    st.session_state["session_id"] = str(uuid.uuid4())
for _nonce_key in ("chart_nonce", "oc_nonce", "journal_nonce", "scanner_nonce", "pm_nonce", "admin_nonce"):
    if _nonce_key not in st.session_state:
        st.session_state[_nonce_key] = 0
if "seen_trigger_keys" not in st.session_state:
    st.session_state["seen_trigger_keys"] = set()
_init_tg_token, _init_tg_chat = resolve_telegram_credentials()
if "tg_token_input" not in st.session_state:
    st.session_state["tg_token_input"] = _init_tg_token
if "tg_pending_chat_id" in st.session_state:
    st.session_state["tg_chat_input"] = st.session_state.pop("tg_pending_chat_id")
elif "tg_chat_input" not in st.session_state:
    st.session_state["tg_chat_input"] = _init_tg_chat
if "dhan_client_override" not in st.session_state:
    st.session_state["dhan_client_override"] = get_config_value("DHAN_CLIENT_ID")
if "dhan_token_override" not in st.session_state:
    st.session_state["dhan_token_override"] = get_config_value("DHAN_ACCESS_TOKEN")


@st.cache_data(ttl=60, show_spinner=False)
def check_dhan_health_cached(client_id: str, access_token: str, nonce: int) -> Dict:
    _ = nonce
    if not client_id or not access_token:
        return {"ok": False, "error": "Missing DHAN_CLIENT_ID or DHAN_ACCESS_TOKEN in Secrets."}
    return DhanBrokerAdapter(client_id, access_token).verify_connection()


def _parse_contract_parts(contract: str) -> tuple[Optional[float], str]:
    parts = str(contract or "").strip().split()
    if len(parts) < 3:
        return None, ""
    try:
        return float(parts[1]), parts[2].upper()
    except ValueError:
        return None, ""


def _execute_dhan_entry(
    adapter: DhanBrokerAdapter,
    index_key: str,
    expiry: str,
    contract: str,
    lots: int,
    lot_size: int,
    opt_ltp: float,
    order_type: str = "MARKET",
    product_type: str = "INTRADAY",
) -> Dict:
    strike, opt_type = _parse_contract_parts(contract)
    if strike is None or opt_type not in ("CE", "PE"):
        return {"ok": False, "error": f"Cannot parse strike/option type from `{contract}`."}
    sec_id, seg, trd_sym = adapter.resolve_option_security_id(index_key, expiry, strike, opt_type)
    if not sec_id:
        return {"ok": False, "error": f"Could not resolve Dhan securityId for `{contract}` ({expiry})."}
    qty = int(lots) * int(lot_size)
    res = adapter.place_option_order(
        security_id=sec_id,
        exchange_segment=seg,
        transaction_type="BUY",
        quantity=qty,
        order_type=order_type,
        product_type=product_type,
        price=opt_ltp,
    )
    if not res.get("ok"):
        return res
    order_id = res["order_id"]
    st_info = adapter.get_order_status(order_id)
    fill_px = float(st_info.get("traded_price") or 0.0) if st_info.get("ok") else 0.0
    return {
        "ok": True,
        "order_id": order_id,
        "security_id": sec_id,
        "exchange_segment": seg,
        "trading_symbol": trd_sym,
        "fill_price": fill_px if fill_px > 0 else float(opt_ltp),
    }


def _execute_dhan_exit(
    adapter: Optional[DhanBrokerAdapter],
    row: pd.Series,
    qty: int,
    order_type: str = "MARKET",
    product_type: str = "INTRADAY",
) -> tuple[bool, str, float]:
    if adapter is None:
        return False, "Dhan adapter unavailable", 0.0
    sec_id = str(row.get("security_id") or "").strip()
    seg = str(row.get("exchange_segment") or "").strip()
    idx_k = str(row.get("index_key") or "")
    expiry = str(row.get("expiry") or "")
    contract = str(row.get("option_contract") or "")
    if not sec_id or not seg:
        strike, opt_type = _parse_contract_parts(contract)
        if strike is not None and opt_type in ("CE", "PE"):
            sec_id_r, seg_r, _ = adapter.resolve_option_security_id(idx_k, expiry, strike, opt_type)
            sec_id = sec_id_r or ""
            seg = seg_r or seg
    if not sec_id or not seg:
        return False, f"Missing securityId for {contract}", 0.0

    res = adapter.place_option_order(
        security_id=sec_id,
        exchange_segment=seg,
        transaction_type="SELL",
        quantity=int(qty),
        order_type=order_type,
        product_type=product_type,
    )
    if not res.get("ok"):
        return False, str(res.get("error") or "Dhan SELL rejected"), 0.0
    oid = res["order_id"]
    st_info = adapter.get_order_status(oid)
    fill_px = float(st_info.get("traded_price") or 0.0) if st_info.get("ok") else 0.0
    return True, f"Order {oid}", fill_px


@st.cache_data(ttl=60, show_spinner=False)
def load_market_bundle(
    index_key: str,
    ltf: str,
    htf: str,
    data_mode: str,
    selected_expiry: Optional[str],
    cache_bucket: int,
):
    """Fetch LTF OHLCV, HTF OHLCV, Daily OHLCV, and Option Chain for selected provider."""
    _ = cache_bucket
    if data_mode == "Demo / Offline":
        ltf_res = generate_demo_ohlcv(index_key, timeframe=ltf)
        htf_res = generate_demo_ohlcv(index_key, timeframe=htf)
        daily_res = generate_demo_ohlcv(index_key, timeframe="1d")
        spot = float(ltf_res.df["close"].iloc[-1])
        oc_res = generate_demo_option_chain(index_key, spot_price=spot, expiry=selected_expiry)
        return ltf_res, htf_res, daily_res, oc_res

    if data_mode in ("Broker API (DhanHQ)", "Broker API (Zerodha Kite)"):
        broker_key = "dhan" if "Dhan" in data_mode else "kite"
        try:
            mkt, oc_prov = get_providers(mode=broker_key, allow_demo_fallback=True)
            ltf_res = mkt.fetch_ohlcv(index_key, timeframe=ltf)
            htf_res = mkt.fetch_ohlcv(index_key, timeframe=htf)
            daily_res = ltf_res if ltf == "1d" else mkt.fetch_ohlcv(index_key, timeframe="1d")
            spot = float(ltf_res.df["close"].iloc[-1]) if not ltf_res.df.empty else INDICES[index_key].default_spot
            oc_res = oc_prov.fetch_option_chain(index_key, expiry=selected_expiry, spot_override=spot)
            return ltf_res, htf_res, daily_res, oc_res
        except Exception as exc:
            mkt = YahooMarketDataProvider(allow_demo_fallback=True)
            oc_prov = NSEOptionChainProvider(allow_demo_fallback=True)
            ltf_res = mkt.fetch_ohlcv(index_key, timeframe=ltf)
            htf_res = mkt.fetch_ohlcv(index_key, timeframe=htf)
            daily_res = ltf_res if ltf == "1d" else mkt.fetch_ohlcv(index_key, timeframe="1d")
            spot = float(ltf_res.df["close"].iloc[-1]) if not ltf_res.df.empty else INDICES[index_key].default_spot
            oc_res = oc_prov.fetch_option_chain(index_key, expiry=selected_expiry, spot_override=spot)
            ltf_res.note = f"Broker API fallback ({exc}); using public feed."
            return ltf_res, htf_res, daily_res, oc_res

    mkt = YahooMarketDataProvider(allow_demo_fallback=True)
    oc_prov = NSEOptionChainProvider(allow_demo_fallback=True)

    ltf_res = mkt.fetch_ohlcv(index_key, timeframe=ltf)
    htf_res = mkt.fetch_ohlcv(index_key, timeframe=htf)
    daily_res = ltf_res if ltf == "1d" else mkt.fetch_ohlcv(index_key, timeframe="1d")

    spot = float(ltf_res.df["close"].iloc[-1]) if not ltf_res.df.empty else INDICES[index_key].default_spot
    oc_res = oc_prov.fetch_option_chain(index_key, expiry=selected_expiry, spot_override=spot)
    return ltf_res, htf_res, daily_res, oc_res


@st.cache_data(ttl=60, show_spinner=False)
def load_nse_overview(data_mode: str, cache_bucket: int) -> Optional[NSEMarketOverview]:
    """Fetch official NSE /api/allIndices snapshot (Spot, Breadth, India VIX)."""
    _ = cache_bucket
    if data_mode == "Demo / Offline":
        return None
    try:
        return NSEMarketClient().fetch_market_overview()
    except Exception:
        return None


@st.cache_data(ttl=90, show_spinner=False)
def load_nse_oi_spurts(data_mode: str, cache_bucket: int) -> pd.DataFrame:
    """Fetch official NSE F&O Open Interest spurts."""
    _ = cache_bucket
    if data_mode == "Demo / Offline":
        return pd.DataFrame()
    try:
        return NSEMarketClient().fetch_oi_spurts(limit=15)
    except Exception:
        return pd.DataFrame()


def run_full_analysis(
    index_key: str,
    ltf: str,
    htf: str,
    data_mode: str,
    selected_expiry: Optional[str],
    swing_len: int,
    fvg_atr_ratio: float,
    reset_cvd_daily: bool,
    zone_tol_pct: float,
    cache_bucket: int = 0,
) -> Dict:
    """Run all technical, ICT/SMC, CVD, and Option Chain engines for one index."""
    ltf_res, htf_res, daily_res, oc_res = load_market_bundle(
        index_key, ltf, htf, data_mode, selected_expiry, cache_bucket
    )
    df = ltf_res.df
    spot = float(df["close"].iloc[-1]) if not df.empty else oc_res.spot_price

    ltf_struct = analyze_market_structure(df, left=swing_len, right=swing_len)
    htf_struct = analyze_market_structure(htf_res.df, left=swing_len, right=swing_len)
    sr = analyze_support_resistance(df, swings=ltf_struct.swings, daily_df=daily_res.df)
    smc = analyze_smc_blocks(
        df,
        structure_events=ltf_struct.events,
        min_fvg_atr_ratio=fvg_atr_ratio,
    )
    cvd = compute_cvd(df, reset_daily=reset_cvd_daily)
    oc_metrics = analyze_option_chain(oc_res)
    confluence = evaluate_confluence(
        spot=spot,
        ltf_structure=ltf_struct,
        htf_structure=htf_struct,
        sr=sr,
        smc=smc,
        cvd=cvd,
        oc_metrics=oc_metrics,
        zone_tolerance_pct=zone_tol_pct,
        index_key=index_key,
        df=df,
    )

    return {
        "ltf_res": ltf_res,
        "htf_res": htf_res,
        "daily_res": daily_res,
        "oc_res": oc_res,
        "spot": spot,
        "ltf_struct": ltf_struct,
        "htf_struct": htf_struct,
        "sr": sr,
        "smc": smc,
        "cvd": cvd,
        "oc_metrics": oc_metrics,
        "confluence": confluence,
    }


def _bias_color(bias: str) -> str:
    if "BULLISH" in bias:
        return "🟢"
    if "BEARISH" in bias:
        return "🔴"
    return "🟡"


# --- Sidebar Controls ---
with st.sidebar:
    role_badge = "👑 Admin" if current_user.is_admin else "👤 Trader"
    st.markdown(f"**{current_user.name}** ({role_badge})")
    st.caption(f"{current_user.email} • `{current_user.provider}`")
    if is_google_oidc_configured():
        if st.button("🚪 Logout", width="stretch"):
            DB.record_user_activity(
                session_id=st.session_state["session_id"],
                user_email=current_user.email,
                user_name=current_user.name,
                auth_provider=current_user.provider,
                event_type="LOGOUT",
                detail="User logged out",
            )
            st.logout()
    st.divider()
    st.title("⚙️ Trading Setup")
    index_key = st.selectbox(
        "Indian Index",
        options=list(INDICES.keys()),
        format_func=lambda k: f"{k} — {INDICES[k].display_name}",
    )
    col_tf1, col_tf2 = st.columns(2)
    with col_tf1:
        ltf = st.selectbox("Execution TF", options=["1m", "5m", "15m", "1h", "1d"], index=1)
    with col_tf2:
        htf = st.selectbox("HTF Bias TF", options=["5m", "15m", "1h", "1d"], index=2)

    window_mode = st.selectbox(
        "Chart Zoom Window",
        options=["Last 120 Bars", "Today Only", "Last 2 Sessions", "Last 5 Sessions", "All Loaded Bars"],
        index=0 if ltf == "1m" else 2,
        help="Focus on recent candles/sessions so candles stay large and clear with zero overnight gaps.",
    )

    data_mode = st.selectbox(
        "Data Feed Mode",
        options=[
            "Live Public (NSE + Yahoo)",
            "Broker API (DhanHQ)",
            "Broker API (Zerodha Kite)",
            "Demo / Offline",
        ],
        index=0,
        help="Public mode uses NSE v3 + Yahoo Finance. Switch to DhanHQ/Kite after setting keys in .env or Streamlit secrets.",
    )

    refresh_choice = st.selectbox(
        "Chart Auto-Refresh",
        options=["Off (Manual)", "Every 15s", "Every 30s", "Every 60s", "Every 3m"],
        index=2,
        help="Refreshes ONLY the Chart & Setup tab automatically; other tabs stay undisturbed.",
    )
    refresh_seconds = {
        "Off (Manual)": None,
        "Every 15s": 15,
        "Every 30s": 30,
        "Every 60s": 60,
        "Every 3m": 180,
    }[refresh_choice]

    if st.button("🔄 Refresh Chart & Plan Only", width="stretch"):
        st.session_state["chart_nonce"] += 1

    st.divider()
    st.subheader("🛡️ Risk & Position Sizing")
    capital_inr = st.number_input("Trading Capital (₹)", min_value=10000, max_value=50000000, value=100000, step=10000)
    c_r1, c_r2 = st.columns(2)
    with c_r1:
        risk_pct = st.number_input("Risk / Trade (%)", min_value=0.25, max_value=5.0, value=1.0, step=0.25)
    with c_r2:
        daily_max_loss_pct = st.number_input("Max Daily Loss (%)", min_value=1.0, max_value=10.0, value=3.0, step=0.5)
    auto_manage_sl_tgt = st.checkbox(
        "Auto-Manage SL / Trail SL / T2 / 15:20 EOD",
        value=True,
        help="Progressively trails SL (50% risk cut at 50% T1, Breakeven at 75% T1, Profit Lock at T1, T1 Lock mid-runner), closes at SL/T2/15:20 IST, and sends 5m P&L Telegram updates.",
    )
    auto_exec_paper = st.checkbox(
        "Auto-Log Triggered Setups as Paper Trades",
        value=False,
        help="When checked, valid BUY CE/PE setup triggers automatically open a tracked PAPER_OPEN position (max 1 active trade per index).",
    )

    st.divider()
    st.subheader("⚡ Trading Execution Mode")
    dhan_cid_eff = (st.session_state.get("dhan_client_override") or get_config_value("DHAN_CLIENT_ID")).strip()
    dhan_tok_eff = (st.session_state.get("dhan_token_override") or get_config_value("DHAN_ACCESS_TOKEN")).strip()
    dhan_adapter_active: Optional[DhanBrokerAdapter] = (
        DhanBrokerAdapter(dhan_cid_eff, dhan_tok_eff) if (dhan_cid_eff and dhan_tok_eff) else None
    )
    live_trading_armed = False
    dhan_health: Dict = {"ok": False}
    dhan_order_type = "MARKET"
    dhan_product_type = "INTRADAY"

    if not current_user.is_admin:
        st.info("🟡 **Paper Trading Only** — Live broker execution is restricted to authorized Admins.")
    else:
        enable_live_ui = st.toggle(
            "🔴 Enable Live Trading (DhanHQ Account)",
            value=False,
            key="live_trading_toggle",
            help="OFF = Safe Paper Trading only. Turn ON and confirm below to place real F&O orders via DhanHQ v2.",
        )
        if enable_live_ui:
            c_dh1, c_dh2 = st.columns([2.2, 1])
            with c_dh2:
                if st.button("🔄 Check", key="recheck_dhan_tok"):
                    st.session_state.setdefault("dhan_health_nonce", 0)
                    st.session_state["dhan_health_nonce"] += 1
            dhan_health = check_dhan_health_cached(
                dhan_cid_eff,
                dhan_tok_eff,
                int(st.session_state.get("dhan_health_nonce", 0)),
            )
            with c_dh1:
                if dhan_health.get("ok"):
                    st.success(
                        f"🟢 Dhan Live Connected (`{dhan_health.get('client_id')}`)\n\n"
                        f"Avail Margin: **₹{dhan_health.get('available_balance', 0):,.0f}** • "
                        f"Validity: `{dhan_health.get('token_validity', '24h')}`"
                    )
                else:
                    st.error(f"🔴 Dhan Token Invalid/Expired: {dhan_health.get('error', 'Configure Secrets')}")

            with st.expander("🔑 Renew 24h Dhan Token (Optional Session Override)", expanded=not dhan_health.get("ok")):
                new_cid = st.text_input("Dhan Client ID", value=dhan_cid_eff, key="dhan_cid_in")
                new_tok = st.text_input("Dhan Access Token (24h)", value=dhan_tok_eff, type="password", key="dhan_tok_in")
                if st.button("💾 Apply Dhan Credentials for Session", width="stretch"):
                    st.session_state["dhan_client_override"] = new_cid.strip()
                    st.session_state["dhan_token_override"] = new_tok.strip()
                    st.session_state["dhan_health_nonce"] = int(st.session_state.get("dhan_health_nonce", 0)) + 1
                    st.rerun()

            col_dp1, col_dp2 = st.columns(2)
            with col_dp1:
                dhan_product_type = st.selectbox("Product", options=["INTRADAY", "MARGIN"], index=0, key="dhan_prod")
            with col_dp2:
                dhan_order_type = st.selectbox("Order Type", options=["MARKET", "LIMIT"], index=0, key="dhan_ord_type")

            confirm_live = st.checkbox(
                "☑️ Confirm REAL-MONEY orders on my Dhan account",
                value=False,
                key="confirm_live_dhan_orders",
            )
            live_trading_armed = bool(dhan_adapter_active is not None and dhan_health.get("ok") and confirm_live)
            if not live_trading_armed:
                st.warning("Live switch is ON, but still **Paper Mode** until Dhan token passes & confirmation box is checked.")
        else:
            st.caption("🟡 **Paper Trading Mode Active** — Toggle above only when ready to trade live with Dhan.")

    st.divider()
    st.subheader("🚨 Auto-Trigger Alerts")
    trigger_threshold = st.slider(
        "Min Confluence Score to Trigger (±)",
        min_value=30,
        max_value=85,
        value=50,
        step=5,
    )
    enable_macos_notify = st.checkbox("macOS Desktop Notification", value=True)
    enable_sound = st.checkbox("Alert Sound Chime", value=False)
    _resolved_tok, _resolved_cid = resolve_telegram_credentials(
        st.session_state.get("tg_token_input", ""),
        st.session_state.get("tg_chat_input", ""),
    )
    tg_configured = bool(_resolved_tok and _resolved_cid)
    enable_telegram = st.checkbox(
        "Telegram Alerts & 5m Trade Updates",
        value=tg_configured,
        help="Automatically enabled once Bot Token and Chat/Channel ID are linked via Secrets or Guide tab.",
    )

    st.divider()
    st.subheader("SMC & Indicator Tuning")
    swing_len = st.slider("Swing Pivot Lookback (bars)", min_value=2, max_value=6, value=3)
    fvg_atr_ratio = st.slider("Min FVG Size (ATR ratio)", min_value=0.05, max_value=0.60, value=0.15, step=0.05)
    zone_tol_pct = st.slider("Zone Confluence Tolerance (%)", min_value=0.05, max_value=0.50, value=0.15, step=0.05)
    reset_cvd_daily = st.checkbox("Reset CVD Each Trading Day (09:15 IST)", value=True)

    st.divider()
    st.subheader("Chart Overlays")
    show_options = {
        "swings": st.checkbox("Swing Highs / Lows (HH/HL/LH/LL)", value=True),
        "structure_events": st.checkbox("BOS & CHoCH Breaks", value=True),
        "fvg": st.checkbox("Fair Value Gaps (FVG / IFVG)", value=True),
        "order_blocks": st.checkbox("Order Blocks (OB)", value=True),
        "breaker_blocks": st.checkbox("Breaker Blocks (BB)", value=True),
        "sr_levels": st.checkbox("Key S/R (PDH/PDL/PWH/PWL/ORB)", value=True),
        "oi_walls": st.checkbox("Option Chain OI Walls", value=True),
    }


def _build_bundle(bucket: int, chosen_expiry: Optional[str]) -> Dict:
    return run_full_analysis(
        index_key=index_key,
        ltf=ltf,
        htf=htf,
        data_mode=data_mode,
        selected_expiry=chosen_expiry,
        swing_len=swing_len,
        fvg_atr_ratio=fvg_atr_ratio,
        reset_cvd_daily=reset_cvd_daily,
        zone_tol_pct=zone_tol_pct,
        cache_bucket=bucket,
    )


# Initial static load for header + non-auto-refreshing tabs (Tabs 2–8 refresh independently!)
static_bucket = int(time.time() // 60)
selected_expiry = st.session_state.get(f"expiry_{index_key}")
bundle = _build_bundle(static_bucket, selected_expiry)

# Record initial session login / index view in backend
if not st.session_state.get("session_login_logged"):
    st.session_state["session_login_logged"] = True
    DB.record_user_activity(
        session_id=st.session_state["session_id"],
        user_email=current_user.email,
        user_name=current_user.name,
        auth_provider=current_user.provider,
        event_type="LOGIN",
        detail=f"Opened {index_key} ({ltf})",
        last_index=index_key,
        last_timeframe=ltf,
    )
elif (
    st.session_state.get("last_tracked_index") != index_key
    or st.session_state.get("last_tracked_tf") != ltf
):
    DB.record_user_activity(
        session_id=st.session_state["session_id"],
        user_email=current_user.email,
        user_name=current_user.name,
        auth_provider=current_user.provider,
        event_type="INDEX_CHANGE",
        detail=f"Switched to {index_key} ({ltf})",
        last_index=index_key,
        last_timeframe=ltf,
    )
st.session_state["last_tracked_index"] = index_key
st.session_state["last_tracked_tf"] = ltf

avail_expiries = bundle["oc_res"].available_expiries
if avail_expiries:
    col_top1, col_top2 = st.columns([3.5, 1.2])
    with col_top1:
        st.markdown(f"## 📊 {INDICES[index_key].display_name} ({index_key}) — Production Options Setup")
    with col_top2:
        chosen_exp = st.selectbox(
            "Option Expiry",
            options=avail_expiries,
            index=avail_expiries.index(bundle["oc_res"].expiry)
            if bundle["oc_res"].expiry in avail_expiries
            else 0,
        )
        if chosen_exp != selected_expiry:
            st.session_state[f"expiry_{index_key}"] = chosen_exp
            selected_expiry = chosen_exp
            bundle = _build_bundle(static_bucket, chosen_exp)
else:
    st.markdown(f"## 📊 {INDICES[index_key].display_name} ({index_key}) — Production Options Setup")

cfg = INDICES[index_key]
daily_pnl = DB.get_daily_pnl()

tab_labels = [
    "🕯️ Chart & Setup Confluence",
    "⛓️ Option Chain, OI & PCR",
    "🧪 Walk-Forward Backtester",
    "📒 Trade Journal & OI History",
    "🧭 All-Index Scanner",
    "🌍 Pre-Market & US Futures",
    "📘 Production, Auth & Cloud Guide",
]
if current_user.is_admin:
    tab_labels.append("👑 Admin Insights")

tabs = st.tabs(tab_labels)
tab1, tab2, tab3, tab4, tab5, tab7, tab6 = tabs[:7]
tab_admin = tabs[7] if current_user.is_admin else None


def render_live_chart_tab() -> None:
    """Only this Tab 1 block auto-refreshes on timer (Chart, Trend, Checklist & Trade Plan only)."""
    live_bucket = int(time.time() // max(15, refresh_seconds or 60)) + int(st.session_state["chart_nonce"]) * 100000
    live_bundle = _build_bundle(live_bucket, st.session_state.get(f"expiry_{index_key}"))

    spot = live_bundle["spot"]
    ltf_struct = live_bundle["ltf_struct"]
    htf_struct = live_bundle["htf_struct"]
    sr = live_bundle["sr"]
    smc = live_bundle["smc"]
    cvd = live_bundle["cvd"]
    oc_res = live_bundle["oc_res"]
    oc_m = live_bundle["oc_metrics"]
    conf = live_bundle["confluence"]

    # Persist live OI snapshot every ~2 minutes for historical PCR tracking
    if oc_res.source in ("nse_live", "dhan_v2"):
        DB.save_oi_snapshot(
            index_key=index_key,
            expiry=oc_res.expiry,
            spot_price=spot,
            pcr_oi=oc_m.pcr_oi,
            near_atm_pcr=oc_m.near_atm_pcr_oi,
            max_pain=oc_m.max_pain,
            total_ce_oi=oc_m.total_ce_oi,
            total_pe_oi=oc_m.total_pe_oi,
            total_ce_chg_oi=oc_m.total_ce_chg_oi,
            total_pe_chg_oi=oc_m.total_pe_chg_oi,
        )

    atm_rows = oc_res.chain[oc_res.chain["strike"] == oc_m.atm_strike]
    est_opt_ltp = 120.0
    if not atm_rows.empty:
        row = atm_rows.iloc[0]
        est_opt_ltp = float(row["pe_ltp"] if conf.score < 0 else row["ce_ltp"]) or 120.0

    eff_lot_size = get_effective_lot_size(index_key, oc_res.expiry)
    cur_daily_pnl = DB.get_daily_pnl()
    risk_plan = compute_risk_plan(
        index_key=index_key,
        capital_inr=float(capital_inr),
        risk_per_trade_pct=float(risk_pct),
        daily_max_loss_pct=float(daily_max_loss_pct),
        daily_pnl_inr=cur_daily_pnl,
        spot=spot,
        invalidation_level=conf.invalidation_level,
        option_ltp=est_opt_ltp,
        expiry=oc_res.expiry,
    )

    if risk_plan.trading_halted:
        st.error(f"🛑 **DAILY RISK GUARDRAIL:** {risk_plan.halt_reason}")

    tg_sender = (
        (
            lambda txt: send_telegram_message(
                st.session_state.get("tg_token_input", ""),
                st.session_state.get("tg_chat_input", ""),
                txt,
            )
        )
        if enable_telegram
        else None
    )

    # Fetch live spot & expiry-exact option chains for active PAPER_OPEN and SIGNAL rows
    open_df_live = DB.get_open_paper_trades()
    sig_df_live = DB.get_open_signals()
    active_all_live = pd.concat([open_df_live, sig_df_live], ignore_index=True) if (not open_df_live.empty or not sig_df_live.empty) else pd.DataFrame()
    live_spot_map: Dict[str, float] = {index_key: spot}
    live_chain_map: Dict[object, pd.DataFrame] = {index_key: oc_res.chain}
    if oc_res.expiry:
        live_chain_map[(index_key, oc_res.expiry)] = oc_res.chain
    if not active_all_live.empty:
        needed_pairs = set()
        for _, arow in active_all_live.iterrows():
            ok_idx = str(arow.get("index_key", ""))
            ok_exp = str(arow.get("expiry") or "")
            if ok_idx in INDICES:
                needed_pairs.add((ok_idx, ok_exp or None))
        for ok_idx, ok_exp in needed_pairs:
            if ok_idx in live_spot_map and (ok_exp is None or (ok_idx, ok_exp) in live_chain_map):
                continue
            try:
                sub_live = run_full_analysis(
                    index_key=ok_idx, ltf=ltf, htf=htf, data_mode=data_mode, selected_expiry=ok_exp,
                    swing_len=swing_len, fvg_atr_ratio=fvg_atr_ratio, reset_cvd_daily=reset_cvd_daily,
                    zone_tol_pct=zone_tol_pct, cache_bucket=live_bucket,
                )
                live_spot_map[ok_idx] = sub_live["spot"]
                live_chain_map[ok_idx] = sub_live["oc_res"].chain
                if sub_live["oc_res"].expiry:
                    live_chain_map[(ok_idx, sub_live["oc_res"].expiry)] = sub_live["oc_res"].chain
            except Exception:
                pass

    # Silently resolve stale/expired SIGNAL rows before evaluating new setups
    resolve_open_signals(DB, live_spot_map, live_chain_map)

    broker_exit_cb = (
        (
            lambda r, q: _execute_dhan_exit(
                dhan_adapter_active,
                r,
                q,
                order_type=dhan_order_type,
                product_type=dhan_product_type,
            )
        )
        if live_trading_armed and dhan_adapter_active is not None
        else None
    )

    if live_trading_armed:
        st.error(
            f"🔴 **LIVE TRADING ARMED (Dhan Account `{dhan_health.get('client_id')}` • Avail ₹{dhan_health.get('available_balance', 0):,.0f})** "
            "— Real orders enabled for Admin execution & auto SL/Target exits."
        )
    else:
        st.info("📝 **EXECUTION MODE: PAPER TRADING ONLY** (Safe default — enable Live Dhan switch in Sidebar to trade with broker account).")

    if not open_df_live.empty:
        managed_events = manage_open_trades(
            db=DB,
            spot_map=live_spot_map,
            chain_map=live_chain_map,
            send_fn=tg_sender,
            auto_close_enabled=auto_manage_sl_tgt,
            is_demo=(data_mode == "Demo / Offline"),
            broker_exit_fn=broker_exit_cb,
        )
        for ev in managed_events:
            if ev.event_type in ("SL_HIT", "TARGET_HIT", "EOD_CLOSE", "TRAIL_HALF", "TRAIL_BE", "T1", "TRAIL_RUN", "T1_TRAIL"):
                st.info(f"🛡️ **Trade #{ev.trade_id} ({ev.contract}) — {ev.event_type}:** {ev.detail}")

    latest_bar_ts = str(live_bundle["ltf_res"].df.index[-1]) if not live_bundle["ltf_res"].df.empty else "na"
    alert = evaluate_trigger(
        index_key=index_key,
        timeframe=ltf,
        spot=spot,
        bar_timestamp=latest_bar_ts,
        confluence=conf,
        threshold=trigger_threshold,
        lots=risk_plan.recommended_lots,
    )
    opt_contract = conf.trade_plan.contract if conf.trade_plan else f"{index_key} {oc_m.atm_strike:.0f} {'CE' if conf.score >= 0 else 'PE'}"
    if alert is not None:
        alert_dir = "BULLISH" if alert.score >= 0 else "BEARISH"
        lock_state = DB.has_active_setup_or_trade(index_key, direction=alert_dir, signal_cooldown_minutes=60)
        if lock_state == "ACTIVE_TRADE":
            st.info(
                f"🔒 **{index_key} Setup Ready ({alert.action} {opt_contract}, Score {alert.score:+d})** — "
                "New trigger locked because an active `PAPER_OPEN` trade is already being managed until SL/Target/Close."
            )
        elif lock_state == "ACTIVE_SIGNAL":
            st.info(
                f"✅ **Active Setup Already Monitored ({alert.action} {opt_contract}, Score {alert.score:+d})** — "
                f"Entry: `{alert.entry_zone}` | SL: `{alert.invalidation or 'N/A'}` | T1: `{alert.target or 'N/A'}` (duplicate bar triggers suppressed)."
            )
        else:
            inserted = DB.record_signal(
                bar_key=alert.bar_key,
                index_key=alert.index_key,
                timeframe=alert.timeframe,
                bias=alert.bias,
                score=alert.score,
                spot_entry=alert.spot,
                entry_zone=alert.entry_zone,
                stop_loss=alert.invalidation,
                target=alert.target,
                lots=risk_plan.recommended_lots,
                option_contract=opt_contract,
                option_entry_price=est_opt_ltp,
                status="SIGNAL",
                action=alert.action,
                target_2=alert.target_2,
                risk_reward=alert.risk_reward,
                expiry=oc_res.expiry,
                lot_size=eff_lot_size,
            )
            if inserted and alert.bar_key not in st.session_state["seen_trigger_keys"]:
                st.session_state["seen_trigger_keys"].add(alert.bar_key)
                dispatch_notifications(
                    alert,
                    enable_macos_notify=enable_macos_notify,
                    enable_sound=enable_sound,
                    enable_telegram=False,
                )
            if tg_sender is not None:
                notify_setup_signal(DB, alert, send_fn=tg_sender, cooldown_seconds=900)

            if (
                auto_exec_paper
                and not risk_plan.trading_halted
                and not DB.has_recent_open_paper_trade(index_key, opt_contract, max_age_seconds=900)
            ):
                auto_key = f"AUTO_PAPER|{alert.bar_key}"
                if DB.record_signal(
                    bar_key=auto_key,
                    index_key=alert.index_key,
                    timeframe=alert.timeframe,
                    bias=alert.bias,
                    score=alert.score,
                    spot_entry=alert.spot,
                    entry_zone=alert.entry_zone,
                    stop_loss=alert.invalidation,
                    target=alert.target,
                    lots=risk_plan.recommended_lots,
                    option_contract=opt_contract,
                    option_entry_price=est_opt_ltp,
                    status="PAPER_OPEN",
                    notes="Auto-executed on setup trigger",
                    action=alert.action,
                    target_2=alert.target_2,
                    risk_reward=alert.risk_reward,
                    expiry=oc_res.expiry,
                    lot_size=eff_lot_size,
                ):
                    auto_row = DB.get_trade_by_bar_key(auto_key)
                    if auto_row:
                        notify_trade_executed(
                            db=DB,
                            trade_id=int(auto_row["id"]),
                            index_key=alert.index_key,
                            timeframe=alert.timeframe,
                            contract=opt_contract,
                            action=alert.action,
                            lots=risk_plan.recommended_lots,
                            spot_entry=alert.spot,
                            opt_entry=est_opt_ltp,
                            stop_loss=alert.invalidation,
                            target_1=alert.target,
                            target_2=alert.target_2,
                            risk_reward=alert.risk_reward,
                            max_risk_inr=risk_plan.max_risk_inr,
                            score=alert.score,
                            bias=alert.bias,
                            send_fn=tg_sender,
                            expiry=oc_res.expiry,
                            lot_size=eff_lot_size,
                        )

            banner_msg = (
                f"🚨 **SETUP TRIGGERED ({alert.bias}, Score {alert.score:+d})** — "
                f"{alert.index_key} {alert.timeframe} @ {alert.spot:.2f} | "
                f"Entry Zone: `{alert.entry_zone}` | SL Ref: `{alert.invalidation or 'N/A'}` | "
                f"Target: `{alert.target or 'N/A'}` | Suggested: `{risk_plan.recommended_lots} lot(s) ({risk_plan.quantity} qty) {opt_contract}`"
            )
            if alert.score > 0:
                st.success(banner_msg)
            else:
                st.error(banner_msg)
    elif abs(conf.score) >= trigger_threshold and conf.trigger_status_note:
        st.warning(
            f"⏳ **BIAS {conf.bias} (Score {conf.score:+d}) — NOT TRIGGERED YET:** {conf.trigger_status_note}"
        )

    notices = [n for n in (live_bundle["ltf_res"].note, oc_res.note) if n]
    if notices:
        st.info(" | ".join(notices))

    # Live KPI Strip (with India VIX & NSE Breadth)
    nse_ov = load_nse_overview(data_mode, live_bucket)
    nse_snap = nse_ov.indices.get(index_key) if nse_ov else None
    k1, k2, k3, k4, k5, k6, k7 = st.columns(7)
    display_spot = nse_snap.last if (nse_snap and nse_snap.last > 0) else (oc_res.spot_price if oc_res.source == "nse_live" else spot)
    spot_delta = f"{nse_snap.pct_change:+.2f}% | ATM {oc_m.atm_strike:.0f}" if nse_snap else f"ATM {oc_m.atm_strike:.0f}"
    k1.metric("Spot Price", f"{display_spot:,.2f}", spot_delta)
    k2.metric(
        "Confluence Bias",
        f"{_bias_color(conf.bias)} {conf.bias}",
        f"Score: {conf.score:+d} / 100",
    )
    k3.metric(
        f"Structure ({ltf} / {htf})",
        f"{ltf_struct.trend}",
        f"HTF: {htf_struct.trend}",
    )
    k4.metric(
        "PCR (OI / Near-ATM)",
        f"{oc_m.pcr_oi:.2f}",
        f"Near-ATM: {oc_m.near_atm_pcr_oi:.2f}",
    )
    k5.metric(
        "Max Pain / Straddle",
        f"{oc_m.max_pain:.0f}",
        f"Straddle: ₹{oc_m.atm_straddle_price:.1f}",
    )
    k6.metric(
        "CVD Flow",
        f"{cvd.cvd_trend}",
        f"{cvd.divergence if cvd.divergence != 'NONE' else live_bundle['ltf_res'].volume_source}",
    )
    vix_val = f"{nse_ov.india_vix:.2f}" if (nse_ov and nse_ov.india_vix is not None) else "N/A"
    vix_delta = (
        f"{nse_ov.india_vix_chg_pct:+.2f}% | {nse_snap.advances}A/{nse_snap.declines}D"
        if (nse_ov and nse_ov.india_vix_chg_pct is not None and nse_snap)
        else (f"{nse_snap.advances}A/{nse_snap.declines}D" if nse_snap else "NSE Live")
    )
    k7.metric("India VIX / Breadth", vix_val, vix_delta)

    if conf.plain_english:
        with st.expander("🗣️ Plain-English Market Read (Simple Summary)", expanded=True):
            pe1, pe2 = st.columns(2)
            with pe1:
                st.markdown(f"**📈 Chart Structure & Zones:** {conf.plain_english.get('Chart Structure & Zones', '')}")
                st.markdown(f"**📊 CVD & Bar Delta:** {conf.plain_english.get('CVD & Bar Delta', '')}")
            with pe2:
                st.markdown(f"**⛓️ Option Chain & PCR:** {conf.plain_english.get('Option Chain & PCR', '')}")
                st.markdown(f"**🎯 Simple Gameplan:** {conf.plain_english.get('Simple Gameplan', '')}")

    vol_feed_lbl = live_bundle["ltf_res"].volume_source
    div_lbl = f" • {cvd.divergence}" if cvd.divergence != "NONE" else ""
    refresh_badge = f"Auto-refresh: {refresh_choice} (this tab only) • Volume: {vol_feed_lbl}{div_lbl} • Updated {datetime.now().strftime('%H:%M:%S')}"
    st.caption(
        f"💡 {refresh_badge} | Drag to pan • Scroll to zoom • Top-right toolbar: Draw lines/boxes & Eraser"
    )
    fig_master = create_master_chart(
        df=live_bundle["ltf_res"].df,
        title=f"{cfg.display_name} ({ltf}) — {window_mode} | Structure, FVG, OB, Breaker, S/R & OI Walls",
        structure=ltf_struct,
        sr=sr,
        smc=smc,
        cvd=cvd,
        oc_metrics=oc_m,
        show_options=show_options,
        window_mode=window_mode,
    )
    st.plotly_chart(fig_master, width="stretch", theme=None, config=PLOTLY_CHART_CONFIG)

    c_left, c_right = st.columns([1.2, 1])

    with c_left:
        st.subheader("✅ Setup Confluence Checklist")
        chk_df = pd.DataFrame(
            [
                {
                    "Factor": item.factor,
                    "Signal": f"{_bias_color(item.signal)} {item.signal}",
                    "Score": f"{item.points:+d}",
                    "Details": item.detail,
                }
                for item in conf.checklist
            ]
        )
        st.dataframe(chk_df, width="stretch", hide_index=True)

        st.subheader("🎯 Precise Trade Plan & Risk Sizing")
        tp = conf.trade_plan
        st.markdown(conf.option_plan)
        p1, p2, p3, p4, p5 = st.columns(5)
        p1.metric("Action", tp.action if tp else "NO TRADE", tp.contract if tp else "")
        p2.metric("Entry Zone", conf.key_entry_zone)
        p3.metric("Hard Spot SL", f"{conf.invalidation_level:.2f}" if conf.invalidation_level else "N/A")
        p4.metric("Target 1", f"{conf.target_level:.2f}" if conf.target_level else "N/A", f"R:R 1:{tp.risk_reward:.2f}" if tp and tp.risk_reward else "")
        p5.metric("Target 2", f"{tp.target_2:.2f}" if tp and tp.target_2 else "N/A")

        r1, r2, r3, r4 = st.columns(4)
        r1.metric("Suggested Lots", f"{risk_plan.recommended_lots} ({risk_plan.quantity} qty)")
        r2.metric("Est. Option SL", f"~{risk_plan.est_option_sl_points:.1f} pts")
        r3.metric("Max Risk / Trade", f"₹{risk_plan.max_risk_inr:,.0f}")
        r4.metric("Est. Charges (RT)", f"₹{risk_plan.est_roundtrip_charges_inr:,.0f}")

        def _save_and_notify_trade(
            exec_mode: str,
            status_val: str,
            opt_entry_px: float,
            note_txt: str,
            order_id_val: str = "",
            sec_id_val: str = "",
            exch_seg_val: str = "",
        ) -> None:
            manual_key = f"{exec_mode}|{index_key}|{ltf}|{datetime.now().strftime('%Y%m%d%H%M%S')}"
            DB.record_signal(
                bar_key=manual_key,
                index_key=index_key,
                timeframe=ltf,
                bias=conf.bias,
                score=conf.score,
                spot_entry=spot,
                entry_zone=conf.key_entry_zone,
                stop_loss=conf.invalidation_level,
                target=conf.target_level,
                lots=risk_plan.recommended_lots,
                option_contract=opt_contract,
                option_entry_price=opt_entry_px,
                status=status_val,
                notes=note_txt,
                action=tp.action if tp else "",
                target_2=tp.target_2 if tp else None,
                risk_reward=tp.risk_reward if tp else None,
                expiry=oc_res.expiry,
                lot_size=eff_lot_size,
                execution_mode=exec_mode,
                broker_order_id=order_id_val,
                security_id=sec_id_val,
                exchange_segment=exch_seg_val,
            )
            logged_row = DB.get_trade_by_bar_key(manual_key)
            tg_ok = False
            if logged_row and tg_sender is not None:
                tg_ok = notify_trade_executed(
                    db=DB,
                    trade_id=int(logged_row["id"]),
                    index_key=index_key,
                    timeframe=ltf,
                    contract=opt_contract,
                    action=tp.action if tp else ("BUY CE" if conf.score >= 0 else "BUY PE"),
                    lots=risk_plan.recommended_lots,
                    spot_entry=spot,
                    opt_entry=opt_entry_px,
                    stop_loss=conf.invalidation_level,
                    target_1=conf.target_level,
                    target_2=tp.target_2 if tp else None,
                    risk_reward=tp.risk_reward if tp else None,
                    max_risk_inr=risk_plan.max_risk_inr,
                    score=conf.score,
                    bias=conf.bias,
                    send_fn=tg_sender,
                    expiry=oc_res.expiry,
                    lot_size=eff_lot_size,
                    mode_label=exec_mode,
                    broker_order_id=order_id_val,
                )
            DB.record_user_activity(
                session_id=st.session_state["session_id"],
                user_email=current_user.email,
                user_name=current_user.name,
                auth_provider=current_user.provider,
                event_type="LIVE_DHAN_TRADE" if exec_mode == "LIVE_DHAN" else "PAPER_TRADE",
                detail=f"{exec_mode} {opt_contract} @ {opt_entry_px:.1f} ({risk_plan.recommended_lots} lots)",
                last_index=index_key,
                last_timeframe=ltf,
            )
            tg_note = " Telegram notification sent!" if tg_ok else ""
            ord_note = f" | Dhan Order ID: `{order_id_val}`" if order_id_val else ""
            st.success(
                f"Executed [{exec_mode}] {opt_contract} @ ₹{opt_entry_px:.1f} "
                f"({risk_plan.recommended_lots} lot(s) / {risk_plan.quantity} qty){ord_note}!{tg_note}"
            )

        if live_trading_armed and dhan_adapter_active is not None:
            btn_live, btn_paper = st.columns(2)
            with btn_live:
                if st.button(f"🔴 Execute LIVE Dhan Order ({risk_plan.recommended_lots}L)", type="primary", width="stretch"):
                    if risk_plan.trading_halted:
                        st.error(f"🛑 Trade blocked: {risk_plan.halt_reason}")
                    elif DB.has_recent_open_paper_trade(index_key, opt_contract, max_age_seconds=90):
                        st.warning(f"⏳ `{opt_contract}` already logged moments ago — duplicate blocked.")
                    else:
                        exec_res = _execute_dhan_entry(
                            dhan_adapter_active,
                            index_key,
                            oc_res.expiry,
                            opt_contract,
                            risk_plan.recommended_lots,
                            eff_lot_size,
                            est_opt_ltp,
                            order_type=dhan_order_type,
                            product_type=dhan_product_type,
                        )
                        if exec_res.get("ok"):
                            _save_and_notify_trade(
                                exec_mode="LIVE_DHAN",
                                status_val="LIVE_OPEN",
                                opt_entry_px=float(exec_res.get("fill_price") or est_opt_ltp),
                                note_txt=f"LIVE Dhan {dhan_product_type} {dhan_order_type} ({exec_res.get('trading_symbol', '')})",
                                order_id_val=str(exec_res["order_id"]),
                                sec_id_val=str(exec_res["security_id"]),
                                exch_seg_val=str(exec_res["exchange_segment"]),
                            )
                        else:
                            st.error(f"🔴 Dhan Order Rejected/Failed: {exec_res.get('error')}")
            with btn_paper:
                if st.button("📝 Log Paper Trade Instead", width="stretch"):
                    if risk_plan.trading_halted:
                        st.error(f"🛑 Trade blocked: {risk_plan.halt_reason}")
                    elif DB.has_recent_open_paper_trade(index_key, opt_contract, max_age_seconds=90):
                        st.warning(f"⏳ `{opt_contract}` was already logged moments ago — duplicate skipped.")
                    else:
                        _save_and_notify_trade("PAPER", "PAPER_OPEN", est_opt_ltp, "Logged manually as Paper trade")
        else:
            if st.button("📝 Log Current Setup as Paper Trade", width="stretch"):
                if risk_plan.trading_halted:
                    st.error(f"🛑 Trade blocked: {risk_plan.halt_reason}")
                elif DB.has_recent_open_paper_trade(index_key, opt_contract, max_age_seconds=90):
                    st.warning(f"⏳ `{opt_contract}` was already logged moments ago — duplicate entry skipped.")
                else:
                    _save_and_notify_trade("PAPER", "PAPER_OPEN", est_opt_ltp, "Logged manually from dashboard")

    with c_right:
        st.subheader("🧱 Active ICT / SMC Zones & Key S/R")
        smc_rows = []
        for bb in smc.active_breaker_blocks[-4:]:
            smc_rows.append(
                {
                    "Type": f"{bb.direction} Breaker",
                    "Zone": f"{bb.bottom:.1f} – {bb.top:.1f}",
                    "Mid / CE": f"{bb.midpoint:.1f}",
                    "Status": bb.status,
                }
            )
        for ob in smc.active_order_blocks[-5:]:
            smc_rows.append(
                {
                    "Type": f"{ob.direction} OB ({ob.reason})",
                    "Zone": f"{ob.bottom:.1f} – {ob.top:.1f}",
                    "Mid / CE": f"{ob.midpoint:.1f}",
                    "Status": ob.status,
                }
            )
        for fvg in smc.active_fvgs[-5:]:
            smc_rows.append(
                {
                    "Type": f"{fvg.direction} FVG",
                    "Zone": f"{fvg.bottom:.1f} – {fvg.top:.1f}",
                    "Mid / CE": f"{fvg.ce:.1f}",
                    "Status": fvg.status,
                }
            )
        if smc_rows:
            st.dataframe(pd.DataFrame(smc_rows), width="stretch", hide_index=True)
        else:
            st.info("No active unmitigated FVG / OB / Breaker zones in the current lookback.")

        st.markdown("**Key Support & Resistance Levels**")
        sr_rows = [
            {
                "Level": lv.name,
                "Price": round(lv.price, 2),
                "Role": lv.kind,
                "Distance": f"{lv.price - spot:+.1f} ({(lv.price - spot)/spot*100:+.2f}%)",
            }
            for lv in sr.levels
        ]
        st.dataframe(pd.DataFrame(sr_rows), width="stretch", hide_index=True, height=230)


# === TAB 1: Live Chart & Setup Confluence (ONLY this tab auto-refreshes!) ===
with tab1:
    if refresh_seconds is not None:
        st.fragment(run_every=refresh_seconds)(render_live_chart_tab)()
    else:
        render_live_chart_tab()

# === TAB 2: Option Chain & OI (Independent Refresh) ===
with tab2:
    oc_hdr1, oc_hdr2 = st.columns([3.5, 1])
    with oc_hdr2:
        if st.button("🔄 Refresh Option Chain", width="stretch", key="refresh_oc_only"):
            st.session_state["oc_nonce"] += 1
    oc_bundle = (
        _build_bundle(static_bucket + int(st.session_state["oc_nonce"]) * 100000, selected_expiry)
        if st.session_state["oc_nonce"] > 0
        else bundle
    )
    oc_res = oc_bundle["oc_res"]
    oc_m = oc_bundle["oc_metrics"]
    with oc_hdr1:
        st.subheader(f"⛓️ {cfg.display_name} Option Chain — Expiry {oc_res.expiry} (Source: {oc_res.source})")
    m1, m2, m3, m4, m5 = st.columns(5)
    m1.metric("Total PE OI", f"{oc_m.total_pe_oi:,}")
    m2.metric("Total CE OI", f"{oc_m.total_ce_oi:,}")
    m3.metric("PE Chg OI", f"{oc_m.total_pe_chg_oi:+,}")
    m4.metric("CE Chg OI", f"{oc_m.total_ce_chg_oi:+,}")
    m5.metric("ATM IV Skew (PE - CE)", f"{oc_m.iv_skew:+.2f}%", f"CE {oc_m.ce_iv_atm:.1f}% / PE {oc_m.pe_iv_atm:.1f}%")

    w1, w2 = st.columns(2)
    with w1:
        st.markdown("**Top Put OI Walls (Support)**")
        st.dataframe(
            pd.DataFrame(oc_m.put_oi_walls, columns=["Strike", "Put OI"]),
            width="stretch",
            hide_index=True,
        )
    with w2:
        st.markdown("**Top Call OI Walls (Resistance)**")
        st.dataframe(
            pd.DataFrame(oc_m.call_oi_walls, columns=["Strike", "Call OI"]),
            width="stretch",
            hide_index=True,
        )

    c_oi1, c_oi2 = st.columns(2)
    with c_oi1:
        st.plotly_chart(create_oi_chart(oc_res, oc_m), width="stretch", theme=None)
    with c_oi2:
        st.plotly_chart(create_chg_oi_chart(oc_res, oc_m), width="stretch", theme=None)

    st.subheader("Full Strike Table (±12 strikes around ATM)")
    oc_df = oc_res.chain.copy()
    atm_idx = int((oc_df["strike"] - oc_m.atm_strike).abs().idxmin())
    oc_view = oc_df.iloc[max(0, atm_idx - 12) : min(len(oc_df), atm_idx + 13)].copy()
    oc_view["ATM"] = oc_view["strike"].apply(lambda s: "🎯 ATM" if s == oc_m.atm_strike else "")
    ordered_cols = [
        c for c in [
            "ce_oi", "ce_chg_oi", "ce_vol", "ce_iv", "ce_ltp", "ce_chg", "ce_pchg",
            "strike", "ATM",
            "pe_ltp", "pe_chg", "pe_pchg", "pe_iv", "pe_vol", "pe_chg_oi", "pe_oi",
        ] if c in oc_view.columns
    ]
    st.dataframe(oc_view[ordered_cols], width="stretch", hide_index=True)

# === TAB 3: Walk-Forward Backtester ===
with tab3:
    st.subheader(f"🧪 Zero-Lookahead Walk-Forward Backtester — {cfg.display_name} ({ltf})")
    st.caption(
        "Replays historical candles strictly bar-by-bar (only using past bars ≤ t) across Market Structure, "
        "S/R, FVG, Order Blocks, Breaker Blocks & CVD. (Historical NSE OI is not available free, so OI is excluded from historical replay.)"
    )
    bc1, bc2, bc3, bc4 = st.columns(4)
    with bc1:
        bt_threshold = st.slider("Entry Score Threshold (±)", 20, 70, 35, 5, key="bt_thr")
    with bc2:
        bt_rr = st.slider("Target Reward:Risk (R)", 1.0, 4.0, 2.0, 0.25, key="bt_rr")
    with bc3:
        bt_cost = st.number_input("Slippage + Cost (Index pts)", 0.0, 30.0, 4.0, 1.0, key="bt_cost")
    with bc4:
        bt_eod = st.checkbox("Square off Intraday @ 15:15 IST", value=(ltf in ("1m", "5m", "15m")), key="bt_eod")

    if st.button("▶️ Run Walk-Forward Backtest", type="primary"):
        DB.record_user_activity(
            session_id=st.session_state["session_id"],
            user_email=current_user.email,
            user_name=current_user.name,
            auth_provider=current_user.provider,
            event_type="BACKTEST_RUN",
            detail=f"{index_key} {ltf} thr={bt_threshold} rr={bt_rr}",
            last_index=index_key,
            last_timeframe=ltf,
        )
        with st.spinner("Replaying historical bars without lookahead..."):
            bt_res = run_walk_forward_backtest(
                df=bundle["ltf_res"].df,
                htf_df=bundle["htf_res"].df,
                daily_df=bundle["daily_res"].df,
                score_threshold=bt_threshold,
                rr_ratio=bt_rr,
                swing_len=swing_len,
                fvg_atr_ratio=fvg_atr_ratio,
                zone_tol_pct=zone_tol_pct,
                slippage_and_cost_pts=float(bt_cost),
                intraday_eod_exit=bt_eod,
            )
        b1, b2, b3, b4, b5, b6 = st.columns(6)
        b1.metric("Total Trades", bt_res.total_trades)
        b2.metric("Win Rate", f"{bt_res.win_rate:.1f}%", f"{bt_res.wins}W / {bt_res.losses}L")
        b3.metric("Profit Factor", f"{bt_res.profit_factor:.2f}")
        b4.metric("Expectancy", f"{bt_res.expectancy_r:+.2f} R")
        b5.metric("Net Points", f"{bt_res.net_points:+.1f}")
        b6.metric("Max Drawdown", f"-{bt_res.max_drawdown_points:.1f} pts")

        if not bt_res.equity_curve.empty:
            st.plotly_chart(create_equity_chart(bt_res.equity_curve), width="stretch", theme=None)
            st.dataframe(bt_res.trades, width="stretch", hide_index=True)
        else:
            st.warning("No trades met the threshold on this lookback window. Try lowering Entry Score Threshold or switching to 5m/15m.")

# === TAB 4: Trade Journal & OI History (Independent Refresh) ===
with tab4:
    j_hdr1, j_hdr2 = st.columns([3.5, 1])
    with j_hdr1:
        st.subheader(f"📒 Persistent Trade Journal (Live Mark-to-Market) — Backend: {DB.backend_name}")
    with j_hdr2:
        if st.button("🔄 Refresh Journal & P&L", width="stretch", key="refresh_journal_pnl"):
            st.session_state["journal_nonce"] += 1
    if DB.pg_error:
        st.warning(DB.pg_error)

    j_bucket = static_bucket + int(st.session_state["journal_nonce"]) * 100000
    stats = DB.get_journal_stats()
    journal_df = DB.get_journal(limit=100)

    # Enrich journal rows with realtime Spot, expiry-exact Option LTP, Premium Chg, Charges & Net P&L
    j_bundle = _build_bundle(j_bucket, selected_expiry) if st.session_state["journal_nonce"] > 0 else bundle
    spot_map: Dict[str, float] = {index_key: j_bundle["spot"]}
    chain_map: Dict[object, pd.DataFrame] = {index_key: j_bundle["oc_res"].chain}
    if j_bundle["oc_res"].expiry:
        chain_map[(index_key, j_bundle["oc_res"].expiry)] = j_bundle["oc_res"].chain
    if not journal_df.empty:
        open_mask = journal_df["status"].isin(["SIGNAL", "PAPER_OPEN", "LIVE_OPEN"])
        open_pairs = {
            (str(r.get("index_key", "")), str(r.get("expiry") or "") or None)
            for _, r in journal_df[open_mask].iterrows()
        }
        for idx_k, exp_k in open_pairs:
            if idx_k not in INDICES:
                continue
            if idx_k in spot_map and (exp_k is None or (idx_k, exp_k) in chain_map):
                continue
            try:
                sub_b = run_full_analysis(
                    index_key=idx_k, ltf=ltf, htf=htf, data_mode=data_mode, selected_expiry=exp_k,
                    swing_len=swing_len, fvg_atr_ratio=fvg_atr_ratio, reset_cvd_daily=reset_cvd_daily,
                    zone_tol_pct=zone_tol_pct, cache_bucket=j_bucket,
                )
                spot_map[idx_k] = sub_b["spot"]
                chain_map[idx_k] = sub_b["oc_res"].chain
                if sub_b["oc_res"].expiry:
                    chain_map[(idx_k, sub_b["oc_res"].expiry)] = sub_b["oc_res"].chain
            except Exception:
                pass
        j_tg_sender = (
            (
                lambda txt: send_telegram_message(
                    st.session_state.get("tg_token_input", ""),
                    st.session_state.get("tg_chat_input", ""),
                    txt,
                )
            )
            if enable_telegram
            else None
        )
        resolve_open_signals(DB, spot_map, chain_map)
        j_broker_exit_cb = (
            (
                lambda r, q: _execute_dhan_exit(
                    dhan_adapter_active,
                    r,
                    q,
                    order_type=dhan_order_type,
                    product_type=dhan_product_type,
                )
            )
            if live_trading_armed and dhan_adapter_active is not None
            else None
        )
        j_events = manage_open_trades(
            db=DB,
            spot_map=spot_map,
            chain_map=chain_map,
            send_fn=j_tg_sender,
            auto_close_enabled=auto_manage_sl_tgt,
            is_demo=(data_mode == "Demo / Offline"),
            broker_exit_fn=j_broker_exit_cb,
        )
        if j_events:
            journal_df = DB.get_journal(limit=100)
            stats = DB.get_journal_stats()
        journal_df = enrich_journal_with_live_prices(journal_df, spot_map, chain_map)

    open_pnl_sum = (
        float(journal_df[journal_df["status"].isin(["SIGNAL", "PAPER_OPEN", "LIVE_OPEN"])]["live_net_pnl"].sum())
        if (not journal_df.empty and "live_net_pnl" in journal_df.columns)
        else 0.0
    )

    j1, j2, j3, j4, j5, j6 = st.columns(6)
    j1.metric("Logged Signals", stats["total_signals"])
    j2.metric("Closed Trades", stats["closed_trades"])
    j3.metric("Win Rate", f"{stats['win_rate']:.1f}%")
    j4.metric("Profit Factor", f"{stats['profit_factor']:.2f}")
    j5.metric("Open Unrealized P&L", f"₹{open_pnl_sum:+,.0f}")
    j6.metric("Closed Paper P&L", f"₹{stats['total_pnl']:+,.0f}", f"Today: ₹{daily_pnl:+,.0f}")

    if not journal_df.empty:
        display_cols = [
            c for c in [
                "id", "created_at", "execution_mode", "broker_order_id", "index_key", "expiry", "timeframe", "action", "bias", "score",
                "spot_entry", "live_spot", "entry_zone", "stop_loss", "target", "target_2", "risk_reward",
                "option_contract", "lots", "lot_size", "qty", "option_entry_price", "live_opt_ltp",
                "prem_chg_pts", "prem_chg_pct", "option_exit_price",
                "est_charges", "live_net_pnl", "status", "notes",
            ] if c in journal_df.columns
        ]
        st.dataframe(journal_df[display_cols], width="stretch", hide_index=True)

        st.markdown("**Update Outcome / Close Position**")
        u1, u2, u3, u4, u5, u6 = st.columns([0.8, 1.2, 1.1, 1.5, 1.1, 1.2])
        with u1:
            edit_id = st.selectbox("Trade ID", options=journal_df["id"].tolist())
        row_match = journal_df[journal_df["id"] == edit_id].iloc[0]
        live_ltp_default = float(row_match.get("live_opt_ltp") or row_match.get("option_entry_price") or 0.0)
        row_lot = int(row_match.get("lot_size") or 0) if pd.notna(row_match.get("lot_size")) else 0
        eff_row_lot = row_lot if row_lot > 0 else get_effective_lot_size(str(row_match["index_key"]), str(row_match.get("expiry") or "") or None)
        with u2:
            new_status = st.selectbox("Outcome", options=["PAPER_OPEN", "LIVE_OPEN", "TARGET_HIT", "SL_HIT", "CLOSED"])
        with u3:
            exit_opt_px = st.number_input("Exit Price (₹)", min_value=0.0, value=live_ltp_default, step=5.0)
        with u4:
            edit_note = st.text_input("Notes", value=str(row_match.get("notes") or ""))
        with u5:
            st.write("")
            if st.button("Save Outcome", width="stretch"):
                qty = int(row_match["lots"] or 1) * eff_row_lot
                entry_px = float(row_match["option_entry_price"] or 0.0)
                chg = estimate_fno_charges(entry_px, exit_opt_px, qty) if exit_opt_px > 0 and entry_px > 0 else 0.0
                calc_pnl = ((exit_opt_px - entry_px) * qty - chg) if exit_opt_px > 0 and entry_px > 0 else 0.0
                DB.update_trade_outcome(edit_id, new_status, calc_pnl, exit_opt_px, edit_note)
                if new_status in ("TARGET_HIT", "SL_HIT", "CLOSED") and enable_telegram:
                    exit_spot_val = float(row_match.get("live_spot") or spot_map.get(str(row_match["index_key"]), 0.0) or 0.0)
                    notify_trade_manual_exit(
                        db=DB,
                        trade_row=row_match,
                        outcome_status=new_status,
                        exit_spot=exit_spot_val,
                        exit_opt_px=exit_opt_px,
                        reason=edit_note or f"Marked {new_status} in journal",
                        send_fn=lambda txt: send_telegram_message(
                            st.session_state.get("tg_token_input", ""),
                            st.session_state.get("tg_chat_input", ""),
                            txt,
                        ),
                    )
                st.success(f"Updated trade #{edit_id} ({new_status}, Net P&L ₹{calc_pnl:+,.0f} after ₹{chg:.0f} charges).")
                st.rerun()
        with u6:
            st.write("")
            if st.button("⚡ Close @ Live LTP", width="stretch"):
                qty = int(row_match["lots"] or 1) * eff_row_lot
                entry_px = float(row_match["option_entry_price"] or 0.0)
                final_exit_px = live_ltp_default
                close_note = edit_note or "Closed at live LTP"
                if str(row_match.get("status")) == "LIVE_OPEN" and live_trading_armed and dhan_adapter_active is not None:
                    ok_dx, info_dx, fill_dx = _execute_dhan_exit(
                        dhan_adapter_active, row_match, qty, order_type=dhan_order_type, product_type=dhan_product_type
                    )
                    if ok_dx and fill_dx > 0:
                        final_exit_px = fill_dx
                    close_note = f"{close_note} | Dhan Exit: {info_dx}"
                chg = estimate_fno_charges(entry_px, final_exit_px, qty) if final_exit_px > 0 and entry_px > 0 else 0.0
                calc_pnl = ((final_exit_px - entry_px) * qty - chg) if final_exit_px > 0 and entry_px > 0 else 0.0
                DB.update_trade_outcome(edit_id, "CLOSED", calc_pnl, final_exit_px, close_note)
                if enable_telegram:
                    exit_spot_val = float(row_match.get("live_spot") or spot_map.get(str(row_match["index_key"]), 0.0) or 0.0)
                    notify_trade_manual_exit(
                        db=DB,
                        trade_row=row_match,
                        outcome_status="CLOSED",
                        exit_spot=exit_spot_val,
                        exit_opt_px=final_exit_px,
                        reason=close_note,
                        send_fn=lambda txt: send_telegram_message(
                            st.session_state.get("tg_token_input", ""),
                            st.session_state.get("tg_chat_input", ""),
                            txt,
                        ),
                    )
                st.success(f"Closed trade #{edit_id} @ ₹{final_exit_px:.2f} (Net P&L ₹{calc_pnl:+,.0f}).")
                st.rerun()
    else:
        st.info("No signals or paper trades logged yet. Triggered setups and manual logs are saved automatically.")

    st.divider()
    st.subheader(f"📈 Saved Intraday OI & PCR History ({index_key})")
    oi_hist = DB.get_oi_history(index_key=index_key, limit=200)
    if len(oi_hist) >= 2:
        st.plotly_chart(create_oi_history_chart(oi_hist, index_key), width="stretch", theme=None)
    else:
        st.info("Intraday OI snapshots are automatically saved every 2 minutes while Tab 1 Live mode is running.")

# === TAB 5: All-Index Scanner & Best Moving Stocks ===
with tab5:
    st.subheader("🧭 Multi-Index Indian Options Scanner")
    st.caption(f"Scanning NIFTY, BANKNIFTY, FINNIFTY, MIDCPNIFTY & SENSEX on {ltf} (HTF: {htf})")

    if st.button("🚀 Run All-Index Scan", type="primary"):
        st.session_state["scanner_nonce"] += 1
        scan_bucket = static_bucket + int(st.session_state["scanner_nonce"]) * 100000
        DB.record_user_activity(
            session_id=st.session_state["session_id"],
            user_email=current_user.email,
            user_name=current_user.name,
            auth_provider=current_user.provider,
            event_type="SCAN_RUN",
            detail=f"All-index scan ({ltf}/{htf})",
            last_index=index_key,
            last_timeframe=ltf,
        )
        scan_rows = []
        progress = st.progress(0)
        nse_ov_scan = load_nse_overview(data_mode, scan_bucket)
        keys = list(INDICES.keys())
        for i, idx_k in enumerate(keys):
            res = run_full_analysis(
                index_key=idx_k,
                ltf=ltf,
                htf=htf,
                data_mode=data_mode,
                selected_expiry=None,
                swing_len=swing_len,
                fvg_atr_ratio=fvg_atr_ratio,
                reset_cvd_daily=reset_cvd_daily,
                zone_tol_pct=zone_tol_pct,
                cache_bucket=scan_bucket,
            )
            c = res["confluence"]
            m = res["oc_metrics"]
            s = res["smc"]
            snap_i = nse_ov_scan.indices.get(idx_k) if nse_ov_scan else None
            scan_spot = snap_i.last if (snap_i and snap_i.last > 0) else res["spot"]
            breadth_txt = f"{snap_i.advances}A / {snap_i.declines}D ({snap_i.pct_change:+.2f}%)" if snap_i else "N/A"
            scan_rows.append(
                {
                    "Index": idx_k,
                    "Spot": round(scan_spot, 2),
                    "NSE Breadth": breadth_txt,
                    "Bias": f"{_bias_color(c.bias)} {c.bias}",
                    "Score": c.score,
                    f"Struct ({ltf})": res["ltf_struct"].trend,
                    f"HTF ({htf})": res["htf_struct"].trend,
                    "PCR (OI)": m.pcr_oi,
                    "Near-ATM PCR": m.near_atm_pcr_oi,
                    "CVD": res["cvd"].cvd_trend,
                    "Active FVGs": len(s.active_fvgs),
                    "Active OBs": len(s.active_order_blocks),
                    "Active Breakers": len(s.active_breaker_blocks),
                    "Key Support (PE Wall)": m.put_oi_walls[0][0] if m.put_oi_walls else None,
                    "Key Resistance (CE Wall)": m.call_oi_walls[0][0] if m.call_oi_walls else None,
                }
            )
            progress.progress((i + 1) / len(keys))
        st.dataframe(
            pd.DataFrame(scan_rows).sort_values("Score", ascending=False),
            width="stretch",
            hide_index=True,
        )
    else:
        st.info("Click **Run All-Index Scan** to score all 5 Indian indices side-by-side.")

    st.divider()
    st.subheader("📈 Best Moving Stocks (Both Directions) by Index")
    mv_c1, mv_c2 = st.columns([2, 1])
    with mv_c1:
        movers_scope = st.selectbox(
            "Select Index Constituents to Scan",
            options=["ALL INDICES"] + list(INDICES.keys()),
            index=0,
        )
    with mv_c2:
        st.write("")
        scan_movers_btn = st.button("📊 Scan Top Bullish & Bearish Movers", width="stretch")

    if scan_movers_btn or movers_scope != "ALL INDICES":
        target_indices = list(INDICES.keys()) if movers_scope == "ALL INDICES" else [movers_scope]
        is_demo = data_mode == "Demo / Offline"
        for idx_k in target_indices:
            mv = fetch_index_movers(idx_k, demo_mode=is_demo)
            with st.expander(f"**{idx_k}** — {mv.breadth_summary} (Source: {mv.source})", expanded=(len(target_indices) == 1 or idx_k == index_key)):
                mc1, mc2 = st.columns(2)
                with mc1:
                    st.markdown("**🟢 Top Bullish Movers (Gainers + Volume)**")
                    if not mv.bullish_movers.empty:
                        st.dataframe(mv.bullish_movers, width="stretch", hide_index=True)
                    else:
                        st.info("No bullish movers in this snapshot.")
                with mc2:
                    st.markdown("**🔴 Top Bearish Movers (Losers + Volume)**")
                    if not mv.bearish_movers.empty:
                        st.dataframe(mv.bearish_movers, width="stretch", hide_index=True)
                    else:
                        st.info("No bearish movers in this snapshot.")
    else:
        st.info("Click **Scan Top Bullish & Bearish Movers** (or pick a single index) to view heavyweight gainers, losers, and breadth for each index.")

    st.divider()
    st.subheader("🔥 Official NSE F&O Open Interest Spurts (Institutional Activity)")
    spurts_df = load_nse_oi_spurts(data_mode, static_bucket)
    if not spurts_df.empty:
        st.dataframe(spurts_df, width="stretch", hide_index=True)
    else:
        st.info("Live NSE F&O OI spurts appear when Live Public mode is active and NSE responds.")

# === TAB 7: Pre-Market & US Futures Watch ===
with tab7:
    st.subheader("🌍 Pre-Market & Post-15:40 Overnight Global Analysis (US Futures + GIFT Nifty)")
    st.caption(
        "Live US Index Futures (S&P 500 ES=F, Nasdaq NQ=F, Dow YM=F), US VIX, Brent Crude, USD/INR, Asian cues, "
        "official GIFT Nifty Futures, and NIFTY structural levels. Automated daily at 07:45 AM & 15:45 PM IST via GitHub Actions."
    )

    pm_c1, pm_c2 = st.columns([1.2, 1.2])
    with pm_c1:
        refresh_pm = st.button("🔄 Refresh Global & GIFT Nifty Now", width="stretch")
    with pm_c2:
        send_pm_tg = st.button("📨 Send Pre-Market Brief to Telegram Now", type="primary", width="stretch")

    if refresh_pm or "cached_pm_brief" not in st.session_state:
        with st.spinner("Fetching live GIFT Nifty, US Futures & NIFTY levels..."):
            st.session_state["cached_pm_brief"] = build_premarket_brief()

    brief = st.session_state["cached_pm_brief"]
    if send_pm_tg:
        tg_target = (
            get_config_value("TELEGRAM_CHANNEL_ID")
            or st.session_state.get("tg_chat_input", "")
            or get_config_value("TELEGRAM_CHAT_ID")
        )
        ok, msg = send_telegram_message(
            st.session_state.get("tg_token_input", ""),
            tg_target,
            format_premarket_telegram(brief),
        )
        if ok:
            DB.record_user_activity(
                session_id=st.session_state["session_id"],
                user_email=current_user.email,
                user_name=current_user.name,
                auth_provider=current_user.provider,
                event_type="PREMARKET_TELEGRAM",
                detail=f"Sent pre-market brief to {tg_target}",
                last_index=index_key,
                last_timeframe=ltf,
            )
            st.success(f"Pre-Market Brief sent to Telegram ({tg_target})!")
        else:
            st.error(msg)

    if brief.data_notes:
        st.info(" | ".join(brief.data_notes))

    g1, g2, g3, g4, g5 = st.columns(5)
    g1.metric(
        "GIFT Nifty",
        f"{brief.gift_nifty:,.1f}" if brief.gift_nifty else "Unavailable",
        f"{brief.gift_nifty_chg:+.1f} ({brief.gift_nifty_chg_pct:+.2f}%)" if brief.gift_nifty_chg is not None else "",
    )
    g2.metric("Expected Open", brief.expected_gap_label, f"Ref Close: {brief.nifty_prev_close:,.1f}")
    g3.metric("Global View", f"{_bias_color(brief.market_view)} {brief.market_view}", f"Score: {brief.global_score:+d} / 100")
    g4.metric("PDH / PDL", f"{brief.pdh or 'N/A'}", f"PDL: {brief.pdl or 'N/A'}")
    g5.metric("OI Walls (CE / PE)", f"{brief.key_call_wall or 'N/A'}", f"PE: {brief.key_put_wall or 'N/A'}")

    st.markdown(f"**🎯 Opening Gameplan:** {brief.recommendation}")
    st.markdown(f"**🧱 1H SMC Zones:** `{brief.smc_levels_summary}`")

    if brief.global_cues:
        st.subheader("📊 Live US Futures & Global Macro")
        cue_df = pd.DataFrame(
            [
                {
                    "Instrument": c.name,
                    "Symbol": c.symbol,
                    "Last": c.last,
                    "Prev Close": c.prev_close,
                    "Chg %": f"{c.chg_pct:+.2f}%",
                    "Signal": "🟢" if c.chg_pct > 0.1 else "🔴" if c.chg_pct < -0.1 else "⚪",
                }
                for c in brief.global_cues
            ]
        )
        st.dataframe(cue_df, width="stretch", hide_index=True)

# === TAB 6: Production, Telegram & Cloud Guide ===
with tab6:
    st.subheader("📲 Telegram Bot Setup (Target: +91 9846278548)")
    st.info(
        "Important: **Telegram Chat ID** is a **numeric ID** (like `123456789`), **NOT** your bot name (`Tradebuddy`) "
        "and **NOT** your `@username`. Open your bot (`@Tradebuddy_bot` etc.) in Telegram, tap **Start (`/start`)**, "
        "and click **Auto-Detect Chat ID** below — it will fill the exact number automatically!"
    )

    if "tg_flash" in st.session_state:
        st.success(st.session_state.pop("tg_flash"))

    tg_c1, tg_c2 = st.columns(2)
    with tg_c1:
        tg_token_in = st.text_input(
            "Telegram Bot Token (from @BotFather)",
            type="password",
            key="tg_token_input",
        )
    with tg_c2:
        tg_chat_in = st.text_input(
            "Telegram Numeric Chat ID (auto-filled below)",
            key="tg_chat_input",
        )

    if tg_chat_in and not tg_chat_in.strip().lstrip("-").isdigit():
        st.warning(
            f"`{tg_chat_in}` looks like a name/username, not a numeric Chat ID. "
            "Tap `/start` on your bot in Telegram and click **Auto-Detect Chat ID**."
        )

    b_tg1, b_tg2, b_tg3 = st.columns(3)
    with b_tg1:
        if st.button("🔍 Auto-Detect Chat ID", width="stretch"):
            try:
                cid, msg = detect_telegram_chat_id(tg_token_in)
                if cid:
                    st.session_state["tg_pending_chat_id"] = cid
                    save_env_values({"TELEGRAM_BOT_TOKEN": tg_token_in, "TELEGRAM_CHAT_ID": cid})
                    st.session_state["tg_flash"] = f"{msg} Auto-saved to .env!"
                    st.rerun()
                else:
                    st.warning(msg)
            except Exception as exc:
                st.error(f"Auto-detect failed: {exc}")
    with b_tg2:
        if st.button("💾 Save Bot Config to .env", width="stretch"):
            save_env_values(
                {
                    "TELEGRAM_BOT_TOKEN": tg_token_in,
                    "TELEGRAM_CHAT_ID": tg_chat_in,
                }
            )
            st.success("Saved TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID to .env!")
    with b_tg3:
        if st.button("📨 Send Test Trade Alert", width="stretch"):
            conf_now = bundle["confluence"]
            oc_now = bundle["oc_metrics"]
            spot_now = bundle["spot"]
            test_alert = evaluate_trigger(
                index_key=index_key,
                timeframe=ltf,
                spot=spot_now,
                bar_timestamp="TEST",
                confluence=conf_now,
                threshold=0,
                require_trigger_ready=False,
                lots=1,
            )
            if test_alert:
                ok, msg = send_telegram_message(
                    tg_token_in,
                    tg_chat_in,
                    format_telegram_alert(test_alert),
                )
                if ok:
                    st.success(msg)
                else:
                    st.error(msg)

    st.divider()
    st.subheader("🗄️ Free Cloud Hosting + Persistent Database Storage")
    if DB.pg_error:
        st.warning(DB.pg_error)
    st.markdown(
        f"**Active Database Backend:** `{DB.backend_name}`\n\n"
        """
Because free app hosts (like **Streamlit Community Cloud** or **Hugging Face Spaces**) wipe local files on restart, connect a **free persistent PostgreSQL database** so your Trade Journal & OI History are never lost:

1. **Database (Free Forever, Persistent)**:
   - Create a free project at **Supabase** (`supabase.com` — 500 MB Postgres) or **Neon** (`neon.tech` — 0.5 GB Postgres).
   - **Important for Supabase + Streamlit Cloud**: Click **Connect → ORMs / Connection String** and choose **Session Pooler** or **Transaction Pooler** (`*.pooler.supabase.com`, IPv4) — **NOT** Direct Connection (`db.*.supabase.co`), because Direct uses IPv6 which Streamlit Cloud blocks!
   - Add `DATABASE_URL="postgresql://..."` in `.env` (local) or **Streamlit App Settings → Secrets** (cloud). `storage.py` automatically creates `trade_journal` and `oi_snapshots` tables in Postgres!
2. **Free App Hosting**:
   - **Streamlit Community Cloud (`share.streamlit.io`)**: Push this folder (`.gitignore` already protects `.venv`, `.env`, `trading_data.db`) to GitHub → deploy `app.py` → paste `DATABASE_URL`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, and broker keys into **Secrets**.
   - **Hugging Face Spaces / Docker**: Use the included `Dockerfile` (`port 8501`).
   - **Oracle Cloud Always Free Tier**: Free `24/7` ARM VM with 200 GB persistent disk (no sleeping).
3. **Important NSE Cloud Note**: Public `nseindia.in` often blocks cloud datacenter IPs (`403`). For reliable cloud hosting (and live SENSEX option chains), switch **Data Feed Mode** to **Broker API (DhanHQ)** or **Broker API (Zerodha Kite)** and set `DHAN_CLIENT_ID` + `DHAN_ACCESS_TOKEN` (or Kite keys) in Secrets.

---
### 🧪 How to Test Signals Using Paper Trading & Your Groww Account
1. **Paper Trading Inside This App (Start Here)**:
   - On **Tab 1**, whenever a setup triggers (or looks strong), click **📝 Log Current Setup as Paper Trade**.
   - Open **Tab 4 (`📒 Trade Journal & OI History`)** to watch **Live Spot**, **Live Option LTP**, **F&O Charges**, and **Unrealized Net P&L (₹)** update automatically.
   - Click **⚡ Close @ Live LTP** when Target 1 or Hard Spot SL hits. Track 20–30 paper trades to confirm positive **Win Rate** & **Profit Factor (`> 1.3`)**.
2. **Mirroring 1-Lot Tests on Groww**:
   - Open the exact suggested contract (e.g., `NIFTY 25550 PE`) in Groww on your phone/web.
   - Enter only when **Action** is `BUY CE` or `BUY PE` (never during `WAIT (PULLBACK)`), and place a Groww GTT / Alert at the dashboard's **Hard Spot SL** and **Target 1**.

---
### ⏰ Automated Daily 07:45 AM & 15:45 PM IST Telegram Channel Brief (Even When Mac Is Off)
A **GitHub Actions workflow** (`.github/workflows/premarket_brief.yml`) is included in your `tradebuddy` repo and runs **Mon–Fri** automatically:
- **07:45 AM IST** (before `08:00 AM` market prep): US Index Futures (`ES=F`, `NQ=F`, `YM=F`), US VIX, Brent Crude, USD/INR, GIFT Nifty gap, NIFTY PDH/PDL/SMC levels, and trade gameplan.
- **15:45 PM IST** (after `03:40 PM` close) & **19:30 PM IST** (US open watch).

**To turn it on (one-time, 30 seconds):**
1. Go to `https://github.com/jitheeshjames96/tradebuddy` → **Settings → Secrets and variables → Actions → New repository secret**.
2. Add `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` (your numeric ID — or add your bot as Admin to a **Telegram Channel** and add `TELEGRAM_CHANNEL_ID` like `@yourchannel` or `-100xxxxxxxxxx`).
3. Click the **Actions** tab on GitHub → **Daily Pre-Market & Overnight Futures Brief** → **Run workflow** to test immediately!
### 🔐 Google OAuth Gate & Admin-Only Panel Setup (60 Seconds)
To enforce **Google Sign-In for every user** and restrict **👑 Admin Insights** strictly to you:
1. Go to **Google Cloud Console → APIs & Services → Credentials → Create OAuth Client ID (Web Application)**.
2. Add Authorized Redirect URI:
   - Cloud: `https://jitheeshjames96-tradebuddy-app-hx01ly.streamlit.app/oauth2callback`
   - Local: `http://localhost:8501/oauth2callback`
3. Paste this into **Streamlit Cloud → Manage app → Settings → Secrets**:
```toml
ADMIN_EMAILS = "jitheeshjames96@gmail.com"
AUTH_REQUIRED = "true"

[auth]
redirect_uri = "https://jitheeshjames96-tradebuddy-app-hx01ly.streamlit.app/oauth2callback"
cookie_secret = "REPLACE_WITH_LONG_RANDOM_SECRET_STRING"
client_id = "YOUR_GOOGLE_CLIENT_ID.apps.googleusercontent.com"
client_secret = "YOUR_GOOGLE_CLIENT_SECRET"
server_metadata_url = "https://accounts.google.com/.well-known/openid-configuration"
```
        """
    )
    st.caption(
        f"Last loaded: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')} | "
        f"Chart Auto-Refresh: {refresh_choice} (Tab 1 only) | Storage: {DB.backend_name}"
    )

# === TAB 8: Admin Insights (Strictly Visible ONLY to ADMIN_EMAILS) ===
if tab_admin is not None:
    with tab_admin:
        ad_h1, ad_h2 = st.columns([3.5, 1])
        with ad_h1:
            st.subheader(f"👑 Admin User Insights & Session Analytics — Backend: {DB.backend_name}")
        with ad_h2:
            if st.button("🔄 Refresh Insights", width="stretch", key="refresh_admin_insights"):
                st.session_state["admin_nonce"] += 1

        insights = DB.get_admin_insights(limit=300)
        pnl_sum = insights.get("pnl_summary", {})
        st.markdown("### 💹 Trading & P&L Performance Analytics")
        p1, p2, p3, p4 = st.columns(4)
        p1.metric("Closed Net P&L", f"₹{pnl_sum.get('total_pnl', 0.0):+,.0f}", f"Today: ₹{pnl_sum.get('today_pnl', 0.0):+,.0f}")
        p2.metric("Win Rate", f"{pnl_sum.get('win_rate', 0.0):.1f}%", f"{pnl_sum.get('wins', 0)}W / {pnl_sum.get('losses', 0)}L")
        p3.metric("Profit Factor", f"{pnl_sum.get('profit_factor', 0.0):.2f}", f"Avg Trade: ₹{pnl_sum.get('avg_pnl', 0.0):+,.0f}")
        p4.metric("Max Drawdown", f"-₹{pnl_sum.get('max_drawdown', 0.0):,.0f}", f"Open Trades: {pnl_sum.get('open_paper_trades', 0)} | Signals: {pnl_sum.get('active_signals', 0)}")

        p5, p6, p7, p8 = st.columns(4)
        p5.metric("Closed Trades", pnl_sum.get("closed_trades", 0))
        p6.metric("Best Trade", f"₹{pnl_sum.get('best_trade', 0.0):+,.0f}")
        p7.metric("Worst Trade", f"₹{pnl_sum.get('worst_trade', 0.0):+,.0f}")
        p8.metric("Total Journal Records", pnl_sum.get("total_records", 0))

        eq_df = insights.get("equity_curve", pd.DataFrame())
        if not eq_df.empty:
            fig_eq = go.Figure()
            fig_eq.add_trace(
                go.Scatter(
                    x=list(range(1, len(eq_df) + 1)),
                    y=eq_df["cum_pnl"],
                    mode="lines+markers",
                    name="Cumulative Net P&L (₹)",
                    line=dict(color="#26a69a", width=2.5),
                    fill="tozeroy",
                    fillcolor="rgba(38,166,154,0.15)",
                )
            )
            fig_eq.add_trace(
                go.Bar(
                    x=list(range(1, len(eq_df) + 1)),
                    y=eq_df["pnl_inr"],
                    name="Per-Trade P&L (₹)",
                    marker_color=["#26a69a" if v >= 0 else "#ef5350" for v in eq_df["pnl_inr"]],
                    opacity=0.65,
                )
            )
            fig_eq.update_layout(
                template="plotly_dark",
                paper_bgcolor="#0e1117",
                plot_bgcolor="#0e1117",
                height=340,
                title="Admin Cumulative Net P&L Curve & Per-Trade Outcome (₹)",
                xaxis_title="Closed Trade #",
                yaxis_title="₹ INR",
                margin=dict(l=12, r=12, t=40, b=20),
            )
            st.plotly_chart(fig_eq, width="stretch", theme=None)

        by_idx = insights.get("pnl_by_index", pd.DataFrame())
        by_stat = insights.get("pnl_by_status", pd.DataFrame())
        c_pf1, c_pf2 = st.columns(2)
        with c_pf1:
            st.markdown("**Performance by Index**")
            if not by_idx.empty:
                st.dataframe(by_idx, width="stretch", hide_index=True)
            else:
                st.info("Close at least 1 trade to see per-index performance metrics.")
        with c_pf2:
            st.markdown("**Journal Breakdown by Status**")
            if not by_stat.empty:
                st.dataframe(by_stat, width="stretch", hide_index=True)
            else:
                st.info("No journal records yet.")

        st.divider()
        st.markdown("### 👥 User Access & Session Analytics")
        a1, a2, a3, a4 = st.columns(4)
        a1.metric("Total Unique Users", insights["total_unique_users"])
        a2.metric("Active Sessions Today", insights["active_sessions_today"])
        a3.metric("Total Recorded Sessions", insights["total_sessions"])
        a4.metric("Total Activity Events", insights["total_events"])

        dau_df = insights["daily_active_users"]
        if not dau_df.empty:
            fig_dau = go.Figure()
            fig_dau.add_trace(go.Bar(x=dau_df["session_date"], y=dau_df["unique_users"], name="Unique Users", marker_color="#26a69a"))
            fig_dau.add_trace(go.Bar(x=dau_df["session_date"], y=dau_df["sessions"], name="Sessions", marker_color="#29b6f6"))
            fig_dau.update_layout(
                template="plotly_dark",
                paper_bgcolor="#0e1117",
                plot_bgcolor="#0e1117",
                barmode="group",
                height=320,
                title="Daily Active Users & Sessions",
                margin=dict(l=12, r=12, t=40, b=20),
            )
            st.plotly_chart(fig_dau, width="stretch", theme=None)

        if not insights["users_summary"].empty:
            st.subheader("👤 Registered / Signed-In Users Summary")
            st.dataframe(insights["users_summary"], width="stretch", hide_index=True)

        c_ad1, c_ad2 = st.columns(2)
        with c_ad1:
            st.subheader("🕒 Recent Sessions")
            if not insights["recent_sessions"].empty:
                st.dataframe(insights["recent_sessions"], width="stretch", hide_index=True, height=320)
            else:
                st.info("No sessions recorded yet.")
        with c_ad2:
            st.subheader("📜 User Activity Audit Log")
            if not insights["recent_activity"].empty:
                st.dataframe(insights["recent_activity"], width="stretch", hide_index=True, height=320)
                st.download_button(
                    "⬇️ Export Activity CSV",
                    data=insights["recent_activity"].to_csv(index=False),
                    file_name="tradebuddy_user_activity.csv",
                    mime="text/csv",
                    width="stretch",
                )
            else:
                st.info("No user activity events logged yet.")
