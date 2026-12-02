"""Tests for automated SL/Target management, DB deduplication, and 5-minute Telegram updates."""

from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd

from alerts import TriggerAlert
from analysis.trade_manager import manage_open_trades, notify_setup_signal, notify_trade_executed
from storage import TradingStorage


def test_setup_signal_telegram_deduplication(tmp_path: Path):
    db = TradingStorage(db_path=tmp_path / "t.db", database_url="")
    sent = []

    def fake_send(msg: str):
        sent.append(msg)
        return True, "ok"

    alert = TriggerAlert(
        timestamp="10:15:00",
        index_key="NIFTY",
        timeframe="5m",
        spot=25600.0,
        bias="STRONG BEARISH",
        score=-55,
        action="BUY PE",
        contract="NIFTY 25600 PE",
        entry_zone="25595-25615 (Bearish OB)",
        invalidation=25630.0,
        target=25500.0,
        target_2=25440.0,
        risk_reward=2.5,
        lots=1,
        bar_key="NIFTY|5m|2026-12-02 10:15|BEAR",
    )
    t0 = datetime(2026, 12, 2, 10, 15, 0)
    assert notify_setup_signal(db, alert, fake_send, cooldown_seconds=900, now_dt=t0) is True
    # Repeat exact same bar -> skipped
    assert notify_setup_signal(db, alert, fake_send, cooldown_seconds=900, now_dt=t0 + timedelta(seconds=30)) is False
    # Next candle 5m later for same contract/direction inside 15m cooldown -> skipped
    alert_next = TriggerAlert(**{**alert.__dict__, "bar_key": "NIFTY|5m|2026-12-02 10:20|BEAR"})
    assert notify_setup_signal(db, alert_next, fake_send, cooldown_seconds=900, now_dt=t0 + timedelta(minutes=5)) is False
    assert len(sent) == 1

    # After 16 minutes -> fresh bar allowed
    alert_later = TriggerAlert(**{**alert.__dict__, "bar_key": "NIFTY|5m|2026-12-02 10:35|BEAR"})
    assert notify_setup_signal(db, alert_later, fake_send, cooldown_seconds=900, now_dt=t0 + timedelta(minutes=16)) is True
    assert len(sent) == 2


