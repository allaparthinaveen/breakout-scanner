"""
Technical Context Analyzer: reuses existing BreakoutEngine outputs (VCP, box,
breakout trigger, ATR, relative strength, composite score) without duplicating
strategy rules, and adds incremental RSI(14), intraday VWAP, overhead resistance,
and distance-to-trigger calculations.
"""

from __future__ import annotations

from typing import Optional
import numpy as np
import pandas as pd

from breakout_scanner.models import Setup, State
from .models import DataStatus, ExtendedHoursQuote, TechnicalContext


def compute_rsi(closes: pd.Series, period: int = 14) -> Optional[float]:
    if closes is None or len(closes) < period + 2:
        return None
    s = pd.to_numeric(closes, errors="coerce").dropna()
    if len(s) < period + 2:
        return None
    delta = s.diff()
    gain = delta.clip(lower=0.0)
    loss = (-delta).clip(lower=0.0)
    avg_gain = gain.ewm(alpha=1.0 / period, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1.0 / period, adjust=False).mean()
    last_loss = float(avg_loss.iloc[-1])
    last_gain = float(avg_gain.iloc[-1])
    if last_loss <= 1e-12:
        return 100.0 if last_gain > 0 else 50.0
    rs = last_gain / last_loss
    return round(float(100.0 - (100.0 / (1.0 + rs))), 2)


def compute_daily_atr(daily_df: Optional[pd.DataFrame], period: int = 14) -> Optional[float]:
    if daily_df is None or daily_df.empty or len(daily_df) < period + 1:
        return None
    high = pd.to_numeric(daily_df["High"], errors="coerce")
    low = pd.to_numeric(daily_df["Low"], errors="coerce")
    close = pd.to_numeric(daily_df["Close"], errors="coerce")
    prev_c = close.shift(1)
    tr = pd.concat([(high - low), (high - prev_c).abs(), (low - prev_c).abs()], axis=1).max(axis=1)
    atr = tr.ewm(alpha=1.0 / period, adjust=False).mean().iloc[-1]
    if not np.isfinite(atr) or atr <= 0:
        return None
    return round(float(atr), 4)


def compute_intraday_vwap(intraday_df: Optional[pd.DataFrame]) -> tuple[Optional[float], DataStatus]:
    """Computes session VWAP strictly from valid intraday OHLCV with positive volume."""
    if intraday_df is None or intraday_df.empty:
        return None, DataStatus.UNAVAILABLE
    required = {"High", "Low", "Close", "Volume"}
    if not required.issubset(set(intraday_df.columns)):
        return None, DataStatus.UNAVAILABLE
    vol = pd.to_numeric(intraday_df["Volume"], errors="coerce").fillna(0.0)
    total_vol = float(vol.sum())
    if total_vol <= 0:
        return None, DataStatus.UNAVAILABLE
    typical = (
        pd.to_numeric(intraday_df["High"], errors="coerce")
        + pd.to_numeric(intraday_df["Low"], errors="coerce")
        + pd.to_numeric(intraday_df["Close"], errors="coerce")
    ) / 3.0
    vwap = float((typical * vol).sum() / total_vol)
    if not np.isfinite(vwap) or vwap <= 0:
        return None, DataStatus.UNAVAILABLE
    return round(vwap, 4), DataStatus.AVAILABLE


def compute_next_resistance(
    daily_df: Optional[pd.DataFrame],
    reference_price: Optional[float],
    direction: int = 1,
    lookback: int = 120,
) -> Optional[float]:
    """
    Finds nearest meaningful overhead swing high (long) or underlying swing low (short)
    beyond reference price using a 7-bar fractal pivot (left=3, right=3; 5-bar fallback
    for short histories) and a 1.5% minimum separation buffer to ignore minor wick noise.
    """
    if daily_df is None or daily_df.empty or reference_price is None or reference_price <= 0:
        return None
    window = daily_df.tail(lookback)
    min_sep = 0.015  # 1.5% minimum clearance to ignore micro-wick noise immediately above pivot
    if direction == 1:
        highs = pd.to_numeric(window["High"], errors="coerce").dropna()
        arr = highs.to_numpy()
        span = 3 if len(arr) >= 10 else 1
        pivots = []
        for i in range(span, len(arr) - span):
            left_ok = all(arr[i] >= arr[i - k] for k in range(1, span + 1))
            right_ok = all(arr[i] >= arr[i + k] for k in range(1, span + 1))
            if left_ok and right_ok and arr[i] > reference_price * (1.0 + min_sep):
                pivots.append(float(arr[i]))
        if pivots:
            return round(min(pivots), 4)
        max_h = float(highs.max()) if not highs.empty else 0.0
        return round(max_h, 4) if max_h > reference_price * (1.0 + min_sep) else None
    else:
        lows = pd.to_numeric(window["Low"], errors="coerce").dropna()
        arr = lows.to_numpy()
        span = 3 if len(arr) >= 10 else 1
        pivots = []
        for i in range(span, len(arr) - span):
            left_ok = all(arr[i] <= arr[i - k] for k in range(1, span + 1))
            right_ok = all(arr[i] <= arr[i + k] for k in range(1, span + 1))
            if left_ok and right_ok and arr[i] < reference_price * (1.0 - min_sep):
                pivots.append(float(arr[i]))
        if pivots:
            return round(max(pivots), 4)
        min_l = float(lows.min()) if not lows.empty else 0.0
        return round(min_l, 4) if 0 < min_l < reference_price * (1.0 - min_sep) else None


