"""Setup Trigger & Alert Engine (Live Banner, macOS Notification/Sound, Precise Telegram Bot)."""

import os
import subprocess
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Dict, Optional, Tuple
from zoneinfo import ZoneInfo

import requests

from analysis.confluence import ConfluenceResult
from config import IST_TIMEZONE


@dataclass
class TriggerAlert:
    """Recorded alert when a setup meets threshold & trigger readiness."""

    timestamp: str
    index_key: str
    timeframe: str
    spot: float
    bias: str
    score: int
    action: str
    contract: str
    entry_zone: str
    invalidation: Optional[float]
    target: Optional[float]
    target_2: Optional[float]
    risk_reward: Optional[float]
    lots: int
    bar_key: str


def _resolve_secret(key: str, override: str = "") -> str:
    if override and override.strip():
        return override.strip()
    env_val = os.getenv(key, "").strip()
    if env_val:
        return env_val
    try:
        import streamlit as st

        if key in st.secrets:
            return str(st.secrets[key]).strip()
    except Exception:
        pass
    return ""


def evaluate_trigger(
    index_key: str,
    timeframe: str,
    spot: float,
    bar_timestamp: str,
    confluence: ConfluenceResult,
    threshold: int = 50,
    require_trigger_ready: bool = True,
    lots: int = 1,
) -> Optional[TriggerAlert]:
    """Return a TriggerAlert if confluence score crosses ±threshold and entry gating passes."""
    if abs(confluence.score) < threshold:
        return None
    if require_trigger_ready and not confluence.trigger_ready:
        return None

    direction = "BULL" if confluence.score > 0 else "BEAR"
    tp = confluence.trade_plan
    return TriggerAlert(
        timestamp=datetime.now().strftime("%H:%M:%S"),
        index_key=index_key,
        timeframe=timeframe,
        spot=round(spot, 2),
        bias=confluence.bias,
        score=confluence.score,
        action=tp.action if tp else ("BUY CE" if confluence.score > 0 else "BUY PE"),
        contract=tp.contract if tp else index_key,
        entry_zone=confluence.key_entry_zone,
        invalidation=confluence.invalidation_level,
        target=confluence.target_level,
        target_2=tp.target_2 if tp else None,
        risk_reward=tp.risk_reward if tp else None,
        lots=lots,
        bar_key=f"{index_key}|{timeframe}|{bar_timestamp}|{direction}",
    )


def format_telegram_alert(alert: TriggerAlert) -> str:
    """Format a precise, scannable Telegram message for a triggered option setup."""
    emoji = "🟢" if alert.score > 0 else "🔴"
    rr_txt = f"1:{alert.risk_reward:.2f}" if alert.risk_reward else "N/A"
    return (
        f"{emoji} <b>{alert.action}: {alert.contract}</b>\n"
        f"Index: {alert.index_key} ({alert.timeframe}) | Score: <b>{alert.score:+d}/100</b> ({alert.bias})\n"
        f"Spot Now: <code>{alert.spot:.2f}</code>\n"
        f"Entry Zone: <code>{alert.entry_zone}</code>\n"
        f"Hard Spot SL: <code>{alert.invalidation or 'N/A'}</code>\n"
        f"Target 1: <code>{alert.target or 'N/A'}</code> (R:R {rr_txt})\n"
        f"Target 2: <code>{alert.target_2 or 'N/A'}</code>\n"
        f"Suggested Size: <b>{alert.lots} lot(s)</b>\n"
        f"Time: {alert.timestamp} IST"
    )


def detect_telegram_chat_id(bot_token: str, timeout: int = 8) -> Tuple[Optional[str], str]:
    """Call Telegram getUpdates to find the latest chat_id after user sends /start."""
    token = bot_token.strip()
    if not token:
        return None, "Enter your BotFather token first."

    resp = requests.get(f"https://api.telegram.org/bot{token}/getUpdates", timeout=timeout)
    resp.raise_for_status()
    payload = resp.json()
    if not payload.get("ok"):
        return None, f"Telegram API returned error: {payload}"

    results = payload.get("result", [])
    if not results:
        return None, "No messages found yet. Open your bot in Telegram and tap /start, then click Auto-Detect again."

    for upd in reversed(results):
        msg = upd.get("message") or upd.get("edited_message") or {}
        chat = msg.get("chat") or {}
        chat_id = chat.get("id")
        if chat_id is not None:
            who = chat.get("first_name") or chat.get("username") or "User"
            return str(chat_id), f"Detected chat_id `{chat_id}` for {who}."

    return None, "Could not find a chat_id in recent updates. Send 'hi' to your bot and retry."