def test_open_trade_5min_updates_t1_trail_and_t2_close(tmp_path: Path):
    db = TradingStorage(db_path=tmp_path / "t2.db", database_url="")
    sent = []

    def fake_send(msg: str):
        sent.append(msg)
        return True, "ok"

    assert db.record_signal(
        bar_key="MANUAL|NIFTY|5m|1",
        index_key="NIFTY",
        timeframe="5m",
        bias="STRONG BULLISH",
        score=58,
        spot_entry=25500.0,
        entry_zone="25490-25510",
        stop_loss=25460.0,
        target=25560.0,
        lots=1,
        option_contract="NIFTY 25500 CE",
        option_entry_price=120.0,
        status="PAPER_OPEN",
        action="BUY CE",
        target_2=25620.0,
        risk_reward=1.5,
    )
    row = db.get_trade_by_bar_key("MANUAL|NIFTY|5m|1")
    assert row is not None
    trade_id = int(row["id"])
    created_dt = datetime.strptime(row["created_at"], "%Y-%m-%d %H:%M:%S")
    mkt_base = created_dt.replace(hour=10, minute=0, second=0)

    # Align created_at to 10:00 inside market hours for deterministic timing test
    with db._connect() as conn:
        conn.execute("UPDATE trade_journal SET created_at = ? WHERE id = ?", (mkt_base.strftime("%Y-%m-%d %H:%M:%S"), trade_id))
        conn.commit()

    chain = pd.DataFrame([{"strike": 25500.0, "ce_ltp": 135.0, "pe_ltp": 95.0}])

    # 1. Execution notification sent once (duplicate suppressed)
    assert notify_trade_executed(
        db, trade_id, "NIFTY", "5m", "NIFTY 25500 CE", "BUY CE", 1,
        25500.0, 120.0, 25460.0, 25560.0, 25620.0, 1.5, 1500.0, 58, "STRONG BULLISH", fake_send, now_dt=mkt_base
    ) is True
    assert notify_trade_executed(
        db, trade_id, "NIFTY", "5m", "NIFTY 25500 CE", "BUY CE", 1,
        25500.0, 120.0, 25460.0, 25560.0, 25620.0, 1.5, 1500.0, 58, "STRONG BULLISH", fake_send, now_dt=mkt_base
    ) is False
    assert len(sent) == 1

    # 2. Only 2 min later -> no 5m update
    evs = manage_open_trades(db, {"NIFTY": 25525.0}, {"NIFTY": chain}, send_fn=fake_send, now_ist=mkt_base + timedelta(minutes=2))
    assert evs == []
    assert len(sent) == 1

    # 3. At +5m -> sends 5m update with Net P&L, Gross P&L & Charges; calling again 20s later or same price does NOT duplicate
    evs = manage_open_trades(db, {"NIFTY": 25525.0}, {"NIFTY": chain}, send_fn=fake_send, now_ist=mkt_base + timedelta(minutes=5))
    assert len(evs) == 1 and evs[0].event_type == "UPDATE_5M"
    assert len(sent) == 2
    assert "Open P&amp;L:" in sent[1]
    assert "Gross:" in sent[1] and "Charges:" in sent[1]
    assert "+12.5%" in sent[1]
    evs_dup = manage_open_trades(db, {"NIFTY": 25525.0}, {"NIFTY": chain}, send_fn=fake_send, now_ist=mkt_base + timedelta(minutes=5, seconds=20))
    assert evs_dup == []
    assert len(sent) == 2

    # 4. At 50% move to T1 (25530) -> cuts SL risk in half (25480.0)
    chain_half = pd.DataFrame([{"strike": 25500.0, "ce_ltp": 140.0, "pe_ltp": 88.0}])
    evs_half = manage_open_trades(db, {"NIFTY": 25532.0}, {"NIFTY": chain_half}, send_fn=fake_send, now_ist=mkt_base + timedelta(minutes=6))
    assert len(evs_half) == 1 and evs_half[0].event_type == "TRAIL_HALF"
    assert db.get_trade_by_bar_key("MANUAL|NIFTY|5m|1")["stop_loss"] == 25480.0
    assert len(sent) == 3

    # 5. At 75% move to T1 (25545+) -> trails SL to Breakeven Shield (>= 25500)
    chain_be = pd.DataFrame([{"strike": 25500.0, "ce_ltp": 148.0, "pe_ltp": 82.0}])
    evs_be = manage_open_trades(db, {"NIFTY": 25548.0}, {"NIFTY": chain_be}, send_fn=fake_send, now_ist=mkt_base + timedelta(minutes=7))
    assert len(evs_be) == 1 and evs_be[0].event_type == "TRAIL_BE"
    assert db.get_trade_by_bar_key("MANUAL|NIFTY|5m|1")["stop_loss"] >= 25500.0
    assert len(sent) == 4

    # 6. Cross Target 1 (25560) -> trails SL to lock profit (25515.0) & marks t1_hit=1
    chain_t1 = pd.DataFrame([{"strike": 25500.0, "ce_ltp": 155.0, "pe_ltp": 75.0}])
    evs_t1 = manage_open_trades(db, {"NIFTY": 25565.0}, {"NIFTY": chain_t1}, send_fn=fake_send, now_ist=mkt_base + timedelta(minutes=8))
    assert len(evs_t1) == 1 and evs_t1[0].event_type == "T1"
    updated_row = db.get_trade_by_bar_key("MANUAL|NIFTY|5m|1")
    assert updated_row["stop_loss"] == 25515.0
    assert updated_row["t1_hit"] == 1
    assert len(sent) == 5

    # 7. Cross Target 2 (25620) -> auto-closes as TARGET_HIT & sends 1 Exit alert
    chain_t2 = pd.DataFrame([{"strike": 25500.0, "ce_ltp": 190.0, "pe_ltp": 55.0}])
    evs_t2 = manage_open_trades(db, {"NIFTY": 25625.0}, {"NIFTY": chain_t2}, send_fn=fake_send, now_ist=mkt_base + timedelta(minutes=9))
    assert len(evs_t2) == 1 and evs_t2[0].event_type == "TARGET_HIT"
    closed_row = db.get_trade_by_bar_key("MANUAL|NIFTY|5m|1")
    assert closed_row["status"] == "TARGET_HIT"
    assert closed_row["pnl_inr"] > 4000.0
    assert len(sent) == 6

    # 8. No more updates once closed
    assert manage_open_trades(db, {"NIFTY": 25630.0}, {"NIFTY": chain_t2}, send_fn=fake_send, now_ist=mkt_base + timedelta(minutes=15)) == []
    assert len(sent) == 6