def build_technical_context(
    symbol: str,
    setup: Optional[Setup],
    quote: ExtendedHoursQuote,
    df_1h: Optional[pd.DataFrame] = None,
    df_daily: Optional[pd.DataFrame] = None,
    df_intraday_today: Optional[pd.DataFrame] = None,
) -> TechnicalContext:
    """
    Combines existing BreakoutEngine Setup with live quote proximity and incremental indicators.
    """
    direction = 1
    existing_state = "IDLE"
    setup_label = "NONE"
    trigger = None
    support = None
    resistance = None
    base_width = None
    atr_1h = None
    rs_pct = None
    rs_trend = None
    rvol_1h = None
    retest_count = 0
    failed_count = 0
    comp_score = 0
    comp_grade = ""

    if setup is not None:
        existing_state = setup.state.value if hasattr(setup.state, "value") else str(setup.state)
        if setup.direction in (1, -1):
            direction = int(setup.direction)
        elif setup.trend in (1, -1):
            direction = int(setup.trend)

        if setup.retest_confirmed:
            setup_label = "Retest"
            retest_count = 1
        elif setup.state in (State.BUY, State.SELL):
            setup_label = "Breakout"
        elif setup.state == State.CONTRACTION:
            setup_label = "VCP"
        else:
            setup_label = existing_state

        resistance = float(setup.resistance) if setup.resistance and setup.resistance > 0 else None
        support = float(setup.support) if setup.support and setup.support > 0 else None
        if direction == 1:
            trigger = float(setup.breakout_level) if (setup.breakout_level and setup.breakout_level > 0) else resistance
        else:
            trigger = float(setup.breakout_level) if (setup.breakout_level and setup.breakout_level > 0) else support

        base_width = float(setup.base_width_pct) if setup.base_width_pct is not None else None
        atr_1h = float(setup.atr) if setup.atr and setup.atr > 0 else None
        rs_pct = float(setup.sector_rs_pct) if setup.sector_rs_pct is not None else None
        rs_trend = setup.rs_trend
        rvol_1h = float(setup.rvol) if setup.rvol is not None else None
        failed_count = int(getattr(setup, "failed_breakouts_in_base", 0) or 0)
        comp_score = int(getattr(setup, "composite_score", 0) or 0)
        comp_grade = str(getattr(setup, "composite_grade", "") or "")

    # Fallback structural levels from recent 20-day daily high/low only if BreakoutEngine didn't set a box
    if df_daily is not None and not df_daily.empty and len(df_daily) >= 20:
        if resistance is None:
            resistance = round(float(df_daily["High"].tail(20).max()), 4)
        if support is None:
            support = round(float(df_daily["Low"].tail(20).min()), 4)
        if trigger is None:
            trigger = resistance if direction == 1 else support

    atr_daily = compute_daily_atr(df_daily)
    rsi_src = df_daily["Close"] if (df_daily is not None and len(df_daily) >= 16) else (
        df_1h["Close"] if (df_1h is not None and len(df_1h) >= 16) else None
    )
    rsi_14 = compute_rsi(rsi_src) if rsi_src is not None else None

    sma_20 = None
    sma_50 = None
    if df_daily is not None and not df_daily.empty:
        closes = pd.to_numeric(df_daily["Close"], errors="coerce").dropna()
        if len(closes) >= 20:
            sma_20 = round(float(closes.rolling(20).mean().iloc[-1]), 4)
        if len(closes) >= 50:
            sma_50 = round(float(closes.rolling(50).mean().iloc[-1]), 4)

    vwap, vwap_status = compute_intraday_vwap(df_intraday_today)
    orb_high = None
    orb_low = None
    if df_intraday_today is not None and not df_intraday_today.empty:
        first_bars = df_intraday_today.head(3)  # ~15m on 5m bars
        orb_high = round(float(first_bars["High"].max()), 4)
        orb_low = round(float(first_bars["Low"].min()), 4)

    eff_px = quote.effective_price
    dist_trigger = None
    if eff_px is not None and trigger is not None and trigger > 0:
        if direction == 1:
            # Positive = still below trigger (approaching); negative = already above trigger
            dist_trigger = round(((trigger - eff_px) / eff_px) * 100.0, 3)
        else:
            dist_trigger = round(((eff_px - trigger) / eff_px) * 100.0, 3)

    dist_res = None
    if eff_px is not None and resistance is not None and eff_px > 0:
        dist_res = round(((resistance - eff_px) / eff_px) * 100.0, 3)

    dist_sup = None
    if eff_px is not None and support is not None and eff_px > 0:
        dist_sup = round(((eff_px - support) / eff_px) * 100.0, 3)

    next_res = compute_next_resistance(df_daily, trigger or eff_px, direction=direction)

    return TechnicalContext(
        symbol=symbol.upper(),
        direction=direction,
        existing_state=existing_state,
        setup_label=setup_label,
        breakout_trigger=trigger,
        support_level=support,
        resistance_level=resistance,
        next_resistance_level=next_res,
        consolidation_range_pct=base_width,
        atr_1h=atr_1h,
        atr_daily=atr_daily,
        rsi_14=rsi_14,
        sma_20=sma_20,
        sma_50=sma_50,
        intraday_vwap=vwap,
        vwap_status=vwap_status,
        relative_strength_pct=rs_pct,
        rs_trend=rs_trend,
        rvol_1h=rvol_1h,
        retest_history_count=retest_count,
        failed_breakouts_in_base=failed_count,
        existing_composite_score=comp_score,
        existing_composite_grade=comp_grade,
        distance_to_trigger_pct=dist_trigger,
        distance_to_resistance_pct=dist_res,
        distance_to_support_pct=dist_sup,
        opening_range_high=orb_high,
        opening_range_low=orb_low,
    )
