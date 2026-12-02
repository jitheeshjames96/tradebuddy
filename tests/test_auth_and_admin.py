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