def resolve_telegram_credentials(bot_token: str = "", chat_id: str = "") -> Tuple[str, str]:
    """Resolve Telegram Bot Token and destination Chat/Channel ID from inputs, env, or Secrets."""
    token = _resolve_secret("TELEGRAM_BOT_TOKEN", bot_token)
    cid = (
        _resolve_secret("TELEGRAM_CHAT_ID", chat_id)
        or _resolve_secret("TELEGRAM_CHANNEL_ID", "")
    )
    return token, cid


def is_indian_market_open(now_ist: Optional[datetime] = None) -> bool:
    """Return True during NSE/BSE live session (Mon-Fri 09:15-15:30 IST)."""
    now = now_ist or datetime.now(ZoneInfo(IST_TIMEZONE))
    if now.weekday() >= 5:
        return False
    hhmm = now.hour * 60 + now.minute
    return (9 * 60 + 15) <= hhmm <= (15 * 60 + 30)


def format_trade_executed_telegram(
    trade_id: int,
    index_key: str,
    timeframe: str,
    contract: str,
    action: str,
    lots: int,
    qty: int,
    spot_entry: float,
    opt_entry: float,
    stop_loss: Optional[float],
    target_1: Optional[float],
    target_2: Optional[float],
    risk_reward: Optional[float],
    max_risk_inr: float,
    score: int,
    bias: str,
    timestamp_ist: Optional[str] = None,
    mode_label: str = "PAPER",
    broker_order_id: str = "",
) -> str:
    """Format instant Telegram notification when a paper or live Dhan trade is executed."""
    ts = timestamp_ist or datetime.now(ZoneInfo(IST_TIMEZONE)).strftime("%H:%M:%S IST")
    rr_txt = f"1:{risk_reward:.2f}" if risk_reward else "N/A"
    emoji = "🟢" if "CE" in contract or score > 0 else "🔴"
    mode_tag = "🔴 LIVE DHAN" if "LIVE" in mode_label.upper() else "📝 PAPER"
    ord_line = f"Broker Order ID: <code>{broker_order_id}</code>\n" if broker_order_id else ""
    return (
        f"🚀 <b>[{mode_tag}] TRADE EXECUTED (#{trade_id})</b>\n"
        f"{emoji} <b>{action or 'ENTER'}: {contract}</b> ({index_key} {timeframe})\n"
        f"{ord_line}"
        f"Score: <b>{score:+d}/100</b> ({bias})\n"
        f"Spot Entry: <code>{spot_entry:.2f}</code> | Option Entry: <code>₹{opt_entry:.2f}</code>\n"
        f"Size: <b>{lots} lot(s)</b> ({qty} qty) | Max Risk: <code>₹{max_risk_inr:,.0f}</code>\n"
        f"Hard Spot SL: <code>{stop_loss if stop_loss is not None else 'N/A'}</code>\n"
        f"Target 1: <code>{target_1 if target_1 is not None else 'N/A'}</code> (R:R {rr_txt}) | "
        f"Target 2: <code>{target_2 if target_2 is not None else 'N/A'}</code>\n"
        f"Time: {ts}"
    )


