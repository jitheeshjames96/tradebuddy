"""Unit tests for SQLite TradingStorage and RiskManager."""

from pathlib import Path

import pandas as pd

from analysis.risk_manager import compute_risk_plan, estimate_fno_charges
from config import INDICES, get_effective_lot_size
from storage import TradingStorage, _normalize_pg_url, enrich_journal_with_live_prices


def test_storage_journal_and_oi_snapshots(tmp_path: Path):
    db = TradingStorage(db_path=tmp_path / "test_trading.db")

    inserted = db.record_signal(
        bar_key="NIFTY|5m|2026-12-02 10:00|BULL",
        index_key="NIFTY",
        timeframe="5m",
        bias="STRONG BULLISH",
        score=55,
        spot_entry=25600.0,
        entry_zone="25585-25605",
        stop_loss=25575.0,
        target=25700.0,
        lots=2,
        option_contract="NIFTY 25600 CE",
        option_entry_price=120.0,
        status="PAPER_OPEN",
    )
    assert inserted is True
    # Duplicate bar_key should be ignored cleanly
    assert (
        db.record_signal(
            bar_key="NIFTY|5m|2026-12-02 10:00|BULL",
            index_key="NIFTY",
            timeframe="5m",
            bias="STRONG BULLISH",
            score=55,
            spot_entry=25600.0,
            entry_zone="25585-25605",
            stop_loss=25575.0,
            target=25700.0,
        )
        is False
    )

    journal = db.get_journal()
    assert len(journal) == 1
    trade_id = int(journal.iloc[0]["id"])
    db.update_trade_outcome(trade_id, "TARGET_HIT", pnl_inr=3000.0, option_exit_price=140.0, notes="Clean bounce")

    stats = db.get_journal_stats()
    assert stats["closed_trades"] == 1
    assert stats["win_rate"] == 100.0
    assert stats["total_pnl"] == 3000.0
    assert db.get_daily_pnl() == 3000.0

    saved = db.save_oi_snapshot("NIFTY", "08-Dec-2026", 25600.0, 0.67, 1.07, 25700.0, 2500000, 1700000, 100000, 120000)
    assert saved is True
    # Throttled within min_interval_seconds
    assert db.save_oi_snapshot("NIFTY", "08-Dec-2026", 25605.0, 0.68, 1.08, 25700.0, 2500000, 1700000, 100000, 120000) is False
    hist = db.get_oi_history("NIFTY")
    assert len(hist) == 1


def test_risk_plan_and_daily_loss_halt():
    plan = compute_risk_plan(
        index_key="NIFTY",
        capital_inr=100000.0,
        risk_per_trade_pct=1.0,
        daily_max_loss_pct=3.0,
        daily_pnl_inr=-3500.0,
        spot=25600.0,
        invalidation_level=25570.0,
        option_ltp=120.0,
    )
    assert plan.recommended_lots >= 1
    assert plan.lot_size == 65
    assert INDICES["FINNIFTY"].lot_size == 60
    assert get_effective_lot_size("SENSEX", "24-Dec-2026") == 20
    assert get_effective_lot_size("SENSEX", "07-Jan-2027") == 25
    assert plan.trading_halted is True
    assert estimate_fno_charges(120.0, 140.0, 65) > 40.0


def test_enrich_journal_live_pnl(tmp_path: Path):
    db = TradingStorage(db_path=tmp_path / "live_test.db", database_url="")
    db.record_signal(
        bar_key="NIFTY|5m|2026-12-02 11:00|BEAR",
        index_key="NIFTY",
        timeframe="5m",
        bias="STRONG BEARISH",
        score=-60,
        spot_entry=25600.0,
        entry_zone="25585-25615",
        stop_loss=25625.0,
        target=25500.0,
        lots=1,
        option_contract="NIFTY 25600 PE",
        option_entry_price=100.0,
        status="PAPER_OPEN",
        action="BUY PE",
        target_2=25450.0,
        risk_reward=2.5,
        expiry="08-Dec-2026",
        lot_size=65,
    )
    jdf = db.get_journal()
    chain = pd.DataFrame([{"strike": 25600.0, "ce_ltp": 95.0, "pe_ltp": 130.0}])
    enriched = enrich_journal_with_live_prices(jdf, {"NIFTY": 25560.0}, {("NIFTY", "08-Dec-2026"): chain})
    assert enriched.iloc[0]["live_spot"] == 25560.0
    assert enriched.iloc[0]["live_opt_ltp"] == 130.0
    assert enriched.iloc[0]["lot_size"] == 65
    assert enriched.iloc[0]["qty"] == 65
    assert enriched.iloc[0]["prem_chg_pts"] == 30.0
    assert enriched.iloc[0]["prem_chg_pct"] == 30.0
    # (130 - 100) * 65 = +1950 gross minus charges > +1800 net
    assert enriched.iloc[0]["live_net_pnl"] > 1800.0
    assert enriched.iloc[0]["action"] == "BUY PE"
    assert enriched.iloc[0]["target_2"] == 25450.0
    assert db.has_active_setup_or_trade("NIFTY", "BEARISH") == "ACTIVE_TRADE"


def test_postgres_unreachable_falls_back_to_sqlite(tmp_path: Path):
    norm = _normalize_pg_url("postgresql://postgres:MyPass@30014@aws-0-ap-south-1.pooler.supabase.com:6543/postgres")
    assert "MyPass%4030014@aws-0-ap-south-1.pooler.supabase.com:6543" in norm
    assert "sslmode=require" in norm

    db = TradingStorage(
        db_path=tmp_path / "fallback.db",
        database_url="postgresql://postgres:pass@db.fakeproj.supabase.co:5432/postgres?connect_timeout=1",
    )
    assert db.is_postgres is False
    assert "SQLite" in db.backend_name
    assert "Session Pooler" in db.pg_error
    assert db.get_journal().empty
