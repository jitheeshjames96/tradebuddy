"""Yahoo Finance OHLCV fetcher with Indian index ETF volume proxy support."""

from typing import Optional

import pandas as pd
import yfinance as yf

from config import INDICES, IST_TIMEZONE, TIMEFRAMES
from data.base import MarketDataProvider, OHLCVResult
from data.demo_data import generate_demo_ohlcv


def _normalize_yf_df(raw: pd.DataFrame) -> pd.DataFrame:
    """Flatten MultiIndex columns if present and localize/convert to IST."""
    if raw is None or raw.empty:
        return pd.DataFrame()

    df = raw.copy()
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = [str(col[0]).lower() for col in df.columns]
    else:
        df.columns = [str(c).lower() for c in df.columns]

    required = ["open", "high", "low", "close", "volume"]
    for col in required:
        if col not in df.columns:
            df[col] = 0.0

    df = df[required].dropna(subset=["open", "high", "low", "close"])
    if df.empty:
        return df

    idx = pd.DatetimeIndex(df.index)
    if idx.tz is None:
        idx = idx.tz_localize("UTC").tz_convert(IST_TIMEZONE)
    else:
        idx = idx.tz_convert(IST_TIMEZONE)
    df.index = idx
    df.index.name = "timestamp"
    return df


class YahooMarketDataProvider(MarketDataProvider):
    """Fetches OHLCV via yfinance, supplementing 0-volume spot indices with ETF proxy volume."""

    def __init__(self, allow_demo_fallback: bool = True) -> None:
        self.allow_demo_fallback = allow_demo_fallback

    def fetch_ohlcv(
        self,
        index_key: str,
        timeframe: str = "5m",
        period: Optional[str] = None,
    ) -> OHLCVResult:
        cfg = INDICES[index_key]
        tf_cfg = TIMEFRAMES.get(timeframe, TIMEFRAMES["5m"])
        interval = tf_cfg["interval"]
        fetch_period = period or tf_cfg["period"]

        try:
            raw = yf.download(
                cfg.yahoo_symbol,
                period=fetch_period,
                interval=interval,
                progress=False,
                auto_adjust=False,
                threads=False,
            )
            df = _normalize_yf_df(raw)
        except Exception as exc:
            if self.allow_demo_fallback:
                demo = generate_demo_ohlcv(index_key, timeframe)
                demo.note = f"Yahoo Finance error ({exc}); showing demo data."
                return demo
            raise

        if df.empty:
            if self.allow_demo_fallback:
                demo = generate_demo_ohlcv(index_key, timeframe)
                demo.note = f"No live bars returned for {cfg.yahoo_symbol}; showing demo data."
                return demo
            raise RuntimeError(f"Empty OHLCV returned for {cfg.yahoo_symbol}")

        volume_source = "direct"
        note = ""
        # Indian spot indices (^NSEI, ^NSEBANK, ^BSESN) frequently report 0 volume on Yahoo Finance.
        if (df["volume"] <= 0).all() and cfg.volume_proxy_symbol:
            try:
                proxy_raw = yf.download(
                    cfg.volume_proxy_symbol,
                    period=fetch_period,
                    interval=interval,
                    progress=False,
                    auto_adjust=False,
                    threads=False,
                )
                proxy_df = _normalize_yf_df(proxy_raw)
                if not proxy_df.empty and (proxy_df["volume"] > 0).any():
                    aligned_vol = proxy_df["volume"].reindex(df.index, method="nearest", tolerance=pd.Timedelta("15min"))
                    df["volume"] = aligned_vol.fillna(0).astype(float)
                    volume_source = "etf_proxy"
                    note = f"Spot volume unavailable; CVD uses {cfg.volume_proxy_symbol} volume proxy."
                else:
                    volume_source = "unavailable"
                    note = "Spot volume is 0 and ETF proxy had no volume."
            except Exception:
                volume_source = "unavailable"
                note = "Spot volume unavailable; CVD proxy fetch failed."

        return OHLCVResult(
            df=df,
            symbol=cfg.yahoo_symbol,
            timeframe=timeframe,
            source="yfinance",
            volume_source=volume_source,
            note=note,
        )
