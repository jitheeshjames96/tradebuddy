"""Zero-lookahead walk-forward backtester for Market Structure + SMC + S/R + CVD."""

from dataclasses import dataclass, field
from typing import List, Optional

import numpy as np
import pandas as pd

from analysis.confluence import evaluate_confluence
from analysis.cvd import compute_cvd
from analysis.market_structure import analyze_market_structure
from analysis.smc_blocks import _compute_atr, analyze_smc_blocks
from analysis.support_resistance import analyze_support_resistance


@dataclass
class BacktestTrade:
    """Single simulated trade in the walk-forward backtest."""

    entry_time: pd.Timestamp
    exit_time: pd.Timestamp
    direction: str  # "LONG" | "SHORT"
    score: int
    entry_price: float
    stop_loss: float
    take_profit: float
    exit_price: float
    gross_points: float
    net_points: float
    r_multiple: float
    outcome: str  # "TP" | "SL" | "EOD" | "END"


@dataclass
class BacktestResult:
    """Backtest performance metrics, trade log, and equity curve."""

    total_trades: int
    wins: int
    losses: int
    win_rate: float
    profit_factor: float
    expectancy_r: float
    net_points: float
    max_drawdown_points: float
    trades: pd.DataFrame = field(default_factory=pd.DataFrame)
    equity_curve: pd.DataFrame = field(default_factory=pd.DataFrame)


