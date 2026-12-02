"""Setup Trigger & Alert Engine (Live Banner, macOS Notification/Sound, Precise Telegram Bot)."""

import os
import subprocess
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Dict, Optional, Tuple

import requests

from analysis.confluence import ConfluenceResult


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
    threshold: int = 45,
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


def send_telegram_message(bot_token: str, chat_id: str, html_text: str, timeout: int = 8) -> Tuple[bool, str]:
    """Send an HTML-formatted message via Telegram Bot API."""
    token = _resolve_secret("TELEGRAM_BOT_TOKEN", bot_token)
    cid = _resolve_secret("TELEGRAM_CHAT_ID", chat_id)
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
