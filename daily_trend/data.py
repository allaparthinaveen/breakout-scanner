"""Daily OHLCV loader with completed-bar guard, batch Yahoo fetching & local cache."""
from __future__ import annotations

from datetime import datetime, time as dtime, timezone
from pathlib import Path
from typing import Dict, List, Optional
from zoneinfo import ZoneInfo
import logging
import time

import pandas as pd
import yfinance as yf

from .config import MarketDailyConfig

logger = logging.getLogger("daily_trend.data")


def load_watchlist(path: str) -> List[str]:
    p = Path(path)
    if not p.is_file():
        return []
    syms: List[str] = []
    seen = set()
    for line in p.read_text(encoding="utf-8").splitlines():
        clean = line.split(",")[0].split("#")[0].strip()
        if clean and not clean.startswith("#") and clean not in seen:
            syms.append(clean)
            seen.add(clean)
    return syms


def drop_forming_daily_bar(
    df: pd.DataFrame,
    market: str,
    now_utc: Optional[datetime] = None,
) -> pd.DataFrame:
    """
    Drops today's incomplete daily candle if the exchange regular session has not
    yet closed (with a 5-minute settlement buffer). Ensures strictly closed-bar EOD signals.
    """
    if df is None or df.empty or not isinstance(df.index, pd.DatetimeIndex):
        return df

    now = now_utc or datetime.now(timezone.utc)
    if market.upper() == "US":
        tz = ZoneInfo("America/New_York")
        close_cutoff = dtime(16, 5)
    elif market.upper() == "NSE":
        tz = ZoneInfo("Asia/Kolkata")
        close_cutoff = dtime(15, 35)
    else:
        return df

    local_now = now.astimezone(tz)
    today_local = pd.Timestamp(local_now.date())
    last_bar_date = pd.Timestamp(df.index[-1]).tz_localize(None).normalize()

    if last_bar_date > today_local:
        # Defensive guard against any timezone/future-dated vendor glitch
        return df[df.index.tz_localize(None).normalize() < today_local].copy()

    if last_bar_date == today_local and local_now.time() < close_cutoff:
        return df.iloc[:-1].copy()

    return df


def _clean_frame(df: pd.DataFrame) -> pd.DataFrame:
    if df is None or df.empty:
        return pd.DataFrame()
    if isinstance(df.columns, pd.MultiIndex):
        df = df.copy()
        df.columns = df.columns.get_level_values(0)
    cols = [c for c in ("Open", "High", "Low", "Close", "Volume") if c in df.columns]
    if len(cols) < 5:
        return pd.DataFrame()
    out = df[cols].dropna(subset=["Open", "High", "Low", "Close"]).copy()
    out = out[~out.index.duplicated(keep="last")].sort_index()
    if isinstance(out.index, pd.DatetimeIndex):
        if out.index.tz is not None:
            out.index = out.index.tz_localize(None)
        out.index = out.index.normalize()
    return out


def fetch_daily_universe(
    cfg: MarketDailyConfig,
    symbols: Optional[List[str]] = None,
    period: str = "400d",
    batch_size: int = 50,
    now_utc: Optional[datetime] = None,
) -> Dict[str, pd.DataFrame]:
    """
    Batch-downloads daily OHLCV bars from Yahoo Finance for all watchlist symbols
    plus the market benchmark (`SPY` or `^NSEI`), dropping any still-forming today bar.
    """
    syms = list(symbols) if symbols is not None else load_watchlist(cfg.watchlist_path)
    if cfg.benchmark_symbol not in syms:
        syms.append(cfg.benchmark_symbol)

    frames: Dict[str, pd.DataFrame] = {}
    for i in range(0, len(syms), batch_size):
        batch = syms[i : i + batch_size]
        try:
            raw = yf.download(
                tickers=batch,
                period=period,
                interval="1d",
                group_by="ticker",
                auto_adjust=True,
                threads=True,
                progress=False,
            )
        except Exception as exc:
            logger.warning(f"[{cfg.market}] Batch {i // batch_size + 1} fetch error: {exc}")
            time.sleep(1.0)
            continue

        for sym in batch:
            try:
                if len(batch) == 1:
                    sub = raw
                elif isinstance(raw.columns, pd.MultiIndex) and sym in raw.columns.get_level_values(0):
                    sub = raw[sym]
                else:
                    continue
                cleaned = _clean_frame(sub)
                cleaned = drop_forming_daily_bar(cleaned, cfg.market, now_utc=now_utc)
                if len(cleaned) >= 210:
                    frames[sym] = cleaned
            except Exception:
                continue

        if i + batch_size < len(syms):
            time.sleep(0.4)

    return frames
