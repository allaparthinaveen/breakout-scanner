"""Pre-registered v2 implied-move calculators (Method A & Method B — pure functions).

Design rules (P2.3-PREP):
- Method A ``iv_event_extraction``:
    event_var = IV_post^2 * T_post - IV_base^2 * (T_post - 1/252)
    implied_event_move = sqrt(event_var) * sqrt(2/pi)
    REJECT if no pre-event expiry exists, IV is missing/non-positive, IV >= 300% (3.0),
    T_post <= 0, or event_var < 0 (never clamp negative variance silently).
- Method B ``horizon_matched_price``:
    implied = (call_mid + put_mid) / spot
    comparator = median over the last 8 prior reports of the absolute return from
    the entry-session close to the close of the last session on or before
    (entry_date + DTE of chosen contract). REJECT if fewer than 8 prior reports exist.
- Fire rule: ``implied <= max_ratio * comparator``.
    ``max_ratio`` has NO default in code — callers MUST supply the frozen registry
    constant (0.8 carried, never fitted or defaulted in code).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, timedelta
from enum import Enum
from typing import Mapping, Sequence

from options.core.data_quality import check_earnings_event
from options.core.market_calendar import h1a_schedule
from options.core.stats import percentile
from options.core.types import EarningsEvent

TRADING_DAYS_PER_YEAR: float = 252.0
MAX_SANE_IV: float = 3.0  # 300% annualized IV in decimal
MIN_PRIOR_REPORTS_METHOD_B: int = 8


class ImpliedMoveRejection(str, Enum):
    MISSING_PRE_EVENT_EXPIRY = "missing_pre_event_expiry"
    MISSING_OR_INVALID_IV = "missing_or_invalid_iv"
    IV_EXCEEDS_300PCT = "iv_exceeds_300pct"
    INVALID_TIME_TO_EXPIRY = "invalid_time_to_expiry"
    NEGATIVE_EVENT_VARIANCE = "negative_event_variance"
    MISSING_STRADDLE_OR_SPOT = "missing_straddle_or_spot"
    INSUFFICIENT_PRIOR_REPORTS = "insufficient_prior_reports"
    NON_POSITIVE_COMPARATOR = "non_positive_comparator"


@dataclass(frozen=True)
class ImpliedMoveEvaluation:
    """Outcome of a Method A or Method B implied-move and fire-rule evaluation."""

    method: str
    accepted: bool
    should_fire: bool
    implied_move: float | None = None
    comparator: float | None = None
    event_variance: float | None = None
    ratio: float | None = None
    rejection_reason: ImpliedMoveRejection | None = None
    note: str = ""


def should_fire_implied_move(
    implied: float,
    comparator: float,
    *,
    max_ratio: float,
) -> bool:
    """Apply fire rule ``implied <= max_ratio * comparator`` (no default for max_ratio)."""
    if comparator <= 0.0:
        raise ValueError(f"comparator must be > 0, got {comparator}")
    if max_ratio <= 0.0:
        raise ValueError(f"max_ratio must be > 0, got {max_ratio}")
    return implied <= max_ratio * comparator


def _validate_sane_iv(val: float | None, label: str) -> ImpliedMoveRejection | None:
    if val is None or isinstance(val, bool) or not math.isfinite(val) or val <= 0.0:
        return ImpliedMoveRejection.MISSING_OR_INVALID_IV
    if val >= MAX_SANE_IV:
        return ImpliedMoveRejection.IV_EXCEEDS_300PCT
    return None


def compute_method_a_iv_event_extraction(
    *,
    iv_post: float | None,
    t_post_years: float | None,
    iv_base: float | None,
    has_pre_event_expiry: bool,
    comparator: float | None,
    max_ratio: float,
    trading_days_per_year: float = TRADING_DAYS_PER_YEAR,
) -> ImpliedMoveEvaluation:
    """Method A (iv_event_extraction) per P2.3 spec.

    Rejects explicitly (never silently clamps) when no pre-event expiry exists,
    IV is missing/non-positive/over 300%, T_post <= 0, or event_var < 0.
    """
    method = "iv_event_extraction"

    if not has_pre_event_expiry:
        return ImpliedMoveEvaluation(
            method=method,
            accepted=False,
            should_fire=False,
            rejection_reason=ImpliedMoveRejection.MISSING_PRE_EVENT_EXPIRY,
            note="No pre-event expiry exists to provide IV_base",
        )

    for label, iv_val in (("iv_post", iv_post), ("iv_base", iv_base)):
        err = _validate_sane_iv(iv_val, label)
        if err is not None:
            return ImpliedMoveEvaluation(
                method=method,
                accepted=False,
                should_fire=False,
                rejection_reason=err,
                note=f"Rejected {label}={iv_val!r} ({err.value})",
            )

    if (
        t_post_years is None
        or not math.isfinite(t_post_years)
        or t_post_years <= 0.0
    ):
        return ImpliedMoveEvaluation(
            method=method,
            accepted=False,
            should_fire=False,
            rejection_reason=ImpliedMoveRejection.INVALID_TIME_TO_EXPIRY,
            note=f"Invalid T_post={t_post_years!r}",
        )

    assert iv_post is not None and iv_base is not None
    event_var = (iv_post**2) * t_post_years - (iv_base**2) * (
        t_post_years - (1.0 / trading_days_per_year)
    )
    if event_var < 0.0:
        return ImpliedMoveEvaluation(
            method=method,
            accepted=False,
            should_fire=False,
            event_variance=event_var,
            rejection_reason=ImpliedMoveRejection.NEGATIVE_EVENT_VARIANCE,
            note=f"Negative event_var={event_var:.8f}; rejected rather than clamped silently",
        )

    if comparator is None or not math.isfinite(comparator) or comparator <= 0.0:
        return ImpliedMoveEvaluation(
            method=method,
            accepted=False,
            should_fire=False,
            event_variance=event_var,
            rejection_reason=ImpliedMoveRejection.NON_POSITIVE_COMPARATOR,
            note=f"Invalid comparator={comparator!r}",
        )

    implied_event_move = math.sqrt(event_var) * math.sqrt(2.0 / math.pi)
    fires = should_fire_implied_move(implied_event_move, comparator, max_ratio=max_ratio)
    return ImpliedMoveEvaluation(
        method=method,
        accepted=True,
        should_fire=fires,
        implied_move=implied_event_move,
        comparator=comparator,
        event_variance=event_var,
        ratio=implied_event_move / comparator,
        note="OK",
    )


def compute_horizon_matched_realized_moves(
    prior_events: Sequence[EarningsEvent],
    closes: Mapping[date, float],
    *,
    dte_calendar_days: int,
    before_event_date: date,
) -> list[float]:
    """Compute prior absolute returns from entry-session close to close <= (entry_date + DTE)."""
    if dte_calendar_days <= 0 or not closes:
        return []
    sorted_dates = sorted(closes.keys())

    def _last_on_or_before(target: date) -> date | None:
        cands = [d for d in sorted_dates if d <= target]
        return cands[-1] if cands else None

    moves: list[float] = []
    ordered = sorted(
        (e for e in prior_events if e.earnings_date is not None and e.earnings_date < before_event_date),
        key=lambda e: e.earnings_date or date.min,
    )
    for ev in ordered:
        if check_earnings_event(ev).is_rejected:
            continue
        win = h1a_schedule(ev)
        if win is None:
            continue
        entry_date = win.entry_dt.date()
        end_target = entry_date + timedelta(days=dte_calendar_days)

        d_start = _last_on_or_before(entry_date)
        d_end = _last_on_or_before(end_target)
        if d_start is None or d_end is None or d_end <= d_start:
            continue
        c_start = closes[d_start]
        c_end = closes[d_end]
        if c_start <= 0.0 or c_end <= 0.0:
            continue
        moves.append(abs((c_end - c_start) / c_start))

    return moves


def compute_method_b_horizon_matched_price(
    *,
    call_mid: float | None,
    put_mid: float | None,
    spot: float | None,
    prior_horizon_moves: Sequence[float],
    max_ratio: float,
    required_prior_reports: int = MIN_PRIOR_REPORTS_METHOD_B,
) -> ImpliedMoveEvaluation:
    """Method B (horizon_matched_price) per P2.3 spec.

    Implied = (call_mid + put_mid) / spot.
    Comparator = median over the last 8 prior horizon-matched absolute returns.
    REJECT if fewer than 8 prior reports are available.
    """
    method = "horizon_matched_price"

    if (
        call_mid is None
        or put_mid is None
        or spot is None
        or not math.isfinite(call_mid)
        or not math.isfinite(put_mid)
        or not math.isfinite(spot)
        or call_mid <= 0.0
        or put_mid <= 0.0
        or spot <= 0.0
    ):
        return ImpliedMoveEvaluation(
            method=method,
            accepted=False,
            should_fire=False,
            rejection_reason=ImpliedMoveRejection.MISSING_STRADDLE_OR_SPOT,
            note="Missing or non-positive call_mid, put_mid, or spot",
        )

    valid_prior = [float(m) for m in prior_horizon_moves if math.isfinite(m) and m >= 0.0]
    if len(valid_prior) < required_prior_reports:
        return ImpliedMoveEvaluation(
            method=method,
            accepted=False,
            should_fire=False,
            rejection_reason=ImpliedMoveRejection.INSUFFICIENT_PRIOR_REPORTS,
            note=(
                f"Only {len(valid_prior)} prior horizon-matched reports available; "
                f"requires at least {required_prior_reports}"
            ),
        )

    recent = sorted(valid_prior[-required_prior_reports:])
    comparator = percentile(recent, 0.50)
    if comparator <= 0.0:
        return ImpliedMoveEvaluation(
            method=method,
            accepted=False,
            should_fire=False,
            rejection_reason=ImpliedMoveRejection.NON_POSITIVE_COMPARATOR,
            note=f"Non-positive median horizon-matched move: {comparator}",
        )

    implied = (call_mid + put_mid) / spot
    fires = should_fire_implied_move(implied, comparator, max_ratio=max_ratio)
    return ImpliedMoveEvaluation(
        method=method,
        accepted=True,
        should_fire=fires,
        implied_move=implied,
        comparator=comparator,
        ratio=implied / comparator,
        note="OK",
    )
