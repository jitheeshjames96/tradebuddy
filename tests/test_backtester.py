"""Unit tests for the zero-lookahead walk-forward backtester."""

from analysis.backtester import run_walk_forward_backtest
from data.demo_data import generate_demo_ohlcv


def test_walk_forward_backtester_runs_cleanly():
    ltf = generate_demo_ohlcv("NIFTY", timeframe="5m", bars=180).df
    htf = generate_demo_ohlcv("NIFTY", timeframe="15m", bars=120).df
    daily = generate_demo_ohlcv("NIFTY", timeframe="1d", bars=60).df

    res = run_walk_forward_backtest(
        df=ltf,
        htf_df=htf,
        daily_df=daily,
        score_threshold=20,
        rr_ratio=2.0,
        step_eval=2,
    )
    assert res.total_trades >= 1
    assert 0.0 <= res.win_rate <= 100.0
    assert not res.trades.empty
    assert len(res.equity_curve) == res.total_trades
