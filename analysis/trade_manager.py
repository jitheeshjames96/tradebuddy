"""Automated Paper Trade Lifecycle Manager: SL, T1 Breakeven Trail, T2 Exit, EOD Square-Off & 5m Telegram Updates."""

from dataclasses import dataclass
from datetime import datetime
from typing import Callable, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import pandas as pd

from alerts import (
    TriggerAlert,
    format_telegram_alert,
    format_trade_5min_update_telegram,
    format_trade_closed_telegram,
    format_trade_executed_telegram,
    format_trade_milestone_telegram,
    is_indian_market_open,
)
from analysis.risk_manager import estimate_fno_charges
from config import INDICES, IST_TIMEZONE
from storage import TradingStorage, _lookup_live_option_ltp


TelegramSender = Callable[[str], Tuple[bool, str]]


@dataclass
class ManagedTradeEvent:
    """Summary of automated action taken on an open trade."""

    trade_id: int
    contract: str
    event_type: str  # "SL_HIT" | "TARGET_HIT" | "T1_TRAIL" | "EOD_CLOSE" | "UPDATE_5M"
    detail: str
    telegram_sent: bool = False


def _estimate_option_mark_price(
    entry_opt_px: float,
    spot_entry: float,
    live_spot: float,
    is_bull: bool,
    live_opt_ltp: Optional[float],
    assumed_delta: float = 0.50,
) -> float:
    """Use live Option Chain LTP if available, otherwise delta-approximate from spot change."""
    if live_opt_ltp is not None and live_opt_ltp > 0:
        return round(float(live_opt_ltp), 2)
    if entry_opt_px <= 0:
        return 0.0
    spot_diff = (live_spot - spot_entry) if is_bull else (spot_entry - live_spot)
    return round(max(1.0, entry_opt_px + spot_diff * assumed_delta), 2)


def _compute_net_pnl(entry_px: float, exit_px: float, qty: int) -> Tuple[float, float]:
    if entry_px <= 0 or exit_px <= 0 or qty <= 0:
        return 0.0, 0.0
    charges = estimate_fno_charges(entry_px, exit_px, qty)
    net_pnl = round((exit_px - entry_px) * qty - charges, 2)
    return charges, net_pnl


def _parse_dt(ts_str: str) -> Optional[datetime]:
    if not ts_str or not ts_str.strip():
        return None
    try:
        return datetime.strptime(ts_str.strip(), "%Y-%m-%d %H:%M:%S")
    except Exception:
        return None


def notify_setup_signal(
    db: TradingStorage,
    alert: TriggerAlert,
    send_fn: Optional[TelegramSender],
    cooldown_seconds: int = 900,
    now_dt: Optional[datetime] = None,
) -> bool:
    """Send deduplicated Telegram setup alert across sessions/workers."""
    if send_fn is None:
        return False

    bar_ok = db.claim_notification(
        dedup_key=f"SETUP_BAR|{alert.bar_key}",
        category="SETUP_BAR",
        min_interval_seconds=0,
        payload_hash=alert.bar_key,
        now_dt=now_dt,
    )
    if not bar_ok:
        return False

    cd_key = f"SETUP_CD|{alert.index_key}|{alert.timeframe}|{alert.action}|{alert.contract}"
    cd_ok = db.claim_notification(
        dedup_key=cd_key,
        category="SETUP_CD",
        min_interval_seconds=cooldown_seconds,
        payload_hash=f"{alert.score}:{round(alert.spot, 0)}",
        now_dt=now_dt,
    )
    if not cd_ok:
        return False

    ok, _ = send_fn(format_telegram_alert(alert))
    return ok


