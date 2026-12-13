"""
Dedicated Telegram Formatters for Pre-Market Swing Opportunities & Early Trigger Alerts (Section 11).
Strictly HTML-escaped, dual America/New_York + Asia/Singapore timestamps, explicit
Unavailable labels when live data is missing (zero fabricated values), and
100% independent of existing format_scan_report_html().
"""

from __future__ import annotations

from datetime import datetime, timezone
import html
from typing import List, Optional

from .models import (
    DataStatus,
    OpenConfirmationResult,
    PreMarketOpportunity,
    PreTriggerAlertState,
)
from .providers.base import USMarketClock


def _fmt_usd(val: Optional[float]) -> str:
    if val is None:
        return "Unavailable"
    return f"${val:,.2f}"


def _fmt_pct(val: Optional[float], signed: bool = False) -> str:
    if val is None:
        return "Unavailable"
    return f"{val:+.2f}%" if signed else f"{val:.2f}%"


def format_approaching_trigger_alert_html(
    opp: PreMarketOpportunity,
    clock: Optional[USMarketClock] = None,
) -> str:
    """Compact early-warning Telegram alert BEFORE the stock crosses its breakout trigger."""
    clk = clock or USMarketClock()
    ts_str = clk.format_dual_timestamp(opp.generated_at_utc or datetime.now(timezone.utc))
    sym = html.escape(opp.symbol)
    dir_lbl = html.escape(opp.direction_label)
    px_s = _fmt_usd(opp.quote.effective_price)
    trig_s = _fmt_usd(opp.technical.breakout_trigger)
    dist_s = _fmt_pct(opp.technical.distance_to_trigger_pct)

    rem_usd = _fmt_usd(opp.remaining_move.remaining_upside_usd)
    feas_5 = opp.remaining_move.dollar_feasibility.get(5.0)
    feas_10 = opp.remaining_move.dollar_feasibility.get(10.0)
    if feas_10 and feas_10.available:
        rem_tag = f"$5-$10 candidate (est. {rem_usd} left)"
    elif feas_5 and feas_5.available:
        rem_tag = f"$5+ candidate (est. {rem_usd} left)"
    else:
        rem_tag = f"Below $5 envelope (est. {rem_usd} left)"

    if opp.news.top_catalyst is not None:
        cat = opp.news.top_catalyst
        news_s = html.escape(f"{cat.category.value} [{cat.epistemic_status.value}]: {cat.what_happened[:100]} ({cat.article.source})")
    else:
        news_s = "No material news catalyst found"

    if opp.quote.premarket_volume is not None:
        vol_s = f"{int(opp.quote.premarket_volume):,} PM vol"
        if opp.quote.premarket_rvol is not None:
            vol_s += f" ({opp.quote.premarket_rvol:.2f}x RVOL)"
    elif opp.quote.volume_status == DataStatus.UNAVAILABLE:
        vol_s = "Unavailable (extended-hours volume missing)"
    else:
        vol_s = f"{int(opp.quote.regular_volume or 0):,} reg vol"

    lines = [
        f"⚡ <b>PRE-MARKET EARLY ALERT — {sym}</b>",
        f"<i>{html.escape(opp.alert_state.value)} · {dir_lbl}</i>",
        f"<i>{html.escape(ts_str)}</i>",
        "━━━━━━━━━━━━━━━━━━━━",
        f"• <b>Current Price:</b> <code>{px_s}</code> | <b>Trigger:</b> <code>{trig_s}</code>",
        f"• <b>Trigger Distance:</b> <code>{dist_s}</code> | <b>Gap:</b> <code>{_fmt_pct(opp.quote.gap_pct, signed=True)}</code>",
        f"• <b>Remaining Potential:</b> <code>{html.escape(rem_tag)}</code>",
        f"• <b>Expected Holding:</b> <code>{html.escape(opp.remaining_move.holding_period_days)}</code>",
        f"• <b>Volume:</b> <code>{html.escape(vol_s)}</code>",
        f"• <b>Setup:</b> <code>{html.escape(opp.technical.setup_label)}</code> | <b>Score:</b> <code>{opp.score.total_score:.1f}/100 ({opp.score.confidence_label})</code>",
        f"• <b>News:</b> {news_s}",
        f"• <b>Move Status:</b> <code>{html.escape(opp.remaining_move.move_status.value)}</code> | <b>Decision:</b> <code>{html.escape(opp.decision)}</code>",
        "<i>Early watch only — requires regular-session open confirmation before entry.</i>",
    ]
    return "\n".join(lines)


