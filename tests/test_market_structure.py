"""Unit tests for market structure detection (Swings, BOS, CHoCH, EQH/EQL, Sweeps)."""

import pandas as pd

from analysis.market_structure import analyze_market_structure, detect_swings


def _make_df(bars):
    idx = pd.date_range("2026-12-01 09:15", periods=len(bars), freq="5min", tz="Asia/Kolkata")
    return pd.DataFrame(bars, columns=["open", "high", "low", "close", "volume"], index=idx)


def test_swing_bos_and_choch():
    # Build clear downtrend swing high (bar 3 = 110) then break above 110 -> BULLISH,
    # followed by swing low (bar 9 = 104) then break below 104 -> CHoCH BEARISH.
    bars = [
        (100, 102, 99, 101, 1000),
        (101, 104, 100, 103, 1000),
        (103, 107, 102, 106, 1000),
        (106, 110, 105, 108, 1000),  # Swing high at 110
        (108, 108, 103, 104, 1000),
        (104, 105, 101, 102, 1000),
        (102, 106, 101, 105, 1000),  # Confirms swing high at i=5; bar 6 ready
        (105, 112, 105, 111, 1500),  # Close 111 > 110 -> BULLISH BOS
        (111, 113, 108, 109, 1000),
        (109, 109, 104, 105, 1000),  # Swing low at 104
        (105, 107, 105, 106, 1000),
        (106, 108, 106, 107, 1000),  # Confirms swing low at 104
        (107, 107, 102, 103, 1800),  # Close 103 < 104 -> BEARISH CHoCH
    ]
    df = _make_df(bars)
    swings = detect_swings(df, left=2, right=2)
    assert any(s.kind == "HIGH" and s.price == 110.0 for s in swings)
    assert any(s.kind == "LOW" and s.price == 104.0 for s in swings)

    res = analyze_market_structure(df, left=2, right=2)
    assert res.trend == "BEARISH"
    assert any(ev.event_type == "BOS" and ev.direction == "BULLISH" for ev in res.events)
    assert any(ev.event_type == "CHoCH" and ev.direction == "BEARISH" for ev in res.events)


def test_liquidity_sweep_detection():
    bars = [
        (100, 101, 99, 100, 1000),
        (100, 103, 99, 102, 1000),
        (102, 108, 101, 105, 1000),  # Swing high 108
        (105, 106, 102, 103, 1000),
        (103, 104, 101, 102, 1000),  # Swing high 108 confirmed here
        (102, 109, 102, 106, 1500),  # Wick 109 > 108, close 106 <= 108 -> BSL_SWEEP
    ]
    df = _make_df(bars)
    res = analyze_market_structure(df, left=2, right=2)
    assert any(liq.kind == "BSL_SWEEP" and liq.price == 108.0 for liq in res.liquidity)
