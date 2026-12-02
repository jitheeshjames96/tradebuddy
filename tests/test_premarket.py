"""Unit tests for Pre-Market & Global Futures analysis and Telegram brief formatting."""

from analysis.premarket import GlobalCue, PremarketBrief, format_premarket_telegram


def test_format_premarket_telegram():
    brief = PremarketBrief(
        generated_at_ist="02-Dec-2026 07:45 IST",
        session_label="PRE-MARKET BRIEF (Before 08:00 / Open)",
        gift_nifty=25680.0,
        gift_nifty_chg=80.0,
        gift_nifty_chg_pct=0.31,
        gift_nifty_ts="02-Dec-2026 07:40",
        nifty_prev_close=25600.0,
        expected_gap_pts=80.0,
        expected_gap_label="GAP UP (+80 pts)",
        global_cues=[
            GlobalCue("S&P 500 Futures", "ES=F", 7410.0, 7380.0, 0.41),
            GlobalCue("Nasdaq 100 Futures", "NQ=F", 27420.0, 27300.0, 0.44),
        ],
        global_score=55,
        market_view="BULLISH",
        pdh=25813.85,
        pdl=25536.80,
        pwh=26100.0,
        pwl=25343.80,
        key_call_wall=26000.0,
        key_put_wall=25500.0,
        pcr_oi=0.95,
        smc_levels_summary="Bullish OB 25550-25580",
        recommendation="Wait for 15m ORB pullback toward 25600 before entering CE.",
    )
    msg = format_premarket_telegram(brief)
    assert "GIFT Nifty" in msg
    assert "25,680.0" in msg
    assert "GAP UP (+80 pts)" in msg
    assert "S&P 500 Futures" in msg
    assert "PDH / PDL" in msg