def format_premarket_opportunity_report_html(
    opp: PreMarketOpportunity,
    clock: Optional[USMarketClock] = None,
) -> str:
    """Full Section 11 PRE-MARKET SWING OPPORTUNITY Telegram card."""
    clk = clock or USMarketClock()
    ts_str = clk.format_dual_timestamp(opp.generated_at_utc or datetime.now(timezone.utc))
    sym = html.escape(opp.symbol)
    rm = opp.remaining_move

    if opp.news.top_catalyst is not None:
        tc = opp.news.top_catalyst
        pub_s = clk.format_dual_timestamp(tc.published_at_utc)
        news_line = html.escape(
            f"{tc.what_happened} [{tc.article.source} · {pub_s} · {tc.epistemic_status.value}]"
        )
    else:
        news_line = "No recent material catalyst (data status: " + html.escape(opp.news.status.value) + ")"

    if opp.quote.premarket_volume is not None:
        vol_line = f"{int(opp.quote.premarket_volume):,} pre-market"
        if opp.quote.premarket_rvol is not None:
            vol_line += f" ({opp.quote.premarket_rvol:.2f}x baseline)"
    else:
        vol_line = f"Unavailable ({opp.quote.feed_scope})"

    spread_line = _fmt_pct(opp.quote.spread_pct) if opp.quote.spread_pct is not None else "Unavailable (no L1 book)"
    rr_line = f"{rm.risk_reward_ratio:.2f}R" if rm.risk_reward_ratio is not None else "Unavailable"

    dollar_lines = []
    for tgt in sorted(rm.dollar_feasibility.keys()):
        f = rm.dollar_feasibility[tgt]
        status_txt = "Available" if f.available else "Unavailable"
        dollar_lines.append(f"  - <b>${tgt:g} movement:</b> <code>{status_txt}</code> ({html.escape(f.note)})")

    comp_bits = [f"{k}={v:.1f}" for k, v in opp.score.components.items()]
    pen_bits = [f"{k}={v:.1f}" for k, v in opp.score.penalties.items()]
    score_detail = ", ".join(comp_bits + pen_bits)

    lines = [
        "🌅 <b>PRE-MARKET SWING OPPORTUNITY</b>",
        f"<i>{html.escape(ts_str)}</i>",
        "━━━━━━━━━━━━━━━━━━━━",
        f"<b>Symbol:</b> <code>{sym}</code>",
        f"<b>Direction:</b> <code>{html.escape(opp.direction_label)}</code>",
        "",
        f"<b>Previous Close:</b> <code>{_fmt_usd(opp.quote.prev_close)}</code>",
        f"<b>Pre-Market Price:</b> <code>{_fmt_usd(opp.quote.effective_price)}</code>",
        f"<b>Gap:</b> <code>{_fmt_pct(opp.quote.gap_pct, signed=True)}</code>",
        "",
        f"<b>Breakout Trigger:</b> <code>{_fmt_usd(opp.technical.breakout_trigger)}</code>",
        f"<b>Distance to Trigger:</b> <code>{_fmt_pct(opp.technical.distance_to_trigger_pct)}</code>",
        "",
        f"<b>News Catalyst:</b> {news_line}",
        f"<b>Technical Setup:</b> <code>{html.escape(opp.technical.setup_label)}</code> (Existing Score: <code>{opp.technical.existing_composite_score}</code>)",
        f"<b>Volume:</b> <code>{html.escape(vol_line)}</code> | <b>Spread:</b> <code>{html.escape(spread_line)}</code>",
        f"<b>Attribution:</b> <code>{html.escape(opp.move_attribution)}</code> | <b>Market:</b> <code>{html.escape(opp.market_context.broad_regime)}</code>",
        "",
        f"<b>Potential Entry:</b> <code>{_fmt_usd(rm.realistic_entry)}</code>",
        f"<b>Stop Loss:</b> <code>{_fmt_usd(rm.stop_loss)}</code>",
        f"<b>Target 1:</b> <code>{_fmt_usd(rm.target_1)}</code> | <b>Target 2:</b> <code>{_fmt_usd(rm.target_2)}</code>",
        "",
        "<b>Remaining Potential:</b>",
        *dollar_lines,
        "",
        f"<b>Expected Holding Period:</b> <code>{html.escape(rm.holding_period_days)}</code>",
        f"<b>Risk/Reward:</b> <code>{rr_line}</code>",
        f"<b>Move Status:</b> <code>{html.escape(rm.move_status.value)}</code>",
        f"<b>Decision:</b> <code>{html.escape(opp.decision)}</code> (State: <code>{html.escape(opp.alert_state.value)}</code>)",
        f"<b>Confidence:</b> <code>{opp.score.total_score:.1f}/100 ({opp.score.confidence_label})</code>",
        f"<i>Components: {html.escape(score_detail)}</i>",
        f"<b>Reasoning:</b> {html.escape(opp.reasoning)}",
        "<i>Heuristic score (not OOS-calibrated probability). Requires market-open confirmation.</i>",
    ]
    return "\n".join(lines)


def format_open_confirmation_html(
    res: OpenConfirmationResult,
    clock: Optional[USMarketClock] = None,
) -> str:
    clk = clock or USMarketClock()
    ts_str = clk.format_dual_timestamp(res.evaluated_at_utc)
    sym = html.escape(res.symbol)
    reasons_s = "; ".join(res.reasons) if res.reasons else "No additional notes"
    lines = [
        f"🔔 <b>MARKET-OPEN CONFIRMATION — {sym}</b>",
        f"<i>{html.escape(ts_str)}</i>",
        "━━━━━━━━━━━━━━━━━━━━",
        f"• <b>Outcome:</b> <code>{html.escape(res.outcome.value)}</code>",
        f"• <b>Open Price:</b> <code>{_fmt_usd(res.open_price)}</code> | <b>vs PM Range:</b> <code>{html.escape(res.vs_premarket_range)}</code>",
        f"• <b>ORB:</b> <code>{html.escape(res.orb_status)}</code> | <b>Flow:</b> <code>{html.escape(res.continuation_vs_reversal)}</code>",
        f"• <b>Spread:</b> <code>{_fmt_pct(res.spread_pct)}</code> | <b>VWAP Aligned:</b> <code>{res.vwap_aligned}</code> | <b>Retest:</b> <code>{html.escape(res.retest_quality)}</code>",
        f"• <b>Notes:</b> {html.escape(reasons_s)}",
    ]
    return "\n".join(lines)
