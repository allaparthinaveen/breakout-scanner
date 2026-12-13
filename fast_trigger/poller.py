"""
Workstream B2: Rate-Limited Intraday Shadow Poller (5m & 15m Closed Bars Only).

Design & Safety Guarantees:
- Option 1 Primary Data Source: Alpaca `/v2/stocks/{sym}/bars` (`feed=iex`, `sort=desc`)
  so EC2 Yahoo Finance IP quota is NEVER threatened. Optional Yahoo fallback if Alpaca unset.
- Strict hourly scan-window blackout: refuses to poll from `scan_start` through `scan_end + 60s`.
- Auto kill-switch: disables poller immediately if hourly scan duration or 429 count rises.
- Strict closed-bar enforcement: `drop_forming_candle()` removes any bar whose end > `now_utc`.
- Dedicated rate limiter, in-memory TTL cache, and exponential backoff on HTTP 429.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
import logging
import os
import time

import pandas as pd
import requests

from .config import FastTriggerConfig

logger = logging.getLogger("fast_trigger.poller")


def drop_forming_candle(
    df: Optional[pd.DataFrame],
    timeframe_minutes: int,
    now_utc: Optional[datetime] = None,
) -> pd.DataFrame:
    """
    Strictly drops any bar whose close timestamp (bar_start + timeframe_minutes)
    is strictly greater than `now_utc`. Guarantees ZERO lookahead and NO forming-bar triggers.
    """
    if df is None or df.empty:
        return pd.DataFrame()
    now = pd.Timestamp(now_utc or datetime.now(timezone.utc))
    if now.tzinfo is None:
        now = now.tz_localize("UTC")
    else:
        now = now.tz_convert("UTC")

    idx = df.index
    if idx.tz is None:
        idx_utc = idx.tz_localize("UTC")
    else:
        idx_utc = idx.tz_convert("UTC")

    bar_end = idx_utc + pd.Timedelta(minutes=timeframe_minutes)
    closed_mask = bar_end <= now
    out = df.loc[closed_mask].copy()
    return out.sort_index()


def is_in_hourly_scan_blackout(
    now_utc: datetime,
    last_scan_start_utc: Optional[datetime],
    last_scan_end_utc: Optional[datetime],
    post_scan_buffer_sec: int = 60,
) -> bool:
    """
    Returns True if `now_utc` falls inside the production hourly scan window
    (`[scan_start, scan_end + post_scan_buffer_sec]`), or while a scan is active (`scan_end is None`).
    """
    if last_scan_start_utc is None:
        return False
    now = now_utc if now_utc.tzinfo else now_utc.replace(tzinfo=timezone.utc)
    start = last_scan_start_utc if last_scan_start_utc.tzinfo else last_scan_start_utc.replace(tzinfo=timezone.utc)
    if now < start:
        return False
    if last_scan_end_utc is None:
        return True  # Hourly scan currently running!
    end = last_scan_end_utc if last_scan_end_utc.tzinfo else last_scan_end_utc.replace(tzinfo=timezone.utc)
    return now <= (end + timedelta(seconds=post_scan_buffer_sec))


class FastTriggerPoller:
    """Isolated intraday poller for armed US symbols only."""

    ALPACA_DATA_URL = "https://data.alpaca.markets"

    def __init__(
        self,
        config: Optional[FastTriggerConfig] = None,
        http_get: Optional[Callable[..., Any]] = None,
    ) -> None:
        self.cfg = config or FastTriggerConfig.from_env()
        self._http_get = http_get or requests.get
        self.api_key = (
            os.getenv("ALPACA_API_KEY")
            or os.getenv("APCA_API_KEY_ID")
            or os.getenv("OPTIONS_ALPACA_KEY_ID")
        )
        self.api_secret = (
            os.getenv("ALPACA_SECRET_KEY")
            or os.getenv("APCA_API_SECRET_KEY")
            or os.getenv("OPTIONS_ALPACA_SECRET")
        )
        self.kill_switch_tripped = False
        self.kill_switch_reason: Optional[str] = None
        self.count_429 = 0
        self._cache: Dict[Tuple[str, str], Tuple[float, pd.DataFrame]] = {}
        self._min_interval_sec = 60.0 / max(1, self.cfg.rate_limit_calls_per_min)
        self._last_call_mono = 0.0

    def check_health_kill_switch(
        self,
        hourly_scan_duration_s: Optional[float] = None,
        hourly_scan_429_count: Optional[int] = None,
    ) -> bool:
        """
        Trips the poller kill switch if hourly scan duration or 429 count rises above thresholds.
        Returns True if kill switch is tripped (poller must stop).
        """
        if self.kill_switch_tripped:
            return True
        total_429 = self.count_429 + int(hourly_scan_429_count or 0)
        if total_429 > self.cfg.kill_switch_max_429_count:
            self.kill_switch_tripped = True
            self.kill_switch_reason = f"429 count {total_429} exceeded limit {self.cfg.kill_switch_max_429_count}"
            logger.warning(f"[fast_trigger] KILL SWITCH TRIPPED: {self.kill_switch_reason}")
            return True
        if hourly_scan_duration_s is not None and hourly_scan_duration_s > self.cfg.kill_switch_max_scan_duration_s:
            self.kill_switch_tripped = True
            self.kill_switch_reason = (
                f"Hourly scan duration {hourly_scan_duration_s:.1f}s exceeded limit "
                f"{self.cfg.kill_switch_max_scan_duration_s:.1f}s"
            )
            logger.warning(f"[fast_trigger] KILL SWITCH TRIPPED: {self.kill_switch_reason}")
            return True
        return False

    def _pace(self) -> None:
        now_m = time.monotonic()
        elapsed = now_m - self._last_call_mono
        if self._last_call_mono > 0 and elapsed < self._min_interval_sec:
            time.sleep(self._min_interval_sec - elapsed)
        self._last_call_mono = time.monotonic()

    def _fetch_alpaca_bars(
        self,
        symbol: str,
        timeframe_min: int,
        lookback_days: int = 30,
        now_utc: Optional[datetime] = None,
    ) -> pd.DataFrame:
        if not (self.api_key and self.api_secret):
            return pd.DataFrame()
        tf_map = {5: "5Min", 15: "15Min", 60: "1Hour"}
        tf = tf_map.get(timeframe_min, "5Min")
        now = now_utc or datetime.now(timezone.utc)
        start_utc = (now - timedelta(days=lookback_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        headers = {
            "APCA-API-KEY-ID": self.api_key,
            "APCA-API-SECRET-KEY": self.api_secret,
            "Accept": "application/json",
        }
        url = f"{self.ALPACA_DATA_URL}/v2/stocks/{symbol.upper()}/bars"
        params = {
            "timeframe": tf,
            "start": start_utc,
            "limit": 1000,
            "feed": self.cfg.alpaca_feed,
            "adjustment": "raw",
            "sort": "desc",
        }
        backoff = 1.0
        for attempt in range(3):
            self._pace()
            try:
                resp = self._http_get(url, headers=headers, params=params, timeout=10.0)
                status = getattr(resp, "status_code", 0)
                if status == 200:
                    bars = (resp.json() or {}).get("bars") or []
                    if not bars:
                        return pd.DataFrame()
                    rows = []
                    for b in bars:
                        ts = pd.to_datetime(b["t"], utc=True)
                        rows.append({
                            "Timestamp": ts,
                            "Open": float(b["o"]),
                            "High": float(b["h"]),
                            "Low": float(b["l"]),
                            "Close": float(b["c"]),
                            "Volume": float(b["v"]),
                        })
                    df = pd.DataFrame(rows).set_index("Timestamp").sort_index()
                    return drop_forming_candle(df, timeframe_min, now_utc=now)
                if status == 429:
                    self.count_429 += 1
                    if self.check_health_kill_switch():
                        return pd.DataFrame()
                    time.sleep(backoff)
                    backoff *= 2.0
                    continue
                return pd.DataFrame()
            except Exception:
                time.sleep(backoff)
                backoff *= 2.0
        return pd.DataFrame()

    def fetch_closed_bars(
        self,
        symbols: Sequence[str],
        timeframe_min: int,
        now_utc: Optional[datetime] = None,
        last_scan_start_utc: Optional[datetime] = None,
        last_scan_end_utc: Optional[datetime] = None,
    ) -> Dict[str, pd.DataFrame]:
        """
        Fetches closed bars (forming candle strictly dropped) for armed symbols only,
        respecting hourly scan blackout, kill-switch, TTL cache, and rate limits.
        """
        now = now_utc or datetime.now(timezone.utc)
        if not self.cfg.enabled:
            return {}
        if self.kill_switch_tripped:
            return {}
        if is_in_hourly_scan_blackout(
            now, last_scan_start_utc, last_scan_end_utc, self.cfg.hourly_blackout_post_scan_sec
        ):
            logger.info("[fast_trigger] Inside hourly scan blackout window; skipping poll.")
            return {}

        out: Dict[str, pd.DataFrame] = {}
        tf_key = f"{timeframe_min}m"
        now_m = time.monotonic()
        uncached: List[str] = []

        for raw in symbols:
            sym = str(raw).strip().upper()
            if not sym:
                continue
            cached = self._cache.get((sym, tf_key))
            if cached and (now_m - cached[0]) <= self.cfg.cache_ttl_sec:
                out[sym] = drop_forming_candle(cached[1], timeframe_min, now_utc=now)
            else:
                uncached.append(sym)

        if not uncached:
            return out

        if self.cfg.data_provider == "alpaca" and self.api_key and self.api_secret:
            for sym in uncached:
                if self.kill_switch_tripped:
                    break
                df = self._fetch_alpaca_bars(sym, timeframe_min, now_utc=now)
                if not df.empty:
                    self._cache[(sym, tf_key)] = (time.monotonic(), df)
                    out[sym] = df
            return out

        # Batched Yahoo fallback (only when Alpaca unconfigured or explicitly selected)
        try:
            import yfinance as yf
            interval = {5: "5m", 15: "15m", 60: "1h"}.get(timeframe_min, "5m")
            period = "30d" if timeframe_min in (5, 15) else "60d"
            raw_dl = yf.download(
                tickers=uncached,
                period=period,
                interval=interval,
                group_by="ticker",
                auto_adjust=False,
                progress=False,
                threads=False,
            )
            if raw_dl is not None and not raw_dl.empty:
                for sym in uncached:
                    try:
                        sub = raw_dl[sym] if isinstance(raw_dl.columns, pd.MultiIndex) else raw_dl
                        sub = sub[["Open", "High", "Low", "Close", "Volume"]].dropna()
                        closed = drop_forming_candle(sub, timeframe_min, now_utc=now)
                        if not closed.empty:
                            self._cache[(sym, tf_key)] = (time.monotonic(), closed)
                            out[sym] = closed
                    except Exception:
                        continue
        except Exception as exc:
            if "429" in str(exc):
                self.count_429 += 1
                self.check_health_kill_switch()
        return out
