"""Unit tests for CVD and Support/Resistance levels."""

import pandas as pd

from analysis.cvd import compute_cvd
from analysis.support_resistance import analyze_support_resistance


def test_cvd_pressure_and_daily_reset():
    idx = pd.DatetimeIndex(
        [
            "2026-12-01 09:15+05:30",
            "2026-12-01 09:20+05:30",
            "2026-12-02 09:15+05:30",
        ]
    )
    df = pd.DataFrame(
        [
            {"open": 100, "high": 110, "low": 100, "close": 110, "volume": 1000},  # +1000 delta
            {"open": 110, "high": 110, "low": 100, "close": 100, "volume": 400},   # -400 delta -> day1 cvd 600
            {"open": 100, "high": 105, "low": 100, "close": 105, "volume": 500},   # +500 delta -> day2 reset cvd 500
        ],
        index=idx,
    )
    res = compute_cvd(df, reset_daily=True)
    assert res.volume_available is True
    assert list(res.series["delta"]) == [1000.0, -400.0, 500.0]
    assert list(res.series["cvd"]) == [1000.0, 600.0, 500.0]


def test_support_resistance_pdh_pdl_and_orb():
    idx = pd.DatetimeIndex(
        [
            "2026-12-01 09:15+05:30",
            "2026-12-01 15:25+05:30",
            "2026-12-02 09:15+05:30",
            "2026-12-02 09:20+05:30",
            "2026-12-02 09:35+05:30",
        ]
    )
    df = pd.DataFrame(
        [
            {"open": 24000, "high": 24150, "low": 23950, "close": 24100, "volume": 1000},
            {"open": 24100, "high": 24200, "low": 24050, "close": 24180, "volume": 1000},
            {"open": 24190, "high": 24250, "low": 24160, "close": 24220, "volume": 1000},
            {"open": 24220, "high": 24280, "low": 24200, "close": 24240, "volume": 1000},
            {"open": 24240, "high": 24260, "low": 24190, "close": 24210, "volume": 1000},
        ],
        index=idx,
    )
    sr = analyze_support_resistance(df, orb_minutes=15)
    assert sr.pdh == 24200.0
    assert sr.pdl == 23950.0
    assert sr.pdc == 24180.0
    assert sr.orh == 24280.0
    assert sr.orl == 24160.0
    assert sr.nearest_support is not None
    assert sr.nearest_resistance is not None