def format_trade_5min_update_telegram(
    trade_id: int,
    contract: str,
    index_key: str,
    spot_entry: float,
    live_spot: float,
    opt_entry: float,
    live_opt_ltp: float,
    stop_loss: Optional[float],
    target_1: Optional[float],
    target_2: Optional[float],
    unrealized_pnl: float,
    t1_hit: bool = False,
    timestamp_ist: Optional[str] = None,
    gross_pnl: Optional[float] = None,
    charges: Optional[float] = None,
    lots: int = 1,
    qty: int = 0,
    mode_label: str = "PAPER",
) -> str:
    """Format concise 5-minute progress update with full P&L breakdown for an active trade."""
    ts = timestamp_ist or datetime.now(ZoneInfo(IST_TIMEZONE)).strftime("%H:%M IST")
    pnl_emoji = "🟢" if unrealized_pnl >= 0 else "🔴"
    ret_pct = ((live_opt_ltp - opt_entry) / opt_entry * 100.0) if opt_entry > 0 else 0.0
    sl_dist = f"{abs(live_spot - stop_loss):.1f} pts" if stop_loss is not None else "N/A"
    next_tgt = target_2 if (t1_hit and target_2 is not None) else target_1
    tgt_label = "T2" if (t1_hit and target_2 is not None) else "T1"
    tgt_dist = f"{abs(next_tgt - live_spot):.1f} pts" if next_tgt is not None else "N/A"
    t1_tag = " | 🛡️ T1 Secured" if t1_hit else ""
    mode_tag = "LIVE" if "LIVE" in mode_label.upper() else "PAPER"
    qty_txt = f" ({lots}L / {qty} qty)" if qty > 0 else f" ({lots}L)"
    pnl_detail = (
        f" (Gross: ₹{gross_pnl:+,.0f} | Charges: ₹{charges:.0f})"
        if (gross_pnl is not None and charges is not None)
        else ""
    )
    return (
        f"⏱️ <b>[{mode_tag}] 5m UPDATE #{trade_id} — {contract}{qty_txt}</b>{t1_tag}\n"
        f"Spot: <code>{live_spot:.2f}</code> (Entry {spot_entry:.2f}) | "
        f"Option LTP: <code>₹{live_opt_ltp:.2f}</code> (Entry ₹{opt_entry:.2f}, {ret_pct:+.1f}%)\n"
        f"{pnl_emoji} <b>Open P&amp;L: ₹{unrealized_pnl:+,.0f}</b>{pnl_detail}\n"
        f"SL: <code>{stop_loss if stop_loss is not None else 'N/A'}</code> ({sl_dist} away) | "
        f"{tgt_label}: <code>{next_tgt if next_tgt is not None else 'N/A'}</code> ({tgt_dist} away)\n"
        f"Index: {index_key} | {ts}"
    )


def format_trade_milestone_telegram(
    trade_id: int,
    contract: str,
    live_spot: float,
    live_opt_ltp: float,
    target_1: float,
    new_stop_loss: float,
    target_2: Optional[float],
    unrealized_pnl: float,
    stage_title: str = "T1 HIT — SL TRAILED TO PROFIT LOCK",
    stage_reason: Optional[str] = None,
    timestamp_ist: Optional[str] = None,
) -> str:
    """Format trailing Stop Loss / profit-protection milestone notification."""
    ts = timestamp_ist or datetime.now(ZoneInfo(IST_TIMEZONE)).strftime("%H:%M IST")
    why = stage_reason or f"Spot moved favorably (T1 {target_1:.2f} | Spot {live_spot:.2f})"
    return (
        f"🛡️ <b>{stage_title} (#{trade_id})</b>\n"
        f"Contract: <b>{contract}</b>\n"
        f"{why}\n"
        f"Option LTP: <code>₹{live_opt_ltp:.2f}</code> | Open Net P&amp;L: <b>₹{unrealized_pnl:+,.0f}</b>\n"
        f"New Spot SL: <code>{new_stop_loss:.2f}</code> | Next Target: <code>{target_2 or 'Trail'}</code>\n"
        f"Time: {ts}"
    )


