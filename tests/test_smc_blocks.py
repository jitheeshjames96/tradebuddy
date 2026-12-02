"""Unit tests for FVG, IFVG, Order Blocks, and Breaker Blocks."""

import pandas as pd

from analysis.smc_blocks import analyze_smc_blocks


def _make_df(bars):
    idx = pd.date_range("2026-12-01 09:15", periods=len(bars), freq="5min", tz="Asia/Kolkata")
    return pd.DataFrame(bars, columns=["open", "high", "low", "close", "volume"], index=idx)


def test_bullish_fvg_ob_and_breaker_promotion():
    # Bar 1: bearish candle (OB candidate: 100..103)
    # Bar 2: massive bullish displacement (101 -> 112)
    # Bar 3: low=108 > bar 1 high=103 => Bullish FVG [103, 108]
    # Bar 4-5: price breaks sharply down and closes below OB bottom (100) -> promotes Bullish OB to Bearish Breaker Block!
    bars = [
        (104, 105, 102, 103, 1000),
        (103, 103, 100, 101, 1200),  # Bearish OB candidate [100, 103]
        (101, 112, 101, 111, 3000),  # Strong bullish displacement
        (111, 114, 108, 113, 2000),  # Creates Bullish FVG [103, 108]
        (113, 113, 104, 105, 1500),  # Pullback into FVG
        (105, 106, 97, 98, 2800),    # Closes 98 < 100 -> Inverts FVG & breaks Bullish OB into Bearish BB
    ]
    df = _make_df(bars)
    smc = analyze_smc_blocks(df, min_fvg_atr_ratio=0.05, displacement_atr_mult=1.0)

    assert len(smc.fvgs) >= 1
    bull_fvg = [f for f in smc.fvgs if f.direction == "BULLISH"][0]
    assert bull_fvg.bottom == 103.0
    assert bull_fvg.top == 108.0
    assert bull_fvg.status == "INVERTED"

    assert any(ob.direction == "BULLISH" and ob.status == "BROKEN" for ob in smc.order_blocks)
    assert any(bb.direction == "BEARISH" and bb.bottom == 100.0 and bb.top == 103.0 for bb in smc.breaker_blocks)
