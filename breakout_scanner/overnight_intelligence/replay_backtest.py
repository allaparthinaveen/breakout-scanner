"""
Strict Point-in-Time Historical Replay & Incremental Comparison Engine (Section 14).

Evaluates 3 strategies separately on identical historical bars with ZERO lookahead:
  1. existing_scanner_alone  — Existing BreakoutEngine VCP/breakout strategy
  2. new_intelligence_alone  — Pre-market gap / trigger proximity + remaining $5-$10 move + open confirmation
  3. combined_scanner        — Existing VCP structure + Overnight/Pre-Market Remaining Move & Exhaustion Gate

Anti-Leakage Guarantees:
- At decision day `t`, only bars `<= t-1` (for VCP/ATR/resistance) and day `t` Open (for pre-market/open confirmation)
  are visible. Day `t` High/Low/Close are NEVER visible at entry decision time.
- News articles (when provided) are strictly filtered to `published_at_utc <= entry_ts_utc`.
- Realistic fills: entry at day `t` Open + round-trip slippage/spread/commission friction; stop-through-gap fills
  at `min(Open, stop)` (long) / `max(Open, stop)` (short).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence
import math
import numpy as np
import pandas as pd

from breakout_scanner.engine import BreakoutEngine
from breakout_scanner.friction import MarketFrictionEngine
from breakout_scanner.models import State

from .config import OvernightIntelligenceConfig
from .market_context import build_market_context
from .models import (
    DataStatus,
    ExtendedHoursQuote,
    MarketContextSnapshot,
    NewsArticle,
    SessionPhase,
)
from .news_intelligence import evaluate_news_for_symbol
from .remaining_move import evaluate_remaining_movement
from .technical_context import build_technical_context


@dataclass
class ReplayTrade:
    symbol: str
    mode: str
    entry_date: str
    exit_date: str
    direction: int
    entry_price: float
    stop_loss: float
    exit_price: float
    exit_reason: str
    pnl_per_share: float
    r_multiple: float
    days_held: int
    hit_5_target: bool
    hit_10_target: bool
    was_late_entry: bool
    was_false_breakout: bool
    friction_per_share: float


@dataclass
class ReplaySummaryMetrics:
    mode: str
    total_trades: int
    win_rate_pct: float
    profit_factor: Optional[float]
    avg_profit_per_share: float
    avg_loss_per_share: float
    max_drawdown_pct: float
    expectancy_r: float
    target_5_hit_rate_pct: float
    target_10_hit_rate_pct: float
    avg_days_to_target: Optional[float]
    late_entry_frequency_pct: float
    false_breakout_frequency_pct: float
    trades: List[ReplayTrade] = field(default_factory=list)


def _simulate_swing_trade(
    symbol: str,
    mode: str,
    direction: int,
    entry_bar_idx: int,
    daily_df: pd.DataFrame,
    raw_entry: float,
    stop_loss: float,
    target_price: float,
    was_late_entry: bool,
    max_hold_days: int = 5,
    spread_bps: float = 8.0,
    friction_engine: Optional[MarketFrictionEngine] = None,
) -> Optional[ReplayTrade]:
    """
    Simulates a realistic 2-5 trading day swing trade forward from `entry_bar_idx`
    with round-trip spread/slippage friction and gap-through-stop fills.
    """
    if raw_entry <= 0 or stop_loss <= 0 or abs(raw_entry - stop_loss) <= 1e-6:
        return None
    f_eng = friction_engine or MarketFrictionEngine()
    half_slip = raw_entry * (spread_bps / 20_000.0)
    fill_entry = raw_entry + (half_slip * direction)
    # Defensive invariant: stop must strictly lie on the adverse side of entry (prevents phantom stop-wins)
    if direction == 1 and stop_loss >= fill_entry:
        return None
    if direction == -1 and stop_loss <= fill_entry:
        return None
    risk = abs(fill_entry - stop_loss)
    if risk <= 1e-6:
        return None

    fb = f_eng.calculate_round_trip_friction(symbol, fill_entry, stop_loss, shares=100.0, held_overnight=True)
    fee_per_share = max(fb.total_dollar_friction / 100.0, raw_entry * (spread_bps / 10_000.0))

    entry_date = str(daily_df.index[entry_bar_idx])[:10]
    exit_price = None
    exit_reason = "TIME_EXIT"
    exit_idx = min(len(daily_df) - 1, entry_bar_idx + max_hold_days)
    hit_5 = False
    hit_10 = False
    days_to_tgt: Optional[int] = None

    for j in range(entry_bar_idx, min(len(daily_df), entry_bar_idx + max_hold_days + 1)):
        row = daily_df.iloc[j]
        o_px = float(row["Open"])
        h_px = float(row["High"])
        l_px = float(row["Low"])
        c_px = float(row["Close"])

        # Check $5 and $10 favorable excursions intrabar (strictly only before stop on subsequent bars)
        # Conservative ordering: check stop FIRST on every bar!
        if direction == 1:
            if j > entry_bar_idx and o_px <= stop_loss:
                exit_price = o_px  # Gap-through-stop realistic fill
                exit_reason = "STOP_GAP"
                exit_idx = j
                break
            if l_px <= stop_loss:
                exit_price = stop_loss
                exit_reason = "STOP_LOSS"
                exit_idx = j
                break
            if (h_px - fill_entry) >= 5.0:
                hit_5 = True
                if days_to_tgt is None:
                    days_to_tgt = max(1, j - entry_bar_idx)
            if (h_px - fill_entry) >= 10.0:
                hit_10 = True
            if h_px >= target_price:
                exit_price = target_price
                exit_reason = "TARGET_HIT"
                exit_idx = j
                break
        else:
            if j > entry_bar_idx and o_px >= stop_loss:
                exit_price = o_px
                exit_reason = "STOP_GAP"
                exit_idx = j
                break
            if h_px >= stop_loss:
                exit_price = stop_loss
                exit_reason = "STOP_LOSS"
                exit_idx = j
                break
            if (fill_entry - l_px) >= 5.0:
                hit_5 = True
                if days_to_tgt is None:
                    days_to_tgt = max(1, j - entry_bar_idx)
            if (fill_entry - l_px) >= 10.0:
                hit_10 = True
            if l_px <= target_price:
                exit_price = target_price
                exit_reason = "TARGET_HIT"
                exit_idx = j
                break

        if j == exit_idx:
            exit_price = c_px
            exit_reason = "TIME_EXIT_5D"

    if exit_price is None:
        exit_price = float(daily_df.iloc[exit_idx]["Close"])

    gross_pnl = (exit_price - fill_entry) * direction
    net_pnl = round(gross_pnl - fee_per_share, 4)
    r_mult = round(net_pnl / risk, 3)
    days_held = max(1, exit_idx - entry_bar_idx)
    was_false_bo = exit_reason in ("STOP_LOSS", "STOP_GAP") and days_held <= 2

    return ReplayTrade(
        symbol=symbol,
        mode=mode,
        entry_date=entry_date,
        exit_date=str(daily_df.index[exit_idx])[:10],
        direction=direction,
        entry_price=round(fill_entry, 4),
        stop_loss=round(stop_loss, 4),
        exit_price=round(exit_price, 4),
        exit_reason=exit_reason,
        pnl_per_share=net_pnl,
        r_multiple=r_mult,
        days_held=days_held,
        hit_5_target=hit_5,
        hit_10_target=hit_10,
        was_late_entry=was_late_entry,
        was_false_breakout=was_false_bo,
        friction_per_share=round(fee_per_share, 4),
    )


def aggregate_replay_metrics(mode: str, trades: Sequence[ReplayTrade]) -> ReplaySummaryMetrics:
    n = len(trades)
    if n == 0:
        return ReplaySummaryMetrics(
            mode=mode,
            total_trades=0,
            win_rate_pct=0.0,
            profit_factor=None,
            avg_profit_per_share=0.0,
            avg_loss_per_share=0.0,
            max_drawdown_pct=0.0,
            expectancy_r=0.0,
            target_5_hit_rate_pct=0.0,
            target_10_hit_rate_pct=0.0,
            avg_days_to_target=None,
            late_entry_frequency_pct=0.0,
            false_breakout_frequency_pct=0.0,
            trades=[],
        )

    wins = [t for t in trades if t.pnl_per_share > 0]
    losses = [t for t in trades if t.pnl_per_share <= 0]
    # R-normalized Profit Factor (1% equal-risk per trade; prevents high-priced stocks from distorting PF)
    gross_r_win = sum(t.r_multiple for t in trades if t.r_multiple > 0)
    gross_r_loss = abs(sum(t.r_multiple for t in trades if t.r_multiple <= 0))
    pf = round(gross_r_win / gross_r_loss, 3) if gross_r_loss > 0 else (None if gross_r_win == 0 else 999.0)

    # Equity curve assuming 1% risk per trade
    equity = 100.0
    peak = 100.0
    max_dd = 0.0
    for t in trades:
        equity *= (1.0 + 0.01 * t.r_multiple)
        peak = max(peak, equity)
        dd = ((peak - equity) / peak) * 100.0 if peak > 0 else 0.0
        max_dd = max(max_dd, dd)

    tgt_days = [t.days_held for t in trades if t.exit_reason == "TARGET_HIT" or t.hit_5_target]
    return ReplaySummaryMetrics(
        mode=mode,
        total_trades=n,
        win_rate_pct=round(len(wins) / n * 100.0, 2),
        profit_factor=pf,
        avg_profit_per_share=round(float(np.mean([t.pnl_per_share for t in wins])), 3) if wins else 0.0,
        avg_loss_per_share=round(float(np.mean([t.pnl_per_share for t in losses])), 3) if losses else 0.0,
        max_drawdown_pct=round(max_dd, 2),
        expectancy_r=round(float(np.mean([t.r_multiple for t in trades])), 3),
        target_5_hit_rate_pct=round(sum(1 for t in trades if t.hit_5_target) / n * 100.0, 2),
        target_10_hit_rate_pct=round(sum(1 for t in trades if t.hit_10_target) / n * 100.0, 2),
        avg_days_to_target=round(float(np.mean(tgt_days)), 2) if tgt_days else None,
        late_entry_frequency_pct=round(sum(1 for t in trades if t.was_late_entry) / n * 100.0, 2),
        false_breakout_frequency_pct=round(sum(1 for t in trades if t.was_false_breakout) / n * 100.0, 2),
        trades=list(trades),
    )


def run_point_in_time_replay(
    symbol_daily_dfs: Dict[str, pd.DataFrame],
    base_scanner_cfg: Optional[Dict[str, Any]] = None,
    intel_cfg: Optional[OvernightIntelligenceConfig] = None,
    historical_news: Optional[Dict[str, List[NewsArticle]]] = None,
    warmup_bars: int = 55,
) -> Dict[str, ReplaySummaryMetrics]:
    """
    Replays daily historical data strictly point-in-time across all symbols and compares:
      - existing_scanner_alone
      - new_intelligence_alone
      - combined_scanner
    """
    if base_scanner_cfg is not None:
        sc_cfg = base_scanner_cfg
    else:
        from pathlib import Path
        from breakout_scanner.config import load_config
        prof = Path("config/profiles/us_production.yaml")
        sc_cfg = load_config(str(prof)) if prof.is_file() else {
            "trend": {"sma_length": 50, "use_trend_filter": True, "use_slope_filter": False},
            "base": {"base_lookback": 20, "tight_lookback": 5, "max_base_range_pct": 15.0, "max_tight_range_pct": 8.0, "require_tightening": False, "min_setup_bars": 4, "max_setup_bars": 30, "min_box_density_pct": 65.0},
            "volume": {"use_volume_contraction": False, "volume_length": 20, "contraction_ratio": 0.90, "use_breakout_volume": True, "breakout_multiplier": 1.15},
            "breakout": {"buffer_pct": 0.1, "close_location": 0.50, "require_momentum_candle": True, "min_body_pct": 35.0, "allow_shorts": False},
            "risk": {"atr_length": 14, "atr_multiplier": 1.5, "min_stop_pct": 0.75, "max_stop_pct": 6.0, "use_structure_stop": True, "structure_buffer_pct": 0.25},
            "target": {"target_lookback": 50, "tp1_r": 1.5, "tp2_r": 2.5},
            "management": {"use_breakeven": True, "breakeven_offset_pct": 0.10, "max_hold_days": 5, "use_time_exit": True, "use_failed_breakout_exit": True, "failed_breakout_max_bars": 3},
        }
    icfg = intel_cfg or OvernightIntelligenceConfig()
    f_eng = MarketFrictionEngine(sc_cfg)
    news_map = historical_news or {}

    trades_existing: List[ReplayTrade] = []
    trades_new: List[ReplayTrade] = []
    trades_combined: List[ReplayTrade] = []

    for sym, df in symbol_daily_dfs.items():
        if df is None or len(df) < warmup_bars + 7:
            continue
        df_sorted = df.sort_index()
        cool_ex = -1
        cool_new = -1
        cool_comb = -1

        for i in range(warmup_bars, len(df_sorted) - 6):
            # Strict point-in-time rolling window <= t-1 (120 bars covers SMA50/50-bar targets without O(N^2) blowup)
            hist = df_sorted.iloc[max(0, i - 120):i]
            prev_close = float(hist["Close"].iloc[-1])
            open_t = float(df_sorted["Open"].iloc[i])  # Known at market open on day t
            bar_dt = pd.Timestamp(df_sorted.index[i]).to_pydatetime()
            if bar_dt.tzinfo is None:
                bar_dt = bar_dt.replace(tzinfo=timezone.utc)

            # Run existing BreakoutEngine ONLY on history <= t-1
            eng = BreakoutEngine(sc_cfg, sym)
            setup = eng.run(hist)

            # Build point-in-time pre-market/open quote using day t Open vs t-1 Close
            quote = ExtendedHoursQuote(
                symbol=sym,
                provider="historical_replay",
                session_phase=SessionPhase.PREMARKET,
                as_of_utc=bar_dt,
                prev_close=prev_close,
                premarket_price=open_t,
                last_price=open_t,
                bid=round(open_t * 0.9996, 4),
                ask=round(open_t * 1.0004, 4),
                feed_scope="historical_open_replay",
                quote_status=DataStatus.AVAILABLE,
                volume_status=DataStatus.AVAILABLE,
            )

            tech = build_technical_context(sym, setup, quote, df_daily=hist)
            rm = evaluate_remaining_movement(sym, quote, tech, daily_df=hist, config=icfg.dollar_targets, friction_engine=f_eng)

            # Strict point-in-time news filter (only published <= bar_dt)
            sym_news = [a for a in news_map.get(sym, []) if a.published_at_utc <= bar_dt]
            news_sum = evaluate_news_for_symbol(
                sym, sym_news, gap_pct=quote.gap_pct, move_consumed_ratio=rm.move_consumed_ratio, config=icfg.news, now_utc=bar_dt
            )
            _ = build_market_context({}, now_utc=bar_dt)

            # 1. Existing Scanner Alone: enters day t Open if BreakoutEngine signaled BUY on t-1
            if i > cool_ex and setup.state == State.BUY and setup.stop is not None and setup.tp2 is not None:
                # Entry on day t Open (realistic next-bar open fill)
                was_late = bool(rm.is_late_chase or rm.is_exhausted)
                tr = _simulate_swing_trade(
                    sym, "existing_scanner_alone", 1, i, df_sorted,
                    raw_entry=open_t, stop_loss=float(setup.stop), target_price=float(setup.tp2),
                    was_late_entry=was_late, max_hold_days=5, friction_engine=f_eng,
                )
                if tr is not None:
                    trades_existing.append(tr)
                    cool_ex = i + tr.days_held

            # 2. New Intelligence Alone (long-only parity with us_production.yaml allow_shorts=false)
            gap = quote.gap_pct or 0.0
            dist = tech.distance_to_trigger_pct
            if (
                i > cool_new
                and tech.direction == 1
                and 0.5 <= gap <= 5.0
                and dist is not None
                and dist <= 2.5
                and not rm.is_exhausted
                and not rm.rejection_reasons
                and rm.stop_loss is not None
                and rm.stop_loss < open_t
                and rm.target_2 is not None
                and (news_sum.dominant_sentiment != "NEGATIVE")
            ):
                tr = _simulate_swing_trade(
                    sym, "new_intelligence_alone", 1, i, df_sorted,
                    raw_entry=open_t, stop_loss=rm.stop_loss, target_price=rm.target_2,
                    was_late_entry=rm.is_late_chase, max_hold_days=5, friction_engine=f_eng,
                )
                if tr is not None:
                    trades_new.append(tr)
                    cool_new = i + tr.days_held

            # 3. Combined Scanner: Existing VCP/Breakout/Contraction approaching or triggering + Remaining Move NOT exhausted/late
            existing_ready = setup.state in (State.BUY, State.CONTRACTION)
            if (
                i > cool_comb
                and existing_ready
                and tech.direction == 1
                and dist is not None
                and dist <= 2.0
                and gap >= 0.3
                and not rm.is_exhausted
                and not rm.is_late_chase
                and not rm.rejection_reasons
                and rm.stop_loss is not None
                and rm.stop_loss < open_t
                and rm.target_2 is not None
                and (news_sum.dominant_sentiment != "NEGATIVE")
            ):
                tr = _simulate_swing_trade(
                    sym, "combined_scanner", 1, i, df_sorted,
                    raw_entry=open_t, stop_loss=rm.stop_loss, target_price=rm.target_2,
                    was_late_entry=False, max_hold_days=5, friction_engine=f_eng,
                )
                if tr is not None:
                    trades_combined.append(tr)
                    cool_comb = i + tr.days_held

    return {
        "existing_scanner_alone": aggregate_replay_metrics("existing_scanner_alone", trades_existing),
        "new_intelligence_alone": aggregate_replay_metrics("new_intelligence_alone", trades_new),
        "combined_scanner": aggregate_replay_metrics("combined_scanner", trades_combined),
    }
