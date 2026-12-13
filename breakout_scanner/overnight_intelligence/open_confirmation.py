"""
Market-Open Confirmation Engine (Section 8).
Pre-market momentum NEVER automatically becomes a confirmed entry.
After regular US trading starts (09:30 ET), evaluates opening price vs pre-market range,
opening volume, actual spread/liquidity, opening-range breakout (ORB), VWAP alignment,
existing VCP breakout confirmation, retest quality, and broad market/sector conditions.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import List, Optional
import pandas as pd

from .config import LiquidityLimitsConfig
from .models import (
    DataStatus,
    ExtendedHoursQuote,
    MarketContextSnapshot,
    MoveStatus,
    OpenConfirmationOutcome,
    OpenConfirmationResult,
    RemainingMoveAssessment,
    TechnicalContext,
)


def evaluate_market_open_confirmation(
    symbol: str,
    direction: int,
    premarket_quote: ExtendedHoursQuote,
    open_quote: ExtendedHoursQuote,
    technical: TechnicalContext,
    remaining_move: RemainingMoveAssessment,
    market_context: MarketContextSnapshot,
    opening_bars_df: Optional[pd.DataFrame] = None,
    avg_first_15m_volume: Optional[float] = None,
    liquidity_cfg: Optional[LiquidityLimitsConfig] = None,
    now_utc: Optional[datetime] = None,
) -> OpenConfirmationResult:
    """
    Determines whether a pre-market opportunity holds up after the regular opening bell.
    Returns one of the 6 explicit outcomes:
      CONFIRMED BUY | CONFIRMED SELL | WAIT FOR RETEST | WAIT FOR CONFIRMATION | MOVE EXHAUSTED | REJECTED
    """
    now = now_utc or datetime.now(timezone.utc)
    liq = liquidity_cfg or LiquidityLimitsConfig()
    reasons: List[str] = []

    # 1. Exhaustion guard
    if remaining_move.is_exhausted or remaining_move.move_status == MoveStatus.EXHAUSTED:
        reasons.append("Move already exhausted before/at open")
        return OpenConfirmationResult(
            symbol=symbol.upper(),
            outcome=OpenConfirmationOutcome.MOVE_EXHAUSTED,
            evaluated_at_utc=now,
            open_price=open_quote.effective_price,
            vs_premarket_range="UNAVAILABLE",
            opening_volume_ratio=None,
            spread_pct=open_quote.spread_pct,
            spread_ok=None,
            orb_status="UNAVAILABLE",
            vwap_aligned=None,
            vcp_confirmed=technical.setup_label in ("Breakout", "Retest"),
            retest_quality="NONE",
            continuation_vs_reversal="UNAVAILABLE",
            reasons=reasons,
        )

    # Opening price & first-bars context
    open_px = None
    last_bar_close = None
    orb_high = technical.opening_range_high
    orb_low = technical.opening_range_low
    opening_vol = None

    if opening_bars_df is not None and not opening_bars_df.empty:
        open_px = float(opening_bars_df["Open"].iloc[0])
        last_bar_close = float(opening_bars_df["Close"].iloc[-1])
        first_3 = opening_bars_df.head(3)
        orb_high = float(first_3["High"].max())
        orb_low = float(first_3["Low"].min())
        opening_vol = float(first_3["Volume"].sum())
    else:
        open_px = open_quote.last_price
        last_bar_close = open_quote.last_price

    if open_px is None or open_px <= 0:
        reasons.append("Regular-session opening price unavailable")
        return OpenConfirmationResult(
            symbol=symbol.upper(),
            outcome=OpenConfirmationOutcome.WAIT_FOR_CONFIRMATION,
            evaluated_at_utc=now,
            open_price=None,
            vs_premarket_range="UNAVAILABLE",
            opening_volume_ratio=None,
            spread_pct=open_quote.spread_pct,
            spread_ok=None,
            orb_status="UNAVAILABLE",
            vwap_aligned=None,
            vcp_confirmed=False,
            retest_quality="NONE",
            continuation_vs_reversal="UNAVAILABLE",
            reasons=reasons,
        )

    # 2. Opening price vs pre-market range
    pm_h = premarket_quote.premarket_high
    pm_l = premarket_quote.premarket_low
    if pm_h is not None and pm_l is not None and pm_h >= pm_l > 0:
        if open_px > pm_h:
            vs_pm = "ABOVE_PM_HIGH"
        elif open_px < pm_l:
            vs_pm = "BELOW_PM_LOW"
        else:
            vs_pm = "INSIDE_PM_RANGE"
    else:
        vs_pm = "UNAVAILABLE"

    # 3. Spread & actual liquidity check (zero fabrication)
    spread_pct = open_quote.spread_pct
    if spread_pct is None:
        spread_ok = False if liq.require_live_quotes_for_confirmed else None
        reasons.append("Actual L1 bid/ask spread unavailable at open")
    else:
        spread_ok = spread_pct <= liq.max_spread_pct
        if not spread_ok:
            reasons.append(f"Opening spread {spread_pct:.2f}% exceeds max {liq.max_spread_pct:.2f}%")

    # 4. Opening volume ratio
    vol_ratio = None
    if opening_vol is not None and avg_first_15m_volume is not None and avg_first_15m_volume > 0:
        vol_ratio = round(opening_vol / avg_first_15m_volume, 2)
    elif open_quote.premarket_rvol is not None:
        vol_ratio = open_quote.premarket_rvol

    # 5. Opening-range breakout (ORB) & continuation vs reversal
    curr_px = last_bar_close or open_px
    if orb_high is not None and orb_low is not None and orb_high > orb_low:
        if curr_px >= orb_high * 0.999:
            orb_status = "BREAKOUT"
        elif curr_px <= orb_low * 1.001:
            orb_status = "BREAKDOWN"
        else:
            orb_status = "INSIDE"
    else:
        orb_status = "UNAVAILABLE"

    trigger = technical.breakout_trigger
    if direction == 1:
        is_reversal = (
            (curr_px < open_px * 0.992)
            or (pm_l is not None and curr_px < pm_l)
            or (trigger is not None and open_px > trigger and curr_px < trigger * 0.995)
        )
        is_continuation = (
            (curr_px >= open_px)
            and (orb_status in ("BREAKOUT", "UNAVAILABLE"))
            and (trigger is None or curr_px >= trigger * 0.999)
        )
    else:
        is_reversal = (
            (curr_px > open_px * 1.008)
            or (pm_h is not None and curr_px > pm_h)
            or (trigger is not None and open_px < trigger and curr_px > trigger * 1.005)
        )
        is_continuation = (
            (curr_px <= open_px)
            and (orb_status in ("BREAKDOWN", "UNAVAILABLE"))
            and (trigger is None or curr_px <= trigger * 1.001)
        )

    cont_rev = "REVERSAL" if is_reversal else ("CONTINUATION" if is_continuation else "CHOP")

    # 6. VWAP alignment (strictly when real intraday VWAP is available)
    vwap_aligned: Optional[bool] = None
    if technical.vwap_status == DataStatus.AVAILABLE and technical.intraday_vwap is not None:
        vwap_aligned = (curr_px >= technical.intraday_vwap) if direction == 1 else (curr_px <= technical.intraday_vwap)
        if not vwap_aligned:
            reasons.append(f"Price ${curr_px:.2f} misaligned with intraday VWAP ${technical.intraday_vwap:.2f}")

    # 7. Retest quality check (pullback holding within 0.8% of breakout trigger)
    retest_quality = "NONE"
    if trigger is not None and trigger > 0:
        dist_pct = abs(curr_px - trigger) / trigger * 100.0
        holding_side = (curr_px >= trigger * 0.996) if direction == 1 else (curr_px <= trigger * 1.004)
        if dist_pct <= 0.8 and holding_side:
            retest_quality = "STRONG"
        elif dist_pct <= 1.5 and holding_side:
            retest_quality = "DEVELOPING"

    vcp_confirmed = technical.setup_label in ("Breakout", "Retest", "VCP")

    # 8. Market downside risk gate for LONG
    if direction == 1 and market_context.downside_risk_flag:
        reasons.append("Broad US market downside risk active (RISK_OFF); long entry blocked")
        return OpenConfirmationResult(
            symbol=symbol.upper(),
            outcome=OpenConfirmationOutcome.REJECTED,
            evaluated_at_utc=now,
            open_price=round(open_px, 4),
            vs_premarket_range=vs_pm,
            opening_volume_ratio=vol_ratio,
            spread_pct=spread_pct,
            spread_ok=spread_ok,
            orb_status=orb_status,
            vwap_aligned=vwap_aligned,
            vcp_confirmed=vcp_confirmed,
            retest_quality=retest_quality,
            continuation_vs_reversal=cont_rev,
            reasons=reasons,
        )

    # 9. Final decision logic
    if cont_rev == "REVERSAL":
        reasons.append("Post-open price reversed below opening/pre-market support (opening-bell fade risk)")
        outcome = OpenConfirmationOutcome.REJECTED
    elif spread_ok is False:
        outcome = OpenConfirmationOutcome.WAIT_FOR_CONFIRMATION if spread_pct is None else OpenConfirmationOutcome.REJECTED
    elif retest_quality == "STRONG" and cont_rev != "CONTINUATION":
        reasons.append("Holding breakout pivot cleanly; wait for controlled retest confirmation")
        outcome = OpenConfirmationOutcome.WAIT_FOR_RETEST
    elif (
        cont_rev == "CONTINUATION"
        and (vwap_aligned is not False)
        and vcp_confirmed
        and (vol_ratio is None or vol_ratio >= 1.0)
        and not remaining_move.is_late_chase
    ):
        reasons.append("Regular-session open confirmed continuation with valid spread & VCP structure")
        outcome = OpenConfirmationOutcome.CONFIRMED_BUY if direction == 1 else OpenConfirmationOutcome.CONFIRMED_SELL
    elif remaining_move.is_late_chase:
        reasons.append("Extended at open; wait for pullback/retest to breakout trigger")
        outcome = OpenConfirmationOutcome.WAIT_FOR_RETEST
    else:
        reasons.append("Opening range not yet resolved; wait for confirmation")
        outcome = OpenConfirmationOutcome.WAIT_FOR_CONFIRMATION

    return OpenConfirmationResult(
        symbol=symbol.upper(),
        outcome=outcome,
        evaluated_at_utc=now,
        open_price=round(open_px, 4),
        vs_premarket_range=vs_pm,
        opening_volume_ratio=vol_ratio,
        spread_pct=spread_pct,
        spread_ok=spread_ok,
        orb_status=orb_status,
        vwap_aligned=vwap_aligned,
        vcp_confirmed=vcp_confirmed,
        retest_quality=retest_quality,
        continuation_vs_reversal=cont_rev,
        reasons=reasons,
    )