def run_walk_forward_backtest(
    df: pd.DataFrame,
    htf_df: Optional[pd.DataFrame] = None,
    daily_df: Optional[pd.DataFrame] = None,
    score_threshold: int = 35,
    rr_ratio: float = 2.0,
    swing_len: int = 3,
    fvg_atr_ratio: float = 0.15,
    zone_tol_pct: float = 0.25,
    slippage_and_cost_pts: float = 4.0,
    intraday_eod_exit: bool = True,
    lookback_bars: int = 120,
    step_eval: int = 1,
) -> BacktestResult:
    """Replay historical bars strictly without lookahead bias.

    Note: Historical NSE option chain OI is not available from free feeds, so the
    backtester validates the price-action + ICT/SMC + S/R + CVD core edge.
    """
    if df.empty or len(df) < 40:
        return BacktestResult(0, 0, 0, 0.0, 0.0, 0.0, 0.0, 0.0)

    atr_arr = _compute_atr(df, period=14)
    warmup = min(45, max(20, len(df) // 4))

    trades: List[BacktestTrade] = []
    open_pos: Optional[dict] = None

    opens = df["open"].to_numpy(dtype=float)
    highs = df["high"].to_numpy(dtype=float)
    lows = df["low"].to_numpy(dtype=float)
    closes = df["close"].to_numpy(dtype=float)
    timestamps = df.index

    for i in range(warmup, len(df) - 1):
        ts = timestamps[i]

        # 1. Manage open trade first
        if open_pos is not None:
            d = open_pos["direction"]
            sl = open_pos["sl"]
            tp = open_pos["tp"]
            entry_p = open_pos["entry_price"]
            risk_pts = abs(entry_p - sl)

            exit_price: Optional[float] = None
            outcome = ""

            if d == "LONG":
                # Conservative: check SL before TP on same candle
                if lows[i] <= sl:
                    exit_price = sl
                    outcome = "SL"
                elif highs[i] >= tp:
                    exit_price = tp
                    outcome = "TP"
            else:
                if highs[i] >= sl:
                    exit_price = sl
                    outcome = "SL"
                elif lows[i] <= tp:
                    exit_price = tp
                    outcome = "TP"

            # Intraday EOD square-off at >= 15:15 IST
            if exit_price is None and intraday_eod_exit and (ts.hour == 15 and ts.minute >= 15):
                exit_price = closes[i]
                outcome = "EOD"

            if exit_price is not None:
                gross = (exit_price - entry_p) if d == "LONG" else (entry_p - exit_price)
                net = gross - slippage_and_cost_pts
                r_mult = net / risk_pts if risk_pts > 0 else 0.0
                trades.append(
                    BacktestTrade(
                        entry_time=open_pos["entry_time"],
                        exit_time=ts,
                        direction=d,
                        score=open_pos["score"],
                        entry_price=round(entry_p, 2),
                        stop_loss=round(sl, 2),
                        take_profit=round(tp, 2),
                        exit_price=round(exit_price, 2),
                        gross_points=round(gross, 2),
                        net_points=round(net, 2),
                        r_multiple=round(r_mult, 2),
                        outcome=outcome,
                    )
                )
                open_pos = None
                continue

        # 2. Evaluate new entry only if flat and outside late-session cutoff
        if open_pos is not None:
            continue
        if intraday_eod_exit and (ts.hour == 15 and ts.minute >= 5):
            continue
        if (i - warmup) % max(1, step_eval) != 0:
            continue

        win_start = max(0, i + 1 - lookback_bars)
        win_df = df.iloc[win_start : i + 1]
        htf_slice = None
        if htf_df is not None and not htf_df.empty:
            htf_slice = htf_df[htf_df.index <= ts].tail(120)
        daily_slice = None
        if daily_df is not None and not daily_df.empty:
            daily_slice = daily_df[daily_df.index.date <= ts.date()].tail(60)

        ltf_struct = analyze_market_structure(win_df, left=swing_len, right=swing_len)
        htf_struct = (
            analyze_market_structure(htf_slice, left=swing_len, right=swing_len)
            if htf_slice is not None and len(htf_slice) >= 15
            else None
        )
        sr = analyze_support_resistance(win_df, swings=ltf_struct.swings, daily_df=daily_slice)
        smc = analyze_smc_blocks(win_df, structure_events=ltf_struct.events, min_fvg_atr_ratio=fvg_atr_ratio)
        cvd = compute_cvd(win_df, reset_daily=True)

        conf = evaluate_confluence(
            spot=closes[i],
            ltf_structure=ltf_struct,
            htf_structure=htf_struct,
            sr=sr,
            smc=smc,
            cvd=cvd,
            oc_metrics=None,
            zone_tolerance_pct=zone_tol_pct,
        )

        if abs(conf.score) < score_threshold:
            continue

        next_open = opens[i + 1]
        cur_atr = max(float(atr_arr[i]), next_open * 0.0005)
        min_risk = cur_atr * 1.0
        max_risk = cur_atr * 3.5

        if conf.score > 0:
            raw_sl = conf.invalidation_level if (conf.invalidation_level and conf.invalidation_level < next_open) else (next_open - cur_atr * 1.6)
            risk = float(np.clip(next_open - raw_sl, min_risk, max_risk))
            open_pos = {
                "direction": "LONG",
                "entry_time": timestamps[i + 1],
                "entry_price": next_open,
                "sl": next_open - risk,
                "tp": next_open + risk * rr_ratio,
                "score": conf.score,
            }
        else:
            raw_sl = conf.invalidation_level if (conf.invalidation_level and conf.invalidation_level > next_open) else (next_open + cur_atr * 1.6)
            risk = float(np.clip(raw_sl - next_open, min_risk, max_risk))
            open_pos = {
                "direction": "SHORT",
                "entry_time": timestamps[i + 1],
                "entry_price": next_open,
                "sl": next_open + risk,
                "tp": next_open - risk * rr_ratio,
                "score": conf.score,
            }

    # Close any residual open trade on the last bar
    if open_pos is not None:
        d = open_pos["direction"]
        entry_p = open_pos["entry_price"]
        exit_p = closes[-1]
        risk_pts = abs(entry_p - open_pos["sl"])
        gross = (exit_p - entry_p) if d == "LONG" else (entry_p - exit_p)
        net = gross - slippage_and_cost_pts
        trades.append(
            BacktestTrade(
                entry_time=open_pos["entry_time"],
                exit_time=timestamps[-1],
                direction=d,
                score=open_pos["score"],
                entry_price=round(entry_p, 2),
                stop_loss=round(open_pos["sl"], 2),
                take_profit=round(open_pos["tp"], 2),
                exit_price=round(exit_p, 2),
                gross_points=round(gross, 2),
                net_points=round(net, 2),
                r_multiple=round(net / risk_pts if risk_pts > 0 else 0.0, 2),
                outcome="END",
            )
        )

    if not trades:
        return BacktestResult(0, 0, 0, 0.0, 0.0, 0.0, 0.0, 0.0)

    trades_df = pd.DataFrame([t.__dict__ for t in trades])
    wins = int((trades_df["net_points"] > 0).sum())
    losses = int((trades_df["net_points"] <= 0).sum())
    win_rate = round(wins / len(trades_df) * 100.0, 1)

    gross_win = float(trades_df[trades_df["net_points"] > 0]["net_points"].sum())
    gross_loss = float(abs(trades_df[trades_df["net_points"] <= 0]["net_points"].sum()))
    pf = round(gross_win / gross_loss, 2) if gross_loss > 0 else (99.0 if gross_win > 0 else 0.0)
    expectancy_r = round(float(trades_df["r_multiple"].mean()), 2)
    net_pts = round(float(trades_df["net_points"].sum()), 2)

    cum_pts = trades_df["net_points"].cumsum()
    cum_r = trades_df["r_multiple"].cumsum()
    running_peak = cum_pts.cummax()
    dd = cum_pts - running_peak
    max_dd = round(float(abs(dd.min())), 2)

    eq_df = pd.DataFrame(
        {
            "timestamp": trades_df["exit_time"],
            "cum_points": cum_pts.round(2),
            "cum_r": cum_r.round(2),
            "drawdown_points": dd.round(2),
        }
    )

    return BacktestResult(
        total_trades=len(trades_df),
        wins=wins,
        losses=losses,
        win_rate=win_rate,
        profit_factor=pf,
        expectancy_r=expectancy_r,
        net_points=net_pts,
        max_drawdown_points=max_dd,
        trades=trades_df,
        equity_curve=eq_df,
    )
