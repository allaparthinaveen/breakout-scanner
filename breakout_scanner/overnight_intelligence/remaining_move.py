"""
Remaining Price Movement Analysis Engine (Section 6 — Core Value Engine).

Evaluates whether meaningful 2-5 trading day movement ($5, $7.50, $10 configurable)
is STILL AVAILABLE from a realistic entry, accounting for:
- ATR-based 2-5 day expected movement envelope & historical 5-day range
- Overnight/pre-market movement already completed
- Distance to next overhead resistance / support
- Realistic per-share dollar objective vs stock price percentage & volatility
- Execution friction (statutory + actual spread when available)
- Critical rejection rule: LATE_CHASE / MOVE_EXHAUSTED
"""

from __future__ import annotations

from typing import Dict, List, Optional
import math
import numpy as np
import pandas as pd

from breakout_scanner.friction import MarketFrictionEngine
from .config import DollarTargetConfig
from .models import (
    DollarTargetFeasibility,
    ExtendedHoursQuote,
    MoveStatus,
    RemainingMoveAssessment,
    TechnicalContext,
)


def _historical_5d_move_stats(daily_df: Optional[pd.DataFrame]) -> tuple[Optional[float], str]:
    """Computes empirical 75th-percentile 5-day directional range and volatility regime."""
    if daily_df is None or daily_df.empty or len(daily_df) < 25:
        return None, "NORMAL"
    high = pd.to_numeric(daily_df["High"], errors="coerce")
    low = pd.to_numeric(daily_df["Low"], errors="coerce")
    close = pd.to_numeric(daily_df["Close"], errors="coerce")
    roll_5d = (high.rolling(5).max() - low.rolling(5).min()).dropna()
    if roll_5d.empty:
        return None, "NORMAL"
    p75_move = float(np.percentile(roll_5d.tail(60), 75))

    prev_c = close.shift(1)
    tr = pd.concat([(high - low), (high - prev_c).abs(), (low - prev_c).abs()], axis=1).max(axis=1)
    atr14 = tr.ewm(alpha=1.0 / 14.0, adjust=False).mean()
    curr_atr = float(atr14.iloc[-1])
    base_atr = float(atr14.tail(40).mean()) if len(atr14) >= 20 else curr_atr
    if base_atr > 0:
        ratio = curr_atr / base_atr
        regime = "EXPANDED" if ratio >= 1.25 else ("COMPRESSED" if ratio <= 0.80 else "NORMAL")
    else:
        regime = "NORMAL"
    return round(p75_move, 4), regime