def test_open_trade_sl_auto_close(tmp_path: Path):
    db = TradingStorage(db_path=tmp_path / "t3.db", database_url="")
    sent = []

    def fake_send(msg: str):
        sent.append(msg)
        return True, "ok"

    db.record_signal(
        bar_key="MANUAL|NIFTY|5m|SL1",
        index_key="NIFTY",
        timeframe="5m",
        bias="STRONG BEARISH",
        score=-55,
        spot_entry=25600.0,
        entry_zone="25590-25610",
        stop_loss=25630.0,
        target=25520.0,
        lots=1,
        option_contract="NIFTY 25600 PE",
        option_entry_price=140.0,
        status="PAPER_OPEN",
        action="BUY PE",
        target_2=25460.0,
    )
    chain_sl = pd.DataFrame([{"strike": 25600.0, "ce_ltp": 170.0, "pe_ltp": 118.0}])
    evs = manage_open_trades(
        db,
        {"NIFTY": 25635.0},
        {"NIFTY": chain_sl},
        send_fn=fake_send,
        now_ist=datetime(2026, 12, 2, 11, 0, 0),
    )
    assert len(evs) == 1 and evs[0].event_type == "SL_HIT"
    row = db.get_trade_by_bar_key("MANUAL|NIFTY|5m|SL1")
    assert row["status"] == "SL_HIT"
    assert row["pnl_inr"] < 0
    assert len(sent) == 1 and "SL HIT" in sent[0]


def test_live_dhan_open_trade_triggers_broker_sell_on_target_exit(tmp_path: Path):
    db = TradingStorage(db_path=tmp_path / "t4.db", database_url="")
    sent = []
    broker_exits = []

    def fake_send(msg: str):
        sent.append(msg)
        return True, "ok"

    def fake_broker_exit(row, qty: int):
        broker_exits.append((str(row["security_id"]), int(qty)))
        return True, "Order 991122", 188.0

    db.record_signal(
        bar_key="LIVE_DHAN|NIFTY|5m|1",
        index_key="NIFTY",
        timeframe="5m",
        bias="STRONG BULLISH",
        score=60,
        spot_entry=25500.0,
        entry_zone="25490-25510",
        stop_loss=25460.0,
        target=25560.0,
        lots=1,
        option_contract="NIFTY 25500 CE",
        option_entry_price=120.0,
        status="LIVE_OPEN",
        action="BUY CE",
        target_2=25620.0,
        expiry="08-Dec-2026",
        lot_size=65,
        execution_mode="LIVE_DHAN",
        broker_order_id="112233",
        security_id="49081",
        exchange_segment="NSE_FNO",
    )
    chain_t2 = pd.DataFrame([{"strike": 25500.0, "ce_ltp": 185.0, "pe_ltp": 55.0}])
    evs = manage_open_trades(
        db,
        {"NIFTY": 25625.0},
        {"NIFTY": chain_t2},
        send_fn=fake_send,
        broker_exit_fn=fake_broker_exit,
        now_ist=datetime(2026, 12, 2, 12, 0, 0),
    )
    assert len(evs) == 1 and evs[0].event_type == "TARGET_HIT"
    assert broker_exits == [("49081", 65)]
    closed = db.get_trade_by_bar_key("LIVE_DHAN|NIFTY|5m|1")
    assert closed["status"] == "TARGET_HIT"
    assert closed["option_exit_price"] == 188.0
    assert "LIVE DHAN" in sent[0]

