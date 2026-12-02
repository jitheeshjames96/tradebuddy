"""Unit tests for Google auth helper and backend user session/activity tracking."""

from pathlib import Path

from auth import parse_admin_emails
from storage import TradingStorage


def test_parse_admin_emails():
    emails = parse_admin_emails(" JitheeshJames96@gmail.com , admin@example.com ")
    assert emails == {"jitheeshjames96@gmail.com", "admin@example.com"}
    assert parse_admin_emails("") == set()


def test_user_sessions_and_admin_insights(tmp_path: Path):
    db = TradingStorage(db_path=tmp_path / "users_test.db")
    db.record_user_activity(
        session_id="sess-1",
        user_email="jitheeshjames96@gmail.com",
        user_name="Jitheesh",
        auth_provider="google",
        event_type="LOGIN",
        detail="Opened NIFTY (5m)",
        last_index="NIFTY",
        last_timeframe="5m",
    )
    db.record_user_activity(
        session_id="sess-1",
        user_email="jitheeshjames96@gmail.com",
        user_name="Jitheesh",
        auth_provider="google",
        event_type="PAPER_TRADE",
        detail="Logged NIFTY 25550 PE",
        last_index="NIFTY",
        last_timeframe="5m",
    )
    db.record_user_activity(
        session_id="sess-2",
        user_email="guest@gmail.com",
        user_name="Guest",
        auth_provider="google",
        event_type="LOGIN",
        detail="Opened BANKNIFTY (15m)",
        last_index="BANKNIFTY",
        last_timeframe="15m",
    )

    insights = db.get_admin_insights()
    assert insights["total_unique_users"] == 2
    assert insights["total_sessions"] == 2
    assert insights["active_sessions_today"] == 2
    assert insights["total_events"] == 3
    assert len(insights["users_summary"]) == 2
    assert len(insights["daily_active_users"]) == 1


def test_admin_insights_pnl_and_equity_curve(tmp_path: Path):
    db = TradingStorage(db_path=tmp_path / "admin_pnl.db", database_url="")
    db.record_signal("k1", "NIFTY", "5m", "STRONG BULLISH", 55, 25500, "25490-25510", 25460, 25600, status="PAPER_OPEN")
    t1 = db.get_trade_by_bar_key("k1")["id"]
    db.update_trade_outcome(t1, "TARGET_HIT", 2400.0, 160.0, "Won")

    db.record_signal("k2", "BANKNIFTY", "5m", "STRONG BEARISH", -55, 63400, "63380-63420", 63500, 63100, status="PAPER_OPEN")
    t2 = db.get_trade_by_bar_key("k2")["id"]
    db.update_trade_outcome(t2, "SL_HIT", -1200.0, 90.0, "SL hit")

    insights = db.get_admin_insights()
    ps = insights["pnl_summary"]
    assert ps["closed_trades"] == 2
    assert ps["wins"] == 1
    assert ps["losses"] == 1
    assert ps["win_rate"] == 50.0
    assert ps["total_pnl"] == 1200.0
    assert ps["profit_factor"] == 2.0
    assert ps["max_drawdown"] == 1200.0
    assert len(insights["equity_curve"]) == 2
    assert len(insights["pnl_by_index"]) == 2
    assert len(insights["pnl_by_status"]) == 2