def evaluate_remaining_movement(
    symbol: str,
    quote: ExtendedHoursQuote,
    technical: TechnicalContext,
    daily_df: Optional[pd.DataFrame] = None,
    config: Optional[DollarTargetConfig] = None,
    friction_engine: Optional[MarketFrictionEngine] = None,
) -> RemainingMoveAssessment:
    """
    Calculates realistic remaining 2-5 day price movement and scores $5 / $7.50 / $10
    feasibility without fabricating missing price or volatility inputs.
    """
    cfg = config or DollarTargetConfig()
    f_eng = friction_engine or MarketFrictionEngine()
    direction = technical.direction if technical.direction in (1, -1) else 1

    eff_px = quote.effective_price
    prev_close = quote.prev_close
    if prev_close is None and daily_df is not None and not daily_df.empty:
        prev_close = float(pd.to_numeric(daily_df["Close"], errors="coerce").dropna().iloc[-1])

    # Never substitute breakout_trigger when live quote price is unavailable
    realistic_entry = eff_px
    if realistic_entry is None or realistic_entry <= 0:
        return RemainingMoveAssessment(
            symbol=symbol.upper(),
            direction=direction,
            realistic_entry=None,
            stop_loss=None,
            target_1=None,
            target_2=None,
            expected_5d_move_usd=None,
            already_moved_usd=None,
            move_consumed_ratio=None,
            remaining_upside_usd=None,
            remaining_downside_usd=None,
            distance_to_next_resistance_usd=None,
            risk_reward_ratio=None,
            estimated_friction_usd=None,
            estimated_friction_r=None,
            volatility_regime="UNKNOWN",
            holding_period_days=f"{cfg.holding_days_min}-{cfg.holding_days_max} trading days",
            move_status=MoveStatus.UNAVAILABLE,
            rejection_reasons=["MISSING_PRICE_DATA: Live quote price unavailable"],
        )

    # Determine daily ATR (prefer daily ATR; approximate from 1H ATR * sqrt(6.5) if daily missing)
    daily_atr = technical.atr_daily
    if daily_atr is None and technical.atr_1h is not None and technical.atr_1h > 0:
        daily_atr = round(float(technical.atr_1h * math.sqrt(6.5)), 4)

    hist_5d_p75, vol_regime = _historical_5d_move_stats(daily_df)

    # Expected 2-5 day movement envelope:
    # Square-root-of-time ATR(14) scaling, boosted when 60d historical 75th-percentile 5d range is wider
    # (never shrunk by a tight VCP consolidation coil right before breakout).
    atr_5d = (daily_atr * math.sqrt(cfg.holding_days_max)) if (daily_atr and daily_atr > 0) else None
    if atr_5d is not None and hist_5d_p75 is not None:
        expected_5d = round(0.70 * atr_5d + 0.30 * max(atr_5d, hist_5d_p75), 4)
    elif atr_5d is not None:
        expected_5d = round(atr_5d, 4)
    elif hist_5d_p75 is not None:
        expected_5d = round(hist_5d_p75, 4)
    else:
        expected_5d = None

    # Stop loss (reuse structural support/resistance + ATR guard; never invent synthetic stop if neither exists)
    stop_loss: Optional[float] = None
    if direction == 1:
        candidates = []
        if technical.support_level is not None and 0 < technical.support_level < realistic_entry:
            candidates.append(technical.support_level * 0.9975)
        if daily_atr is not None and daily_atr > 0:
            candidates.append(realistic_entry - 1.25 * daily_atr)
        if candidates:
            # Tighter of structure or 1.25x daily ATR, floored at 0.75% distance
            stop_loss = min(max(candidates), realistic_entry * 0.9925)
    else:
        candidates = []
        if technical.resistance_level is not None and technical.resistance_level > realistic_entry:
            candidates.append(technical.resistance_level * 1.0025)
        if daily_atr is not None and daily_atr > 0:
            candidates.append(realistic_entry + 1.25 * daily_atr)
        if candidates:
            stop_loss = max(min(candidates), realistic_entry * 1.0075)

    if stop_loss is not None:
        stop_loss = round(float(stop_loss), 4)

    remaining_downside = round(abs(realistic_entry - stop_loss), 4) if stop_loss is not None else None

    # Movement already completed overnight/pre-market in trade direction (and adverse gap detection)
    already_moved = 0.0
    adverse_gap_pct: Optional[float] = None
    if prev_close is not None and prev_close > 0:
        directional_delta = (realistic_entry - prev_close) * direction
        already_moved = round(max(0.0, directional_delta), 4)
        if directional_delta < 0:
            adverse_gap_pct = round((abs(directional_delta) / prev_close) * 100.0, 2)

    # Distance to next structural resistance/support
    dist_next_res: Optional[float] = None
    if technical.next_resistance_level is not None:
        raw_d = (technical.next_resistance_level - realistic_entry) * direction
        if raw_d > 0:
            dist_next_res = round(float(raw_d), 4)

    # Remaining plausible upside = max(0, expected_5d - already_moved), tempered by next resistance if nearby
    move_consumed: Optional[float] = None
    remaining_upside: Optional[float] = None
    if expected_5d is not None and expected_5d > 0:
        move_consumed = round(already_moved / expected_5d, 4)
        envelope_left = max(0.0, expected_5d - already_moved)
        if dist_next_res is not None:
            # Blend resistance headroom so nearby institutional overhead supply caps realistic upside
            remaining_upside = round(min(envelope_left, dist_next_res * 1.15), 4)
        else:
            remaining_upside = round(envelope_left, 4)

    # Targets
    target_1 = None
    target_2 = None
    if remaining_downside is not None and remaining_downside > 0:
        t1_dist = min(remaining_upside * 0.6, remaining_downside * 1.5) if remaining_upside else remaining_downside * 1.25
        t2_dist = remaining_upside if (remaining_upside and remaining_upside > t1_dist) else remaining_downside * 2.0
        target_1 = round(realistic_entry + direction * max(t1_dist, remaining_downside), 4)
        target_2 = round(realistic_entry + direction * max(t2_dist, remaining_downside * 1.5), 4)

    # Execution friction (per share + in R), incorporating actual quote spread when available
    est_friction_usd: Optional[float] = None
    est_friction_r: Optional[float] = None
    if stop_loss is not None and remaining_downside and remaining_downside > 0:
        fb = f_eng.calculate_round_trip_friction(
            symbol=symbol,
            entry=realistic_entry,
            stop=stop_loss,
            shares=100.0,
            atr=daily_atr,
            held_overnight=True,
        )
        per_share_fric = fb.total_dollar_friction / 100.0
        if quote.spread_pct is not None and quote.spread_pct > 0:
            per_share_fric = max(per_share_fric, realistic_entry * (quote.spread_pct / 100.0))
        est_friction_usd = round(per_share_fric, 4)
        est_friction_r = round(per_share_fric / remaining_downside, 4)

    # Net Risk/Reward to remaining upside
    rr_ratio: Optional[float] = None
    if remaining_upside is not None and remaining_downside is not None and remaining_downside > 0:
        net_upside = max(0.0, remaining_upside - (est_friction_usd or 0.0))
        rr_ratio = round(net_upside / remaining_downside, 3)

    # Move status classification
    rejections: List[str] = []
    is_late_chase = False
    is_exhausted = False
    if move_consumed is None:
        move_status = MoveStatus.UNAVAILABLE
    elif move_consumed >= cfg.max_move_consumed_ratio:
        move_status = MoveStatus.EXHAUSTED
        is_late_chase = True
        is_exhausted = True
        rejections.append(
            f"LATE_CHASE / MOVE_EXHAUSTED: {move_consumed * 100.0:.1f}% of expected 5-day move "
            f"(${already_moved:.2f} / ${expected_5d:.2f}) already consumed overnight/pre-market"
        )
    elif move_consumed >= 0.42:
        move_status = MoveStatus.LATE
        is_late_chase = True
    elif move_consumed >= 0.18:
        move_status = MoveStatus.DEVELOPING
    else:
        move_status = MoveStatus.EARLY

    if adverse_gap_pct is not None and adverse_gap_pct >= 3.0:
        rejections.append(
            f"ADVERSE_GAP_AGAINST_DIRECTION: Price moved {adverse_gap_pct:.2f}% opposite to trade direction"
        )

    if rr_ratio is not None and rr_ratio < cfg.min_remaining_rr:
        rejections.append(
            f"INSUFFICIENT_REMAINING_RR: Net R:R {rr_ratio:.2f}x below minimum {cfg.min_remaining_rr:.2f}x"
        )
        if move_status in (MoveStatus.LATE, MoveStatus.DEVELOPING):
            is_late_chase = True

    if remaining_downside is not None and realistic_entry > 0:
        stop_pct = (remaining_downside / realistic_entry) * 100.0
        if stop_pct > 6.5:
            rejections.append(f"EXCESSIVE_STOP_RISK: Stop distance {stop_pct:.2f}% exceeds 6.5% swing cap")

    # Evaluate configurable $5 / $7.50 / $10 per-share feasibility realistically
    feasibility: Dict[float, DollarTargetFeasibility] = {}
    for tgt in cfg.targets_usd:
        req_pct = round((tgt / realistic_entry) * 100.0, 2) if realistic_entry > 0 else None
        atr_mult = round(tgt / expected_5d, 2) if (expected_5d and expected_5d > 0) else None
        blocked_res = bool(dist_next_res is not None and dist_next_res < tgt * 0.85)
        within_remaining = bool(remaining_upside is not None and remaining_upside >= tgt)
        realistic_pct = bool(req_pct is not None and req_pct <= 22.0)  # e.g., $10 on a $30 stock = 33% in 5d is unrealistic
        within_atr = bool(atr_mult is not None and atr_mult <= cfg.max_atr_multiple_5d)
        avail = within_remaining and within_atr and realistic_pct and not blocked_res and not is_exhausted

        if is_exhausted:
            note = "Unavailable (move already exhausted)"
        elif not realistic_pct:
            note = f"Unrealistic % move ({req_pct:.1f}% required on ${realistic_entry:.2f} stock)"
        elif blocked_res:
            note = f"Overhead resistance at +${dist_next_res:.2f} blocks ${tgt:.2f} objective"
        elif not within_remaining:
            rem_s = f"${remaining_upside:.2f}" if remaining_upside is not None else "N/A"
            note = f"Remaining upside {rem_s} < ${tgt:.2f}"
        elif not within_atr:
            note = f"Requires {atr_mult:.2f}x 5d ATR envelope (max {cfg.max_atr_multiple_5d:.1f}x)"
        else:
            note = f"Available ({req_pct:.1f}% move, {atr_mult:.2f}x 5d envelope)"

        feasibility[float(tgt)] = DollarTargetFeasibility(
            target_usd=float(tgt),
            available=avail,
            required_pct_move=req_pct,
            atr_multiple_5d=atr_mult,
            blocked_by_resistance=blocked_res,
            note=note,
        )

    # Optional hard dollar-target gate (disabled by default per A3: score/label without hard-rejecting solely on dollar target)
    if cfg.hard_reject_below_dollar_target:
        min_f = feasibility.get(float(cfg.hard_reject_min_dollar_target))
        if min_f is not None and not min_f.available:
            rejections.append(f"INSUFFICIENT_DOLLAR_OBJECTIVE: ${cfg.hard_reject_min_dollar_target:.2f} target unavailable ({min_f.note})")

    return RemainingMoveAssessment(
        symbol=symbol.upper(),
        direction=direction,
        realistic_entry=round(realistic_entry, 4),
        stop_loss=stop_loss,
        target_1=target_1,
        target_2=target_2,
        expected_5d_move_usd=expected_5d,
        already_moved_usd=already_moved,
        move_consumed_ratio=move_consumed,
        remaining_upside_usd=remaining_upside,
        remaining_downside_usd=remaining_downside,
        distance_to_next_resistance_usd=dist_next_res,
        risk_reward_ratio=rr_ratio,
        estimated_friction_usd=est_friction_usd,
        estimated_friction_r=est_friction_r,
        volatility_regime=vol_regime,
        holding_period_days=f"{cfg.holding_days_min}-{cfg.holding_days_max} trading days",
        move_status=move_status,
        dollar_feasibility=feasibility,
        is_late_chase=is_late_chase,
        is_exhausted=is_exhausted,
        rejection_reasons=rejections,
    )
