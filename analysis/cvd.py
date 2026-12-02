"""Cumulative Volume Delta (CVD) engine with session reset, EMA trend, and divergence detection."""

from dataclasses import dataclass
from typing import Optional

import numpy as np
import pandas as pd


@dataclass
class CVDAnalysis:
    """CVD series and momentum/divergence diagnostics."""

    series: pd.DataFrame  # Columns: delta, cvd, cvd_ema
    latest_delta: float
    latest_cvd: float
    cvd_trend: str  # "BULLISH" | "BEARISH" | "FLAT"
    divergence: str  # "BULLISH_DIV" | "BEARISH_DIV" | "NONE"
    divergence_note: str = ""
    volume_available: bool = True


def compute_cvd(
    df: pd.DataFrame,
    reset_daily: bool = True,
    ema_period: int = 20,
    lookback_bars: int = 24,
) -> CVDAnalysis:
    """Estimate intra-bar buy/sell delta and compute Cumulative Volume Delta (CVD).

    Uses candle close-location pressure:
      buy_ratio = (close - low) / (high - low)
      sell_ratio = (high - close) / (high - low)
      delta = volume * (buy_ratio - sell_ratio)
    """
    if df.empty:
        return CVDAnalysis(
            series=pd.DataFrame(columns=["delta", "cvd", "cvd_ema"]),
            latest_delta=0.0,
            latest_cvd=0.0,
            cvd_trend="FLAT",
            divergence="NONE",
            volume_available=False,
        )

    vol = df["volume"].astype(float).fillna(0.0)
    if (vol <= 0).all():
        empty_series = pd.DataFrame(
            {"delta": 0.0, "cvd": 0.0, "cvd_ema": 0.0},
            index=df.index,
        )
        return CVDAnalysis(
            series=empty_series,
            latest_delta=0.0,
            latest_cvd=0.0,
            cvd_trend="FLAT",
            divergence="NONE",
            divergence_note="No volume data available for CVD calculation.",
            volume_available=False,
        )

    high = df["high"].astype(float)
    low = df["low"].astype(float)
    close = df["close"].astype(float)
    prev_close = close.shift(1).fillna(df["open"].astype(float))

    rng = high - low
    # When high == low (doji / single-tick bar), use close vs prev_close sign
    pressure = np.where(
        rng > 0,
        (2.0 * close - low - high) / rng,
        np.sign(close - prev_close),
    )
    delta = pd.Series(vol.to_numpy() * pressure, index=df.index, name="delta")

    if reset_daily:
        cvd = delta.groupby(df.index.date).cumsum()
    else:
        cvd = delta.cumsum()
    cvd.name = "cvd"

    cvd_ema = cvd.ewm(span=ema_period, adjust=False).mean()
    cvd_ema.name = "cvd_ema"

    series = pd.DataFrame({"delta": delta, "cvd": cvd, "cvd_ema": cvd_ema}, index=df.index)

    latest_delta = float(delta.iloc[-1])
    latest_cvd = float(cvd.iloc[-1])
    latest_ema = float(cvd_ema.iloc[-1])

    slope = float(cvd.iloc[-1] - cvd.iloc[max(0, len(cvd) - 6)])
    if latest_cvd > latest_ema and slope > 0:
        cvd_trend = "BULLISH"
    elif latest_cvd < latest_ema and slope < 0:
        cvd_trend = "BEARISH"
    else:
        cvd_trend = "FLAT"

    divergence, div_note = _detect_cvd_divergence(df, cvd, lookback_bars=lookback_bars)

    return CVDAnalysis(
        series=series,
        latest_delta=round(latest_delta, 2),
        latest_cvd=round(latest_cvd, 2),
        cvd_trend=cvd_trend,
        divergence=divergence,
        divergence_note=div_note,
        volume_available=True,
    )


def _detect_cvd_divergence(
    df: pd.DataFrame,
    cvd: pd.Series,
    lookback_bars: int = 24,
) -> tuple[str, str]:
    """Compare earlier half vs recent half of lookback window for Price vs CVD divergence."""
    if len(df) < max(12, lookback_bars):
        return "NONE", ""

    window_df = df.iloc[-lookback_bars:]
    window_cvd = cvd.iloc[-lookback_bars:]
    mid = len(window_df) // 2

    p1_low = float(window_df["low"].iloc[:mid].min())
    p2_low = float(window_df["low"].iloc[mid:].min())
    c1_low = float(window_cvd.iloc[:mid].min())
    c2_low = float(window_cvd.iloc[mid:].min())

    p1_high = float(window_df["high"].iloc[:mid].max())
    p2_high = float(window_df["high"].iloc[mid:].max())
    c1_high = float(window_cvd.iloc[:mid].max())
    c2_high = float(window_cvd.iloc[mid:].max())

    # Bullish divergence: Price lower low, CVD higher low (absorption)
    if p2_low < p1_low and c2_low > c1_low:
        return (
            "BULLISH_DIV",
            f"Bullish CVD Divergence: Price made lower low ({p2_low:.1f} < {p1_low:.1f}) while CVD held higher low.",
        )

    # Bearish divergence: Price higher high, CVD lower high (exhaustion / passive selling)
    if p2_high > p1_high and c2_high < c1_high:
        return (
            "BEARISH_DIV",
            f"Bearish CVD Divergence: Price made higher high ({p2_high:.1f} > {p1_high:.1f}) while CVD made lower high.",
        )

    return "NONE", ""