def notify_trade_executed(
    db: TradingStorage,
    trade_id: int,
    index_key: str,
    timeframe: str,
    contract: str,
    action: str,
    lots: int,
    spot_entry: float,
    opt_entry: float,
    stop_loss: Optional[float],
    target_1: Optional[float],
    target_2: Optional[float],
    risk_reward: Optional[float],
    max_risk_inr: float,
    score: int,
    bias: str,
    send_fn: Optional[TelegramSender],
    now_dt: Optional[datetime] = None,
) -> bool:
    """Send immediate, deduplicated Telegram alert when a trade is executed/logged."""
    if send_fn is None:
        return False
    if not db.claim_notification(f"EXEC|{trade_id}", category="EXEC", min_interval_seconds=0, now_dt=now_dt):
        return False

    qty = lots * INDICES[index_key].lot_size if index_key in INDICES else lots
    msg = format_trade_executed_telegram(
        trade_id=trade_id,
        index_key=index_key,
        timeframe=timeframe,
        contract=contract,
        action=action,
        lots=lots,
        qty=qty,
        spot_entry=spot_entry,
        opt_entry=opt_entry,
        stop_loss=stop_loss,
        target_1=target_1,
        target_2=target_2,
        risk_reward=risk_reward,
        max_risk_inr=max_risk_inr,
        score=score,
        bias=bias,
    )
    ok, _ = send_fn(msg)
    return ok


def notify_trade_manual_exit(
    db: TradingStorage,
    trade_row: pd.Series,
    outcome_status: str,
    exit_spot: float,
    exit_opt_px: float,
    reason: str,
    send_fn: Optional[TelegramSender],
    now_dt: Optional[datetime] = None,
) -> bool:
    """Send deduplicated Telegram exit summary when trader closes a journal trade manually."""
    if send_fn is None:
        return False
    trade_id = int(trade_row["id"])
    if not db.claim_notification(f"EXIT|{trade_id}", category="EXIT", min_interval_seconds=0, now_dt=now_dt):
        return False

    idx_k = str(trade_row.get("index_key", ""))
    lots = int(trade_row.get("lots") or 1)
    qty = lots * INDICES[idx_k].lot_size if idx_k in INDICES else lots
    entry_px = float(trade_row.get("option_entry_price") or 0.0)
    charges, net_pnl = _compute_net_pnl(entry_px, exit_opt_px, qty)
    msg = format_trade_closed_telegram(
        trade_id=trade_id,
        contract=str(trade_row.get("option_contract") or idx_k),
        outcome_status=outcome_status,
        reason=reason,
        spot_entry=float(trade_row.get("spot_entry") or 0.0),
        exit_spot=exit_spot,
        opt_entry=entry_px,
        opt_exit=exit_opt_px,
        lots=lots,
        charges=charges,
        net_pnl=net_pnl,
    )
    ok, _ = send_fn(msg)
    return ok


