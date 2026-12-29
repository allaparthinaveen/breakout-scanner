"""
Daily Uncapped Trend Breakout Engine (`S1` US / `S2` NSE)
=========================================================
Generates EOD next-session breakout orders and daily trailing-stop / exit updates
for open positions. Zero intraday noise, zero 2R profit cap, strict gap-cap guard.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple
import math

import numpy as np
import pandas as pd

from .config import MarketDailyConfig
from .indicators import compute_daily_indicators


@dataclass
class SwingSignalCandidate:
    market: str
    strategy: str
    symbol: str
    signal_date: str              # YYYY-MM-DD (completed EOD bar)
    signal_close: float
    breakout_level: float         # Prior 20d or 55d High
    max_entry_price: float        # Gap cap: signal_close * (1 + max_gap_cap_pct/100)
    est_initial_stop: float       # Estimated stop assuming fill at signal_close
    est_risk_pct: float
    atr14: float
    vol_ratio: float
    rs60_pct: float
    dollar_vol: float
    score: float
    suggested_shares: int
    suggested_notional: float


@dataclass
class PositionTrailUpdate:
    trade_id: str
    symbol: str
    as_of_date: str
    last_close: float
    last_high: float
    last_low: float
    prev_stop: float
    new_stop: float               # Monotonically non-decreasing trailing stop
    highest_high: float
    unrealized_pct: float
    unrealized_r: float
    days_held: int
    action: str                   # "HOLD", "TRAIL_RAISED", "EXIT_STOP_HIT", "EXIT_NEXT_OPEN_SMA50", "EXIT_TIME"
    exit_price_if_hit: Optional[float] = None
    reason: str = ""


def compute_initial_stop(entry_price: float, atr14: float, cfg: MarketDailyConfig) -> float:
    raw = entry_price - cfg.atr_stop_mult * atr14
    upper = entry_price * (1.0 - cfg.min_stop_pct / 100.0)
    lower = entry_price * (1.0 - cfg.max_stop_pct / 100.0)
    return round(float(max(lower, min(raw, upper))), 4)


def compute_position_shares(
    entry_price: float,
    stop_price: float,
    equity: float,
    free_cash: float,
    cfg: MarketDailyConfig,
) -> int:
    risk_ps = entry_price - stop_price
    if entry_price <= 0 or risk_ps <= 0 or equity <= 0 or free_cash <= 0:
        return 0
    val_by_risk = (equity * (cfg.risk_per_trade_pct / 100.0)) / (risk_ps / entry_price)
    max_notional = min(val_by_risk, equity * (cfg.max_pos_pct / 100.0), free_cash)
    if max_notional < entry_price:
        return 0
    return int(math.floor(max_notional / entry_price))


def evaluate_market_regime(bench_df: Optional[pd.DataFrame], cfg: MarketDailyConfig) -> Dict[str, Any]:
    """Evaluates EOD benchmark regime using completed daily bars."""
    if bench_df is None or len(bench_df) < 205:
        return {
            "as_of_date": None,
            "close": None,
            "sma50": None,
            "sma200": None,
            "above_sma50": False,
            "above_sma200": False,
            "swing_regime_bull": False,
            "bench_ret60": 0.0,
        }
    ind = compute_daily_indicators(bench_df)
    last = ind.iloc[-1]
    c = float(last["Close"])
    s50 = float(last["SMA50"]) if np.isfinite(last["SMA50"]) else float("nan")
    s200 = float(last["SMA200"]) if np.isfinite(last["SMA200"]) else float("nan")
    above50 = bool(np.isfinite(s50) and c > s50)
    above200 = bool(np.isfinite(s200) and c > s200)
    swing_ok = above50 if cfg.regime_sma_length <= 50 else above200
    ret60 = float(last["Ret60"]) if np.isfinite(last["Ret60"]) else 0.0
    return {
        "as_of_date": str(pd.Timestamp(ind.index[-1]).date()),
        "close": round(c, 2),
        "sma50": round(s50, 2) if np.isfinite(s50) else None,
        "sma200": round(s200, 2) if np.isfinite(s200) else None,
        "above_sma50": above50,
        "above_sma200": above200,
        "swing_regime_bull": swing_ok,
        "bench_ret60": ret60,
    }


def scan_eod_swing_candidates(
    frames: Dict[str, pd.DataFrame],
    cfg: MarketDailyConfig,
    equity: float,
    free_cash: float,
    active_symbols: Sequence[str] = (),
) -> Tuple[Dict[str, Any], List[SwingSignalCandidate]]:
    """
    Scans all symbols at the latest completed daily close for S1 (US) / S2 (NSE)
    uncapped trend breakouts. Returns (regime_info, ranked_candidates).
    """
    bench_df = frames.get(cfg.benchmark_symbol)
    regime = evaluate_market_regime(bench_df, cfg)
    if not regime["swing_regime_bull"]:
        return regime, []

    bench_ret60 = float(regime["bench_ret60"])
    held_set = {s.upper() for s in active_symbols}
    candidates: List[SwingSignalCandidate] = []

    for sym, raw_df in frames.items():
        if sym == cfg.benchmark_symbol or sym.upper() in held_set:
            continue
        ind = compute_daily_indicators(raw_df)
        if len(ind) < 205:
            continue

        row = ind.iloc[-1]
        sig_date = str(pd.Timestamp(ind.index[-1]).date())
        # Ignore stale symbols lagging > 3 calendar days behind benchmark
        if regime["as_of_date"] is not None:
            lag = (pd.Timestamp(regime["as_of_date"]) - pd.Timestamp(sig_date)).days
            if lag > 4:
                continue

        c = float(row["Close"])
        atr = float(row["ATR14"])
        s50 = float(row["SMA50"])
        s200 = float(row["SMA200"])
        s200_prev20 = float(row["SMA200_Prev20"])
        dvol = float(row["DollarVol20"])
        vratio = float(row["VolRatio20"]) if np.isfinite(row["VolRatio20"]) else 0.0
        ret60 = float(row["Ret60"]) if np.isfinite(row["Ret60"]) else 0.0

        if not (np.isfinite(c) and c > 0 and np.isfinite(atr) and atr > 0 and np.isfinite(s50) and np.isfinite(s200)):
            continue
        if not np.isfinite(dvol) or dvol < cfg.min_dollar_vol:
            continue

        # Trend structure
        if cfg.require_above_sma50 and not (c > s50):
            continue
        if not (c > s200 and s50 > s200):
            continue
        if cfg.require_sma200_rising and not (np.isfinite(s200_prev20) and s200 > s200_prev20):
            continue

        # Volume expansion filter (S1 US uses >= 1.2x; S2 NSE Turtle does not require volume spike)
        if cfg.breakout_vol_mult is not None and vratio < cfg.breakout_vol_mult:
            continue

        # Channel breakout strictly against PRIOR N completed bars
        bo_col = "High20_Prev" if cfg.breakout_lookback <= 20 else "High55_Prev"
        bo_level = float(row[bo_col])
        if not np.isfinite(bo_level) or c <= bo_level:
            continue

        rs60 = ret60 - bench_ret60
        est_stop = compute_initial_stop(c, atr, cfg)
        est_risk_pct = round((c - est_stop) / c * 100.0, 2)
        shares = compute_position_shares(c, est_stop, equity, free_cash, cfg)
        max_entry = round(c * (1.0 + cfg.max_gap_cap_pct / 100.0), 4)
        score = round(rs60 * 100.0 + (min(vratio, 5.0) * 5.0 if cfg.breakout_vol_mult else 0.0), 2)

        candidates.append(
            SwingSignalCandidate(
                market=cfg.market,
                strategy=cfg.swing_strategy,
                symbol=sym,
                signal_date=sig_date,
                signal_close=round(c, 4),
                breakout_level=round(bo_level, 4),
                max_entry_price=max_entry,
                est_initial_stop=est_stop,
                est_risk_pct=est_risk_pct,
                atr14=round(atr, 4),
                vol_ratio=round(vratio, 2),
                rs60_pct=round(rs60 * 100.0, 2),
                dollar_vol=round(dvol, 0),
                score=score,
                suggested_shares=shares,
                suggested_notional=round(shares * c, 2),
            )
        )

    candidates.sort(key=lambda x: x.score, reverse=True)
    return regime, candidates


def build_daily_pivot_armed_candidates(
    frames: Dict[str, pd.DataFrame],
    cfg: MarketDailyConfig,
    lookback: int = 55,
    max_below_pivot_pct: float = 5.0,
    min_rs60_pct: float = 0.0,
) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """
    Identifies coiled Daily uptrend leaders sitting within `max_below_pivot_pct`
    BELOW their 55-day High pivot for live intraday Upstox/Alpaca tripwire alerts.
    Reproducible 5-year historical benchmark script: `research/backtest_daily_55d_tripwire.py`.
    NOTE: Historical backtests on the current 2026 watchlist include survivorship bias
    (historical delistings excluded) and must be validated forward via paper logs.
    """
    bench_df = frames.get(cfg.benchmark_symbol)
    regime = evaluate_market_regime(bench_df, cfg)
    if not regime["swing_regime_bull"]:
        return regime, []

    bench_ret60 = float(regime["bench_ret60"])
    as_of = regime["as_of_date"] or "UNKNOWN"
    armed_dicts: List[Dict[str, Any]] = []

    for sym, raw_df in frames.items():
        if sym == cfg.benchmark_symbol:
            continue
        ind = compute_daily_indicators(raw_df)
        if len(ind) < 205:
            continue
        row = ind.iloc[-1]
        sym_date = str(pd.Timestamp(ind.index[-1]).date())
        if regime["as_of_date"] is not None:
            if (pd.Timestamp(regime["as_of_date"]) - pd.Timestamp(sym_date)).days > 4:
                continue

        c = float(row["Close"])
        atr = float(row["ATR14"])
        s50 = float(row["SMA50"])
        s200 = float(row["SMA200"])
        s200_prev = float(row["SMA200_Prev20"])
        dvol = float(row["DollarVol20"])
        ret60 = float(row["Ret60"]) if np.isfinite(row["Ret60"]) else -1.0

        if not (np.isfinite(c) and c > 0 and np.isfinite(atr) and atr > 0 and np.isfinite(s50) and np.isfinite(s200)):
            continue
        if not np.isfinite(dvol) or dvol < cfg.min_dollar_vol:
            continue
        # Strict Stage-2 uptrend: Close > SMA50 > SMA200 and rising SMA200
        if not (c > s50 and s50 > s200 and np.isfinite(s200_prev) and s200 > s200_prev):
            continue

        rs60_pct = (ret60 - bench_ret60) * 100.0
        if rs60_pct < min_rs60_pct:
            continue

        # 55-day High including latest completed bar -> tomorrow's live breakout pivot!
        piv = float(ind["High"].iloc[-lookback:].max())
        if not np.isfinite(piv) or piv <= 0 or c >= piv:
            continue
        dist_pct = (piv - c) / piv * 100.0
        if dist_pct > max_below_pivot_pct:
            continue

        init_stop = compute_initial_stop(piv, atr, cfg)
        if init_stop <= 0 or init_stop >= piv:
            continue

        # Score 75-100 ranked by RS60 strength + proximity to 55d high
        score = round(min(100.0, 75.0 + min(15.0, max(0.0, rs60_pct * 0.75)) + max(0.0, (5.0 - dist_pct) * 2.0)), 1)
        ctx = f"RS60 {rs60_pct:+.1f}% ↗ · 1D > 50 > 200 SMA · {cfg.benchmark_symbol} Bull"
        armed_dicts.append({
            "symbol": sym,
            "session_date": as_of,
            "pivot": round(piv, 4),
            "structural_stop": round(init_stop, 4),
            "atr": round(atr, 4),
            "score": score,
            "dist_pct": round(dist_pct, 2),
            "rs60_pct": round(rs60_pct, 2),
            "context_summary": ctx,
            "source_timeframe": "DAILY_55D",
        })

    armed_dicts.sort(key=lambda x: x["score"], reverse=True)
    return regime, armed_dicts


def evaluate_open_position_update(
    pos: Dict[str, Any],
    raw_df: pd.DataFrame,
    cfg: MarketDailyConfig,
) -> Optional[PositionTrailUpdate]:
    """
    Evaluates the latest completed bar(s) after `last_eval_date` (or `entry_date`)
    for an open paper position:
      1. Checks whether `curr_stop` was hit intrabar/gap on any new completed bar.
      2. Updates monotonic trailing stop (`Chandelier 3xATR` for US S1; `Low20` for NSE S2).
      3. Checks EOD close-based exit (`Close < SMA50` after >= 5 days for US S1) or max hold.
    """
    ind = compute_daily_indicators(raw_df)
    if ind.empty:
        return None

    entry_dt = pd.Timestamp(pos["entry_date"]).normalize()
    last_eval = pd.Timestamp(pos["last_eval_date"]).normalize() if pos.get("last_eval_date") else entry_dt
    entry_px = float(pos["entry_price"])
    init_stop = float(pos["initial_stop"])
    curr_stop = float(pos["current_stop"])
    highest_high = float(pos.get("highest_high") or entry_px)
    risk_ps = max(entry_px - init_stop, 1e-6)

    # All bars strictly after entry_date (for holding day count) and strictly after last_eval
    post_entry = ind[ind.index > entry_dt]
    new_bars = ind[ind.index > last_eval]

    if new_bars.empty:
        # Already up to date on latest completed bar; return current status snapshot
        last = ind.iloc[-1]
        c = float(last["Close"])
        return PositionTrailUpdate(
            trade_id=pos["trade_id"],
            symbol=pos["symbol"],
            as_of_date=str(pd.Timestamp(ind.index[-1]).date()),
            last_close=round(c, 4),
            last_high=round(float(last["High"]), 4),
            last_low=round(float(last["Low"]), 4),
            prev_stop=round(curr_stop, 4),
            new_stop=round(curr_stop, 4),
            highest_high=round(highest_high, 4),
            unrealized_pct=round((c / entry_px - 1.0) * 100.0, 2),
            unrealized_r=round((c - entry_px) / risk_ps, 2),
            days_held=int(len(post_entry)),
            action="HOLD",
            reason="Up to date",
        )

    prev_stop = curr_stop
    for dt_idx, row in new_bars.iterrows():
        o = float(row["Open"])
        h = float(row["High"])
        l = float(row["Low"])
        c = float(row["Close"])
        atr = float(row["ATR14"]) if np.isfinite(row["ATR14"]) else 0.0
        s50 = float(row["SMA50"]) if np.isfinite(row["SMA50"]) else float("nan")
        low20 = float(row["Low20_Curr"]) if np.isfinite(row["Low20_Curr"]) else float("nan")
        days_held = int((ind.index <= dt_idx).sum() - (ind.index <= entry_dt).sum())

        # 1. Stop check FIRST (pessimistic gap-through open or intrabar low)
        if o <= curr_stop:
            return PositionTrailUpdate(
                trade_id=pos["trade_id"], symbol=pos["symbol"], as_of_date=str(pd.Timestamp(dt_idx).date()),
                last_close=round(c, 4), last_high=round(h, 4), last_low=round(l, 4),
                prev_stop=round(prev_stop, 4), new_stop=round(curr_stop, 4), highest_high=round(highest_high, 4),
                unrealized_pct=round((o / entry_px - 1.0) * 100.0, 2),
                unrealized_r=round((o - entry_px) / risk_ps, 2),
                days_held=days_held, action="EXIT_STOP_HIT", exit_price_if_hit=round(o, 4),
                reason=f"Gap open {o:.2f} <= stop {curr_stop:.2f}",
            )
        if l <= curr_stop:
            return PositionTrailUpdate(
                trade_id=pos["trade_id"], symbol=pos["symbol"], as_of_date=str(pd.Timestamp(dt_idx).date()),
                last_close=round(c, 4), last_high=round(h, 4), last_low=round(l, 4),
                prev_stop=round(prev_stop, 4), new_stop=round(curr_stop, 4), highest_high=round(highest_high, 4),
                unrealized_pct=round((curr_stop / entry_px - 1.0) * 100.0, 2),
                unrealized_r=round((curr_stop - entry_px) / risk_ps, 2),
                days_held=days_held, action="EXIT_STOP_HIT", exit_price_if_hit=round(curr_stop, 4),
                reason=f"Low {l:.2f} hit stop {curr_stop:.2f}",
            )

        if h > highest_high:
            highest_high = h

        # 2. Update monotonic trailing stop for NEXT session
        if cfg.trail_mode == "CHANDELIER_SMA50" and atr > 0:
            chand = highest_high - cfg.chandelier_atr_mult * atr
            curr_stop = max(curr_stop, round(chand, 4))
        elif cfg.trail_mode == "LOW20" and np.isfinite(low20):
            curr_stop = max(curr_stop, round(low20, 4))

        # 3. EOD close-based exit signals (executed at next open)
        if cfg.trail_mode == "CHANDELIER_SMA50" and days_held >= cfg.sma_exit_min_days and np.isfinite(s50) and c < s50:
            return PositionTrailUpdate(
                trade_id=pos["trade_id"], symbol=pos["symbol"], as_of_date=str(pd.Timestamp(dt_idx).date()),
                last_close=round(c, 4), last_high=round(h, 4), last_low=round(l, 4),
                prev_stop=round(prev_stop, 4), new_stop=round(curr_stop, 4), highest_high=round(highest_high, 4),
                unrealized_pct=round((c / entry_px - 1.0) * 100.0, 2),
                unrealized_r=round((c - entry_px) / risk_ps, 2),
                days_held=days_held, action="EXIT_NEXT_OPEN_SMA50",
                reason=f"Close {c:.2f} < SMA50 {s50:.2f} (exit next open)",
            )

        if days_held >= cfg.max_hold_days:
            return PositionTrailUpdate(
                trade_id=pos["trade_id"], symbol=pos["symbol"], as_of_date=str(pd.Timestamp(dt_idx).date()),
                last_close=round(c, 4), last_high=round(h, 4), last_low=round(l, 4),
                prev_stop=round(prev_stop, 4), new_stop=round(curr_stop, 4), highest_high=round(highest_high, 4),
                unrealized_pct=round((c / entry_px - 1.0) * 100.0, 2),
                unrealized_r=round((c - entry_px) / risk_ps, 2),
                days_held=days_held, action="EXIT_TIME", exit_price_if_hit=round(c, 4),
                reason=f"Max hold {cfg.max_hold_days}d reached",
            )

    last_dt = new_bars.index[-1]
    last = new_bars.iloc[-1]
    c = float(last["Close"])
    days_held = int(len(post_entry))
    action = "TRAIL_RAISED" if curr_stop > prev_stop + 1e-6 else "HOLD"
    return PositionTrailUpdate(
        trade_id=pos["trade_id"],
        symbol=pos["symbol"],
        as_of_date=str(pd.Timestamp(last_dt).date()),
        last_close=round(c, 4),
        last_high=round(float(last["High"]), 4),
        last_low=round(float(last["Low"]), 4),
        prev_stop=round(prev_stop, 4),
        new_stop=round(curr_stop, 4),
        highest_high=round(highest_high, 4),
        unrealized_pct=round((c / entry_px - 1.0) * 100.0, 2),
        unrealized_r=round((c - entry_px) / risk_ps, 2),
        days_held=days_held,
        action=action,
        reason="Trail raised" if action == "TRAIL_RAISED" else "Holding",
    )
