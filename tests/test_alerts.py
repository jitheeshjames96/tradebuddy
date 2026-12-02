"""Unit tests for the setup trigger & alert evaluation engine."""

from pathlib import Path

from alerts import evaluate_trigger, format_telegram_alert, save_env_values
from analysis.confluence import ConfluenceResult, TradePlan


def test_trigger_fires_above_threshold_and_skips_below():
    weak = ConfluenceResult(score=25, bias="BULLISH", key_entry_zone="25580-25600", trigger_ready=True)
    assert evaluate_trigger("NIFTY", "5m", 25610.0, "2026-12-02 10:15", weak, threshold=45) is None

    not_ready = ConfluenceResult(
        score=-60,
        bias="STRONG BEARISH",
        key_entry_zone="25582-25623",
        trigger_ready=False,
        trigger_status_note="Opposing BULLISH_DIV warning",
    )
    assert evaluate_trigger("NIFTY", "5m", 25563.0, "2026-12-02 10:45", not_ready, threshold=45) is None

    strong = ConfluenceResult(
        score=-52,
        bias="STRONG BEARISH",
        key_entry_zone="25800-25820",
        invalidation_level=25830.0,
        target_level=25600.0,
        trigger_ready=True,
        trade_plan=TradePlan(
            action="BUY PE",
            contract="NIFTY 25800 PE",
            spot_entry_low=25800.0,
            spot_entry_high=25820.0,
            spot_sl=25830.0,
            target_1=25600.0,
            target_2=25500.0,
            risk_reward=2.0,
            condition="Enter on rejection",
        ),
    )
    alert = evaluate_trigger("NIFTY", "5m", 25795.0, "2026-12-02 10:15", strong, threshold=45, lots=2)
    assert alert is not None
    assert alert.score == -52
    assert alert.bar_key == "NIFTY|5m|2026-12-02 10:15|BEAR"
    msg = format_telegram_alert(alert)
    assert "BUY PE: NIFTY 25800 PE" in msg
    assert "2 lots" in msg or "2 lot(s)" in msg


def test_save_env_values_preserves_existing(tmp_path: Path):
    env_file = tmp_path / ".env"
    env_file.write_text("DATA_PROVIDER=free\n")
    save_env_values({"TELEGRAM_BOT_TOKEN": "123:abc", "TELEGRAM_CHAT_ID": "999"}, env_path=env_file)
    content = env_file.read_text()
    assert "DATA_PROVIDER=free" in content
    assert "TELEGRAM_BOT_TOKEN=123:abc" in content
    assert "TELEGRAM_CHAT_ID=999" in content