def manage_open_trades(
    db: TradingStorage,
    spot_map: Dict[str, float],
    chain_map: Dict[str, pd.DataFrame],
    send_fn: Optional[TelegramSender] = None,
    auto_close_enabled: bool = True,
    close_on_t1: bool = False,
    is_demo: bool = False,
    now_ist: Optional[datetime] = None,
) -> List[ManagedTradeEvent]:
    """Check all PAPER_OPEN trades for SL, T1 breakeven trail, T2 exit, EOD square-off, and 5m updates."""
    now = now_ist or datetime.now(ZoneInfo(IST_TIMEZONE))
    now_naive = now.replace(tzinfo=None) if now.tzinfo else now
    open_df = db.get_open_paper_trades()
    if open_df.empty:
        return []

    events: List[ManagedTradeEvent] = []
    today_str = now.strftime("%Y-%m-%d")

    for _, row in open_df.iterrows():
        trade_id = int(row["id"])
        idx_k = str(row.get("index_key", ""))
        timeframe = str(row.get("timeframe", "5m"))
        contract = str(row.get("option_contract") or idx_k)
        cur_spot = spot_map.get(idx_k)
        if cur_spot is None or cur_spot <= 0:
            continue

        lots = int(row.get("lots") or 1)
        qty = lots * INDICES[idx_k].lot_size if idx_k in INDICES else lots
        spot_entry = float(row.get("spot_entry") or cur_spot)
        entry_px = float(row.get("option_entry_price") or 0.0)
        stop_loss = float(row["stop_loss"]) if pd.notna(row.get("stop_loss")) and row.get("stop_loss") else None
        target_1 = float(row["target"]) if pd.notna(row.get("target")) and row.get("target") else None
        target_2 = float(row["target_2"]) if pd.notna(row.get("target_2")) and row.get("target_2") else None
        t1_hit = bool(int(row.get("t1_hit") or 0))
        direction = str(row.get("direction", "")).upper()
        is_bull = direction == "BULLISH" or ("CE" in contract.upper() and "PE" not in contract.upper())

        live_ltp = _lookup_live_option_ltp(contract, chain_map.get(idx_k))
        mark_px = _estimate_option_mark_price(entry_px, spot_entry, cur_spot, is_bull, live_ltp)
        charges, net_pnl = _compute_net_pnl(entry_px, mark_px, qty)

        # 1. Auto-Close Checks (Hard/Trailed SL, T2, T1, Intraday EOD)
        if auto_close_enabled:
            sl_hit = stop_loss is not None and (
                (cur_spot <= stop_loss) if is_bull else (cur_spot >= stop_loss)
            )
            if sl_hit:
                status = "CLOSED" if t1_hit else "SL_HIT"
                reason = "Trailed Breakeven SL hit after T1" if t1_hit else f"Hard Spot SL ({stop_loss:.2f}) hit"
                db.update_trade_outcome(trade_id, status, net_pnl, mark_px, reason)
                tg_sent = False
                if send_fn and db.claim_notification(f"EXIT|{trade_id}", "EXIT", 0, now_dt=now_naive):
                    tg_sent, _ = send_fn(
                        format_trade_closed_telegram(
                            trade_id, contract, status, reason, spot_entry, cur_spot,
                            entry_px, mark_px, lots, charges, net_pnl,
                        )
                    )
                events.append(ManagedTradeEvent(trade_id, contract, status, reason, tg_sent))
                continue

            t2_hit = target_2 is not None and (
                (cur_spot >= target_2) if is_bull else (cur_spot <= target_2)
            )
            if t2_hit:
                reason = f"Target 2 ({target_2:.2f}) reached"
                db.update_trade_outcome(trade_id, "TARGET_HIT", net_pnl, mark_px, reason)
                tg_sent = False
                if send_fn and db.claim_notification(f"EXIT|{trade_id}", "EXIT", 0, now_dt=now_naive):
                    tg_sent, _ = send_fn(
                        format_trade_closed_telegram(
                            trade_id, contract, "TARGET_HIT", reason, spot_entry, cur_spot,
                            entry_px, mark_px, lots, charges, net_pnl,
                        )
                    )
                events.append(ManagedTradeEvent(trade_id, contract, "TARGET_HIT", reason, tg_sent))
                continue

            t1_crossed = target_1 is not None and (
                (cur_spot >= target_1) if is_bull else (cur_spot <= target_1)
            )
            if t1_crossed:
                if close_on_t1 or target_2 is None:
                    reason = f"Target 1 ({target_1:.2f}) reached"
                    db.update_trade_outcome(trade_id, "TARGET_HIT", net_pnl, mark_px, reason)
                    tg_sent = False
                    if send_fn and db.claim_notification(f"EXIT|{trade_id}", "EXIT", 0, now_dt=now_naive):
                        tg_sent, _ = send_fn(
                            format_trade_closed_telegram(
                                trade_id, contract, "TARGET_HIT", reason, spot_entry, cur_spot,
                                entry_px, mark_px, lots, charges, net_pnl,
                            )
                        )
                    events.append(ManagedTradeEvent(trade_id, contract, "TARGET_HIT", reason, tg_sent))
                    continue
                elif not t1_hit:
                    # Trail SL to Spot Entry (Breakeven) and protect profits cleanly
                    be_sl = round(spot_entry, 2)
                    trail_note = f"T1 ({target_1:.2f}) hit — SL trailed to Breakeven ({be_sl:.2f})"
                    db.trail_trade_stop_loss(trade_id, be_sl, trail_note, mark_t1_hit=True)
                    tg_sent = False
                    if send_fn and db.claim_notification(f"T1|{trade_id}", "T1_TRAIL", 0, now_dt=now_naive):
                        tg_sent, _ = send_fn(
                            format_trade_milestone_telegram(
                                trade_id, contract, cur_spot, mark_px, target_1, be_sl, target_2, net_pnl
                            )
                        )
                    events.append(ManagedTradeEvent(trade_id, contract, "T1_TRAIL", trail_note, tg_sent))
                    continue

            trade_date = str(row.get("trade_date", today_str))
            eod_due = (
                timeframe in ("1m", "5m", "15m")
                and not is_demo
                and (
                    today_str > trade_date
                    or (today_str == trade_date and (now.hour, now.minute) >= (15, 20))
                )
            )
            if eod_due:
                reason = "Intraday EOD Square-Off (15:20 IST)"
                db.update_trade_outcome(trade_id, "CLOSED", net_pnl, mark_px, reason)
                tg_sent = False
                if send_fn and db.claim_notification(f"EXIT|{trade_id}", "EXIT", 0, now_dt=now_naive):
                    tg_sent, _ = send_fn(
                        format_trade_closed_telegram(
                            trade_id, contract, "CLOSED", reason, spot_entry, cur_spot,
                            entry_px, mark_px, lots, charges, net_pnl,
                        )
                    )
                events.append(ManagedTradeEvent(trade_id, contract, "EOD_CLOSE", reason, tg_sent))
                continue

        # 2. Periodic 5-Minute Live Update (Only while market open or demo, and deduplicated)
        if send_fn is None:
            continue
        if not is_demo and not is_indian_market_open(now):
            continue

        last_upd_dt = _parse_dt(str(row.get("last_update_at") or ""))
        created_dt = _parse_dt(str(row.get("created_at") or ""))
        ref_dt = last_upd_dt or created_dt
        if ref_dt is not None and (now_naive - ref_dt).total_seconds() < 280:
            continue

        prev_spot = float(row.get("last_notified_spot") or 0.0)
        prev_ltp = float(row.get("last_notified_ltp") or 0.0)
        # Skip duplicate update if prices have not moved at all since last 5m update
        if last_upd_dt is not None and abs(cur_spot - prev_spot) < 0.05 and abs(mark_px - prev_ltp) < 0.05:
            continue

        bucket_5m = int(now_naive.timestamp() // 300)
        if db.claim_notification(f"UPD5M|{trade_id}|{bucket_5m}", "UPD5M", min_interval_seconds=270, now_dt=now_naive):
            gross_pnl = round((mark_px - entry_px) * qty, 2) if (entry_px > 0 and mark_px > 0 and qty > 0) else 0.0
            ok, _ = send_fn(
                format_trade_5min_update_telegram(
                    trade_id=trade_id,
                    contract=contract,
                    index_key=idx_k,
                    spot_entry=spot_entry,
                    live_spot=cur_spot,
                    opt_entry=entry_px,
                    live_opt_ltp=mark_px,
                    stop_loss=stop_loss,
                    target_1=target_1,
                    target_2=target_2,
                    unrealized_pnl=net_pnl,
                    t1_hit=t1_hit,
                    gross_pnl=gross_pnl,
                    charges=charges,
                    lots=lots,
                    qty=qty,
                )
            )
            if ok:
                db.mark_trade_update_sent(trade_id, cur_spot, mark_px, sent_at=now_naive)
                events.append(
                    ManagedTradeEvent(
                        trade_id,
                        contract,
                        "UPDATE_5M",
                        f"5m update sent (Spot {cur_spot:.2f}, P&L ₹{net_pnl:+,.0f})",
                        True,
                    )
                )

    return events