def format_trade_closed_telegram(
    trade_id: int,
    contract: str,
    outcome_status: str,
    reason: str,
    spot_entry: float,
    exit_spot: float,
    opt_entry: float,
    opt_exit: float,
    lots: int,
    charges: float,
    net_pnl: float,
    timestamp_ist: Optional[str] = None,
    mode_label: str = "PAPER",
) -> str:
    """Format final trade exit notification (SL Hit, Target Hit, EOD, or Manual Close)."""
    ts = timestamp_ist or datetime.now(ZoneInfo(IST_TIMEZONE)).strftime("%H:%M:%S IST")
    mode_tag = "[LIVE DHAN] " if "LIVE" in mode_label.upper() else ""
    if outcome_status == "TARGET_HIT" or net_pnl > 0:
        header = f"🎯 <b>{mode_tag}{outcome_status} — TRADE CLOSED (#{trade_id})</b>"
    elif outcome_status == "SL_HIT":
        header = f"🛑 <b>{mode_tag}SL HIT — TRADE CLOSED (#{trade_id})</b>"
    else:
        header = f"⚡ <b>{mode_tag}TRADE CLOSED (#{trade_id} • {outcome_status})</b>"
    ret_pct = ((opt_exit - opt_entry) / opt_entry * 100.0) if opt_entry > 0 else 0.0
    return (
        f"{header}\n"
        f"Contract: <b>{contract}</b> ({lots} lot(s))\n"
        f"Reason: {reason}\n"
        f"Spot: <code>{spot_entry:.2f}</code> → <code>{exit_spot:.2f}</code>\n"
        f"Option LTP: <code>₹{opt_entry:.2f}</code> → <code>₹{opt_exit:.2f}</code> ({ret_pct:+.1f}%)\n"
        f"Final Net P&L: <b>₹{net_pnl:+,.0f}</b> (Est. Charges: ₹{charges:.0f})\n"
        f"Time: {ts}"
    )


def send_telegram_message(bot_token: str, chat_id: str, html_text: str, timeout: int = 8) -> Tuple[bool, str]:
    """Send an HTML-formatted message via Telegram Bot API."""
    token, cid = resolve_telegram_credentials(bot_token, chat_id)
    if not token or not cid:
        return False, "Missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID."

    resp = requests.post(
        f"https://api.telegram.org/bot{token}/sendMessage",
        json={"chat_id": cid, "text": html_text, "parse_mode": "HTML"},
        timeout=timeout,
    )
    if resp.status_code == 200 and resp.json().get("ok"):
        return True, "Telegram message sent!"
    return False, f"Telegram error ({resp.status_code}): {resp.text[:160]}"


def save_env_values(updates: Dict[str, str], env_path: Optional[Path] = None) -> None:
    """Persist key=value settings to local .env safely without deleting other keys."""
    path = env_path or (Path(__file__).resolve().parent / ".env")
    existing: Dict[str, str] = {}
    if path.exists():
        for line in path.read_text().splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or "=" not in stripped:
                continue
            k, v = stripped.split("=", 1)
            existing[k.strip()] = v.strip()

    for k, v in updates.items():
        if v:
            existing[k] = v.strip()
            os.environ[k] = v.strip()

    lines = [f"{k}={v}" for k, v in existing.items()]
    path.write_text("\n".join(lines) + "\n")


def dispatch_notifications(
    alert: TriggerAlert,
    enable_macos_notify: bool = True,
    enable_sound: bool = True,
    enable_telegram: bool = False,
    telegram_token: str = "",
    telegram_chat_id: str = "",
) -> str:
    """Send desktop notification / sound / Telegram message for a new trigger."""
    status_parts = []
    title = f"{alert.action}: {alert.contract} [{alert.score:+d}]"
    body = (
        f"Spot: {alert.spot:.2f} | Entry: {alert.entry_zone} | "
        f"SL: {alert.invalidation or 'N/A'} | T1: {alert.target or 'N/A'}"
    )

    if enable_macos_notify:
        try:
            safe_title = title.replace('"', "'")
            safe_body = body.replace('"', "'")
            subprocess.run(
                [
                    "osascript",
                    "-e",
                    f'display notification "{safe_body}" with title "{safe_title}"',
                ],
                check=False,
                timeout=3,
                capture_output=True,
            )
            status_parts.append("macOS notification sent")
        except Exception:
            pass

    if enable_sound:
        try:
            subprocess.Popen(
                ["afplay", "/System/Library/Sounds/Glass.aiff"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            status_parts.append("sound played")
        except Exception:
            pass

    if enable_telegram:
        try:
            ok, msg = send_telegram_message(
                telegram_token,
                telegram_chat_id,
                format_telegram_alert(alert),
            )
            status_parts.append("Telegram sent" if ok else msg)
        except Exception as exc:
            status_parts.append(f"Telegram failed ({exc})")

    return ", ".join(status_parts)
