"""
Workstream B3 & B4: Fast-Trigger Variants (T0, T1, T2, T3) & Log-Only Feature Capture.

Variants (first fire per symbol per breakout, strictly deduped):
  - T0: 1H closed bar Close > pivot
  - T1: 15m closed bar Close > pivot
  - T2: 5m closed bar Close > pivot
  - T3: Closed 5m bar intrabar cross High >= pivot + 0.1 * ATR (entry = max(Open, pivot + 0.1 * ATR))

All B4 filter features are strictly LOG-ONLY (zero gating, zero alerts).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, time as dt_time, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo
import json

import numpy as np
import pandas as pd

from .armed import ArmedCandidate
from .poller import drop_forming_candle

NY_TZ = ZoneInfo("America/New_York")


@dataclass
class TriggerEvent:
    trigger_id: str
    breakout_key: str               # (session_date:symbol:pivot) for exact paired T0/T1/T2/T3 matching
    session_date: str
    symbol: str
    variant: str                    # T0 | T1 | T2 | T3
    trigger_bar_ts_utc: str
    trigger_close_ts_utc: str       # Exact bar close time when trigger became observable (zero lookahead)
    pivot: float
    structural_stop: float
    atr: float
    score: float
    entry_price: float
    extension_pct: float
    extension_atr: float
    stop_distance_r: float          # 1.0 + extension/initial_risk relative to pivot risk, plus raw stop_pct
    risk_per_share: float
    stop_distance_pct: float
    tod_rvol: Optional[float]       # Same bar clock-time vs last 20 sessions
    cum_day_rvol: Optional[float]   # Cumulative-day volume vs 20-session same-time baseline
    close_location: Optional[float] # (C - L) / (H - L)
    session_vwap: Optional[float]
    vwap_distance_pct: Optional[float]
    daily_trend_ok: Optional[bool]  # Daily Close > SMA50 > SMA200
    gap_pct: Optional[float]
    minutes_since_open: Optional[int]


def _to_ny_index(df: pd.DataFrame) -> pd.DatetimeIndex:
    idx = df.index
    if idx.tz is None:
        return idx.tz_localize("UTC").tz_convert(NY_TZ)
    return idx.tz_convert(NY_TZ)


def compute_tod_rvol(
    bars_df: pd.DataFrame,
    bar_ts_utc: pd.Timestamp,
    lookback_sessions: int = 20,
) -> Tuple[Optional[float], Optional[float]]:
    """
    Computes:
      1) Time-of-day-adjusted RVOL: current bar volume / mean volume of same HH:MM bar
         over the prior `lookback_sessions` regular sessions (strictly < current session date).
      2) Cumulative-day RVOL: cumulative session volume up through `bar_ts_utc` / mean
         cumulative session volume up through the same HH:MM across prior sessions.
    Zero lookahead: strictly uses prior dates only.
    """
    if bars_df is None or bars_df.empty or "Volume" not in bars_df.columns:
        return None, None
    ny_idx = _to_ny_index(bars_df)
    target_ny = bar_ts_utc.tz_convert(NY_TZ) if bar_ts_utc.tzinfo else bar_ts_utc.tz_localize("UTC").tz_convert(NY_TZ)
    target_date = target_ny.date()
    target_hm = (target_ny.hour, target_ny.minute)

    vol = pd.to_numeric(bars_df["Volume"], errors="coerce").fillna(0.0)
    work = pd.DataFrame({"vol": vol.to_numpy(), "ny": ny_idx})
    work["d"] = [t.date() for t in work["ny"]]
    work["hm"] = [(t.hour, t.minute) for t in work["ny"]]

    # Current bar & current cumulative volume up through target_ny (no future bars!)
    cur_day = work[(work["d"] == target_date) & (work["ny"] <= target_ny)]
    cur_bar = cur_day[cur_day["hm"] == target_hm]
    if cur_bar.empty:
        return None, None
    cur_vol = float(cur_bar["vol"].iloc[-1])
    cur_cum = float(cur_day["vol"].sum())

    # Prior sessions strictly < target_date
    prior = work[work["d"] < target_date]
    if prior.empty:
        return None, None
    prior_dates = sorted(prior["d"].unique())[-lookback_sessions:]
    prior = prior[prior["d"].isin(prior_dates)]

    same_slot = prior[prior["hm"] == target_hm]["vol"]
    tod_rvol = None
    if len(same_slot) >= 1 and float(same_slot.mean()) > 0:
        tod_rvol = round(cur_vol / float(same_slot.mean()), 3)

    # Cumulative-day baseline up through same HH:MM on each prior session
    cum_samples = []
    for d_prev, grp in prior.groupby("d"):
        sub = grp[grp["hm"] <= target_hm]
        if not sub.empty:
            cum_samples.append(float(sub["vol"].sum()))
    cum_rvol = None
    if cum_samples and float(np.mean(cum_samples)) > 0:
        cum_rvol = round(cur_cum / float(np.mean(cum_samples)), 3)

    return tod_rvol, cum_rvol


def compute_session_vwap_at(bars_df: pd.DataFrame, bar_ts_utc: pd.Timestamp) -> Optional[float]:
    """Session VWAP from 09:30 ET open up through `bar_ts_utc` (strictly zero lookahead)."""
    if bars_df is None or bars_df.empty:
        return None
    ny_idx = _to_ny_index(bars_df)
    target_ny = bar_ts_utc.tz_convert(NY_TZ) if bar_ts_utc.tzinfo else bar_ts_utc.tz_localize("UTC").tz_convert(NY_TZ)
    target_date = target_ny.date()
    mask = [(t.date() == target_date and t.time() >= dt_time(9, 30) and t <= target_ny) for t in ny_idx]
    sub = bars_df.loc[mask]
    if sub.empty:
        return None
    vol = pd.to_numeric(sub["Volume"], errors="coerce").fillna(0.0)
    tot_v = float(vol.sum())
    if tot_v <= 0:
        return None
    tp = (
        pd.to_numeric(sub["High"], errors="coerce")
        + pd.to_numeric(sub["Low"], errors="coerce")
        + pd.to_numeric(sub["Close"], errors="coerce")
    ) / 3.0
    vwap = float((tp * vol).sum() / tot_v)
    return round(vwap, 4) if np.isfinite(vwap) and vwap > 0 else None


def compute_daily_trend_flag(daily_df: Optional[pd.DataFrame], session_date: str) -> Optional[bool]:
    """Strict point-in-time daily trend: prior Close > SMA50 > SMA200 (bars strictly < session_date)."""
    if daily_df is None or daily_df.empty:
        return None
    d_dates = [str(ts)[:10] for ts in daily_df.index]
    hist = daily_df.loc[[d < session_date for d in d_dates]]
    if len(hist) < 200:
        return None
    closes = pd.to_numeric(hist["Close"], errors="coerce").dropna()
    if len(closes) < 200:
        return None
    last_c = float(closes.iloc[-1])
    sma50 = float(closes.rolling(50).mean().iloc[-1])
    sma200 = float(closes.rolling(200).mean().iloc[-1])
    return bool(last_c > sma50 > sma200)


def evaluate_variants_for_candidate(
    candidate: ArmedCandidate,
    bars_5m: Optional[pd.DataFrame] = None,
    bars_15m: Optional[pd.DataFrame] = None,
    bars_1h: Optional[pd.DataFrame] = None,
    daily_df: Optional[pd.DataFrame] = None,
    now_utc: Optional[datetime] = None,
    t3_atr_buffer: float = 0.1,
    already_fired_keys: Optional[set] = None,
) -> List[TriggerEvent]:
    """
    Evaluates T0 (1H close), T1 (15m close), T2 (5m close), and T3 (5m closed bar
    High >= pivot + 0.1*ATR) for a single armed US candidate.
    First fire per (breakout_key, variant), strictly closed bars only, zero lookahead.
    """
    fired = set(already_fired_keys or set())
    now = now_utc or datetime.now(timezone.utc)
    pivot = float(candidate.pivot)
    stop = float(candidate.structural_stop)
    atr = float(candidate.atr)
    pivot_risk = max(1e-6, pivot - stop)
    b_key = f"{candidate.session_date}:{candidate.symbol}:{pivot:.4f}"

    # Prior close for gap_pct (strictly < session_date)
    prev_close = None
    if daily_df is not None and not daily_df.empty:
        d_dates = [str(ts)[:10] for ts in daily_df.index]
        hist = daily_df.loc[[d < candidate.session_date for d in d_dates]]
        if not hist.empty:
            prev_close = float(pd.to_numeric(hist["Close"], errors="coerce").dropna().iloc[-1])

    daily_trend_ok = compute_daily_trend_flag(daily_df, candidate.session_date)

    # Compute session open price from 5m/15m/1h bars for gap_pct
    session_open_px = None
    for ref_df in (bars_5m, bars_15m, bars_1h):
        if ref_df is not None and not ref_df.empty:
            ny_idx = _to_ny_index(ref_df)
            today_rows = ref_df.loc[[str(t.date()) == candidate.session_date and t.time() >= dt_time(9, 30) for t in ny_idx]]
            if not today_rows.empty:
                session_open_px = float(today_rows["Open"].iloc[0])
                break
    gap_pct = round(((session_open_px - prev_close) / prev_close) * 100.0, 3) if (session_open_px and prev_close and prev_close > 0) else None

    events: List[TriggerEvent] = []

    def _scan_variant(variant: str, df_raw: Optional[pd.DataFrame], tf_min: int, mode: str) -> None:
        dedup_key = f"{b_key}:{variant}"
        if dedup_key in fired or df_raw is None or df_raw.empty:
            return
        df_closed = drop_forming_candle(df_raw, tf_min, now_utc=now)
        if df_closed.empty:
            return

        ny_idx = _to_ny_index(df_closed)
        today_mask = [str(t.date()) == candidate.session_date and dt_time(9, 30) <= t.time() < dt_time(16, 0) for t in ny_idx]
        today_df = df_closed.loc[today_mask]
        if today_df.empty:
            return

        t3_level = pivot + t3_atr_buffer * atr
        for idx_pos in range(len(today_df)):
            row = today_df.iloc[idx_pos]
            bar_ts = today_df.index[idx_pos]
            bar_ts_utc = bar_ts.tz_convert("UTC") if bar_ts.tzinfo else bar_ts.tz_localize("UTC")
            o_px, h_px, l_px, c_px = float(row["Open"]), float(row["High"]), float(row["Low"]), float(row["Close"])

            triggered = False
            entry_px = c_px
            if mode == "close" and c_px > pivot:
                triggered = True
                entry_px = c_px
            elif mode == "intrabar_t3" and h_px >= t3_level:
                triggered = True
                entry_px = max(o_px, t3_level)

            if not triggered:
                continue

            close_ts_utc = bar_ts_utc + pd.Timedelta(minutes=tf_min)
            ext_pct = round(((entry_px - pivot) / pivot) * 100.0, 4)
            ext_atr = round((entry_px - pivot) / atr, 4)
            risk_ps = max(1e-6, entry_px - stop)
            stop_dist_r = round(risk_ps / pivot_risk, 4)
            stop_dist_pct = round((risk_ps / entry_px) * 100.0, 4)
            close_loc = round((c_px - l_px) / (h_px - l_px), 4) if (h_px > l_px) else 0.5

            tod_rvol, cum_rvol = compute_tod_rvol(df_closed, bar_ts_utc)
            vwap_src = bars_5m if (bars_5m is not None and not bars_5m.empty) else df_closed
            vwap = compute_session_vwap_at(drop_forming_candle(vwap_src, 5 if vwap_src is bars_5m else tf_min, now_utc=now), close_ts_utc)
            vwap_dist = round(((entry_px - vwap) / vwap) * 100.0, 4) if (vwap and vwap > 0) else None

            bar_ny = bar_ts_utc.tz_convert(NY_TZ)
            open_ny = bar_ny.replace(hour=9, minute=30, second=0, microsecond=0)
            mins_open = max(0, int((bar_ny - open_ny).total_seconds() // 60))

            events.append(
                TriggerEvent(
                    trigger_id=dedup_key,
                    breakout_key=b_key,
                    session_date=candidate.session_date,
                    symbol=candidate.symbol,
                    variant=variant,
                    trigger_bar_ts_utc=bar_ts_utc.isoformat(),
                    trigger_close_ts_utc=close_ts_utc.isoformat(),
                    pivot=round(pivot, 4),
                    structural_stop=round(stop, 4),
                    atr=round(atr, 4),
                    score=candidate.score,
                    entry_price=round(entry_px, 4),
                    extension_pct=ext_pct,
                    extension_atr=ext_atr,
                    stop_distance_r=stop_dist_r,
                    risk_per_share=round(risk_ps, 4),
                    stop_distance_pct=stop_dist_pct,
                    tod_rvol=tod_rvol,
                    cum_day_rvol=cum_rvol,
                    close_location=close_loc,
                    session_vwap=vwap,
                    vwap_distance_pct=vwap_dist,
                    daily_trend_ok=daily_trend_ok,
                    gap_pct=gap_pct,
                    minutes_since_open=mins_open,
                )
            )
            fired.add(dedup_key)
            break  # Strictly FIRST fire per symbol per breakout per variant

    _scan_variant("T3", bars_5m, 5, "intrabar_t3")
    _scan_variant("T2", bars_5m, 5, "close")
    _scan_variant("T1", bars_15m, 15, "close")
    _scan_variant("T0", bars_1h, 60, "close")
    return events


class TriggerLogStore:
    """Append-only deduplicated JSONL log for fast-trigger shadow events."""

    def __init__(self, path: str = "data/fast_trigger/triggers.jsonl") -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def load_all(self) -> List[Dict[str, Any]]:
        if not self.path.is_file():
            return []
        rows = []
        for ln in self.path.read_text(encoding="utf-8").splitlines():
            ln = ln.strip()
            if ln:
                try:
                    rows.append(json.loads(ln))
                except Exception:
                    continue
        return rows

    def fired_keys(self) -> set:
        return {r["trigger_id"] for r in self.load_all() if r.get("trigger_id")}

    def append_new(self, events: Sequence[TriggerEvent]) -> int:
        existing = self.fired_keys()
        written = 0
        with open(self.path, "a", encoding="utf-8") as f:
            for ev in events:
                if ev.trigger_id in existing:
                    continue
                f.write(json.dumps(asdict(ev)) + "\n")
                existing.add(ev.trigger_id)
                written += 1
        return written
