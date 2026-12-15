"""Zero-lookahead vectorized daily technical indicators for Swing & Momentum sleeves."""
from __future__ import annotations

import numpy as np
import pandas as pd


def compute_daily_indicators(raw: pd.DataFrame) -> pd.DataFrame:
    """
    Computes strictly causal daily indicators on OHLCV DataFrame.
    All breakout channels (`High20_Prev`, `High55_Prev`) and volume benchmarks
    (`AvgVol20_Prev`) are shifted by 1 bar so bar `t` never contaminates its own threshold.
    """
    if raw is None or raw.empty:
        return pd.DataFrame()

    cols = [c for c in ("Open", "High", "Low", "Close", "Volume") if c in raw.columns]
    if len(cols) < 5:
        return pd.DataFrame()

    df = raw[cols].dropna(subset=["Open", "High", "Low", "Close"]).copy()
    df = df[~df.index.duplicated(keep="last")].sort_index()
    if isinstance(df.index, pd.DatetimeIndex):
        if df.index.tz is not None:
            df.index = df.index.tz_localize(None)
        df.index = df.index.normalize()

    c = df["Close"].astype(float)
    h = df["High"].astype(float)
    l = df["Low"].astype(float)
    v = df["Volume"].fillna(0.0).astype(float)

    prev_c = c.shift(1)
    tr = np.maximum(h - l, np.maximum((h - prev_c).abs(), (l - prev_c).abs()))
    df["ATR14"] = tr.ewm(alpha=1.0 / 14.0, adjust=False).mean()

    df["SMA50"] = c.rolling(50).mean()
    df["SMA200"] = c.rolling(200).mean()
    df["SMA200_Prev20"] = df["SMA200"].shift(20)

    # Shifted channels so Close[t] > HighN_Prev[t] tests strictly prior N completed bars
    df["High20_Prev"] = h.shift(1).rolling(20).max()
    df["High55_Prev"] = h.shift(1).rolling(55).max()

    # Current 20-day low (known at close of bar t -> becomes tomorrow's trailing stop!)
    df["Low20_Curr"] = l.rolling(20).min()

    # Liquidity & volume expansion
    df["AvgVol20_Prev"] = v.shift(1).rolling(20).mean()
    df["VolRatio20"] = np.where(df["AvgVol20_Prev"] > 0, v / df["AvgVol20_Prev"], np.nan)
    df["DollarVol20"] = c * df["AvgVol20_Prev"]

    # Relative strength & 6M momentum (skipping last 5 trading days short-term reversal)
    df["Ret60"] = c.pct_change(60)
    df["Ret126_Skip5"] = c.shift(5) / c.shift(131) - 1.0
    df["Vol63"] = c.pct_change().rolling(63).std() * np.sqrt(252.0)

    return df
