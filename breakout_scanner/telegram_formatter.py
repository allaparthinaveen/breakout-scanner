import html
from typing import List, Optional, Any, Dict, Tuple
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
import numpy as np
from .models import Setup, State


_REPORT_DIVIDER = "━━━━━━━━━━━━━━━━━━"


def _fmt_money(val: Optional[float], curr_sym: str) -> str:
    """Format a price with currency prefix without inventing values."""
    if val is None:
        return "N/A"
    return f"{curr_sym}{format_price(val)}"


def _fmt_signed_money(val: float, curr_sym: str) -> str:
    """Format realized P&L with leading sign before currency symbol (e.g. -$150.00)."""
    sign = "+" if val >= 0 else "-"
    return f"{sign}{curr_sym}{abs(val):,.2f}"


def _format_report_time(ts_utc: datetime, market_upper: Optional[str]) -> str:
    if ts_utc.tzinfo is None:
        ts_utc = ts_utc.replace(tzinfo=timezone.utc)

    dt_ist = ts_utc.astimezone(ZoneInfo("Asia/Kolkata"))
    dt_sgt = ts_utc.astimezone(ZoneInfo("Asia/Singapore"))
    ist_str = dt_ist.strftime("%d/%m/%Y %I:%M %p IST")
    sgt_str = dt_sgt.strftime("%I:%M %p SGT")

    if market_upper == "US":
        dt_mkt = ts_utc.astimezone(ZoneInfo("America/New_York"))
        mkt_str = dt_mkt.strftime("%d/%m/%Y %I:%M %p %Z")
        return f"{mkt_str} | {sgt_str} | {dt_ist.strftime('%I:%M %p IST')}"
    if market_upper == "NSE":
        return f"{ist_str} | {sgt_str}"
    if market_upper == "CRYPTO":
        utc_str = ts_utc.strftime("%d/%m/%Y %H:%M UTC")
        return f"{utc_str} | {sgt_str} | {dt_ist.strftime('%I:%M %p IST')}"
    if market_upper in ("TSE", "TOKYO"):
        dt_mkt = ts_utc.astimezone(ZoneInfo("Asia/Tokyo"))
        mkt_str = dt_mkt.strftime("%d/%m/%Y %I:%M %p %Z")
        return f"{mkt_str} | {sgt_str} | {dt_ist.strftime('%I:%M %p IST')}"
    if market_upper in ("HKEX", "HK"):
        dt_mkt = ts_utc.astimezone(ZoneInfo("Asia/Hong_Kong"))
        mkt_str = dt_mkt.strftime("%d/%m/%Y %I:%M %p %Z")
        return f"{mkt_str} | {sgt_str} | {dt_ist.strftime('%I:%M %p IST')}"
    utc_str = ts_utc.strftime("%d/%m/%Y %H:%M UTC")
    return f"{ist_str} | {sgt_str} | {utc_str}"


def _render_section_heading(title_html: str, subtitle: Optional[str] = None) -> str:
    lines = [title_html]
    if subtitle:
        lines.append(f"<i>{html.escape(subtitle)}</i>")
    return "\n".join(lines)


def _render_scan_report_header(
    market_upper: Optional[str],
    timeframe: str,
    time_display: str,
    scanned_count: Optional[int],
    fresh_count: int,
    active_count: int,
    exit_count: int,
    incomplete_banner: Optional[str] = None,
    prov_count: int = 0,
    total_setups: int = 0,
) -> str:
    market_lbl = html.escape(market_upper) if market_upper else "ALL MARKETS"
    tf_lbl = html.escape(str(timeframe)) if timeframe else "1H"
    lines: List[str] = []
    if incomplete_banner:
        lines.append(incomplete_banner)
        lines.append(_REPORT_DIVIDER)

    lines.append("📊 <b>MARKET SCAN REPORT</b>")
    lines.append(f"<b>Market:</b> {market_lbl}  ·  <b>Timeframe:</b> {tf_lbl} Close")
    lines.append(f"<b>Time:</b> <i>{html.escape(time_display)}</i>")
    lines.append("<i>Paper / manual review only — no demonstrated statistical edge</i>")

    summary_parts: List[str] = []
    if scanned_count is not None and scanned_count > 0:
        summary_parts.append(f"Scanned <code>{scanned_count}</code>")
    summary_parts.append(f"Fresh <code>{fresh_count}</code>")
    summary_parts.append(f"Active <code>{active_count}</code>")
    summary_parts.append(f"Exits <code>{exit_count}</code>")
    lines.append("<b>Summary:</b> " + " · ".join(summary_parts))

    if prov_count > 0:
        lines.append(
            f"⚠️ <b>DATA DEGRADED:</b> {prov_count}/{total_setups} symbol(s) evaluated on provisional technicals."
        )

    lines.append(_REPORT_DIVIDER)
    return "\n".join(lines)


def _render_setup_card_body_lines(s: Setup, curr_sym: str) -> List[str]:
    """Render shared setup detail lines (grade, entry, stop, targets, context, warnings)."""
    lines: List[str] = []

    meta_parts: List[str] = []
    if s.composite_grade:
        grade_txt = html.escape(str(s.composite_grade))
        score_txt = f" [{s.composite_score}]" if s.composite_score is not None else ""
        meta_parts.append(f"<i>Grade:</i> <code>{grade_txt}{score_txt}</code>")
    if s.risk_pct is not None:
        meta_parts.append(f"<i>Risk:</i> <code>{s.risk_pct:.2f}%</code>")
    if meta_parts:
        lines.append("  ·  ".join(meta_parts))

    entry_line = f"<b>ENTRY:</b> <code>{_fmt_money(s.entry, curr_sym)}</code>"
    if s.current_price is not None:
        entry_line += f"  ·  <i>Current:</i> <code>{_fmt_money(s.current_price, curr_sym)}</code>"
    lines.append(entry_line)

    is_be = (
        s.stop is not None
        and s.entry is not None
        and ((s.direction == 1 and s.stop >= s.entry) or (s.direction == -1 and s.stop <= s.entry))
    )
    if is_be:
        lines.append(f"<b>STOP LOSS:</b> <code>{_fmt_money(s.stop, curr_sym)}</code> <i>[🔒 BE · Protected]</i>")
    else:
        lines.append(f"<b>STOP LOSS:</b> <code>{_fmt_money(s.stop, curr_sym)}</code>")

    target_parts: List[str] = []
    if s.tp1 is not None:
        target_parts.append(f"TP1 <code>{_fmt_money(s.tp1, curr_sym)}</code>")
    if s.tp2 is not None:
        target_parts.append(f"TP2 <code>{_fmt_money(s.tp2, curr_sym)}</code>")
    tp3 = getattr(s, "tp3", None)
    if tp3 is not None:
        target_parts.append(f"TP3 <code>{_fmt_money(tp3, curr_sym)}</code>")
    if target_parts:
        lines.append("<b>TARGETS:</b> " + "  ·  ".join(target_parts))

    ctx_parts: List[str] = []
    if s.htf_confirmed and getattr(s, "htf_4h_confirmed", False):
        ctx_parts.append("⭐⭐ Multi-TF (1D+4H)")
    elif s.htf_confirmed:
        ctx_parts.append("⭐ 1D")
    elif getattr(s, "htf_4h_confirmed", False):
        ctx_parts.append("⭐ 4H")
    if getattr(s, "rvol", None) is not None:
        ctx_parts.append(f"RVOL <code>{s.rvol:.1f}x</code>")
    if getattr(s, "sector_name", None):
        sec_str = html.escape(str(s.sector_name))
        rs_bits = []
        if getattr(s, "sector_rs_pct", None) is not None:
            rs_bits.append(f"{s.sector_rs_pct:+.1f}%")
        if getattr(s, "rs_trend", None):
            rs_bits.append(html.escape(str(s.rs_trend)))
        if rs_bits:
            sec_str += f" ({' '.join(rs_bits)})"
        ctx_parts.append(sec_str)
    if ctx_parts:
        lines.append("<i>Context:</i> " + " · ".join(ctx_parts))

    if getattr(s, "earnings_unverified", False):
        lines.append("⚠️ <i>EARNINGS UNVERIFIED — check broker calendar</i>")
    if getattr(s, "provisional_data_incomplete", False):
        lines.append("⚠️ <i>PROVISIONAL: DATA INCOMPLETE</i>")

    return lines


def _render_fresh_entry_card(
    s: Setup,
    curr_sym: str,
    fundamentals_snapshot: Optional[Dict[str, Any]] = None,
    include_fundamentals_line: bool = False,
) -> str:
    """Render an indivisible mobile-first card for a Section 2A fresh candidate."""
    sym = html.escape(str(s.symbol))
    action = "Retest" if s.retest_confirmed else "Breakout"
    if s.direction == 1:
        dir_icon, dir_lbl = "🟢", "BUY"
    elif s.direction == -1:
        dir_icon, dir_lbl = "🔴", "SELL"
    else:
        dir_icon, dir_lbl = "•", "WATCH"

    lines = [f"{dir_icon} <b>{sym}</b>  |  <b>{dir_lbl}</b> · {action}"]
    lines.extend(_render_setup_card_body_lines(s, curr_sym))

    if include_fundamentals_line:
        from .fundamentals_lite import format_fundamentals_telegram_line

        lines.append(f"<i>{html.escape(format_fundamentals_telegram_line(fundamentals_snapshot))}</i>")

    if getattr(s, "is_next_session_candidate", False):
        lines.append("<i>Status:</i> 🌅 NEXT-SESSION CANDIDATE (Market closed — manual review)")
    else:
        lines.append("<i>Status:</i> Breakout candidate (manual review)")

    lines.append(_REPORT_DIVIDER)
    return "\n".join(lines)


def _render_rejected_fresh_card(
    s: Setup,
    reason: str,
    curr_sym: str,
    fundamentals_snapshot: Optional[Dict[str, Any]] = None,
    include_fundamentals_line: bool = False,
) -> str:
    """Render an indivisible mobile-first card for a fresh but safeguard-rejected setup."""
    sym = html.escape(str(s.symbol))
    action = "Retest" if s.retest_confirmed else "Breakout"
    if s.direction == 1:
        dir_lbl = "BUY"
    elif s.direction == -1:
        dir_lbl = "SELL"
    else:
        dir_lbl = "WATCH"

    lines = [
        f"⚠️ <b>{sym}</b>  |  <b>{dir_lbl}</b> · {action} <i>(Rejected)</i>",
        f"<i>Reason:</i> {html.escape(str(reason))}",
    ]
    lines.extend(_render_setup_card_body_lines(s, curr_sym))

    if include_fundamentals_line:
        from .fundamentals_lite import format_fundamentals_telegram_line

        lines.append(f"<i>{html.escape(format_fundamentals_telegram_line(fundamentals_snapshot))}</i>")

    if getattr(s, "is_next_session_candidate", False):
        lines.append("<i>Status:</i> ⚠️ Rejected · Next-session candidate (manual review only — do not chase)")
    else:
        lines.append("<i>Status:</i> ⚠️ Rejected — manual review only (do not chase)")

    lines.append(_REPORT_DIVIDER)
    return "\n".join(lines)


def _render_active_trade_card(s: Setup, curr_sym: str, risk_blocked: bool = False) -> str:
    """Render an indivisible mobile-first card for a Section 2B trade in progress."""
    sym = html.escape(str(s.symbol))
    action = "Retest" if s.retest_confirmed else "Breakout"
    if s.direction == 1:
        dir_lbl = "BUY"
    elif s.direction == -1:
        dir_lbl = "SELL"
    else:
        dir_lbl = "WATCH"

    lines = [f"📌 <b>{sym}</b>  |  <b>{dir_lbl}</b> · {action}"]
    lines.append(f"<b>Entry:</b> <code>{_fmt_money(s.entry, curr_sym)}</code>")

    is_be = (
        s.stop is not None
        and s.entry is not None
        and ((s.direction == 1 and s.stop >= s.entry) or (s.direction == -1 and s.stop <= s.entry))
    )
    if is_be:
        lines.append(f"<b>Stop Loss:</b> <code>{_fmt_money(s.stop, curr_sym)}</code> <i>[🔒 BE · Protected]</i>")
    else:
        stop_line = f"<b>Stop Loss:</b> <code>{_fmt_money(s.stop, curr_sym)}</code>"
        if s.risk_pct is not None:
            stop_line += f"  ·  <i>Risk:</i> <code>{s.risk_pct:.2f}%</code>"
        lines.append(stop_line)

    if s.current_price is not None:
        lines.append(f"<b>Current:</b> <code>{_fmt_money(s.current_price, curr_sym)}</code>")

    target_parts: List[str] = []
    if s.tp1 is not None:
        target_parts.append(f"TP1 <code>{_fmt_money(s.tp1, curr_sym)}</code>")
    if s.tp2 is not None:
        target_parts.append(f"TP2 <code>{_fmt_money(s.tp2, curr_sym)}</code>")
    if target_parts:
        lines.append("<b>Targets:</b> " + "  ·  ".join(target_parts))

    pnl_sign = "+" if (s.pnl_pct is not None and s.pnl_pct >= 0) else ""
    pnl_val = f"{pnl_sign}{s.pnl_pct:.2f}%" if s.pnl_pct is not None else ""
    if getattr(s, "requires_confirmation", False):
        status_text = "⏳ Awaiting Confirmation"
    elif risk_blocked:
        status_text = "🛡️ Risk Disqualified — Do Not Enter"
    elif s.is_tp1_reached:
        curr = s.current_price if s.current_price is not None else s.entry
        at_tp1 = False
        if curr is not None and s.tp1 is not None:
            at_tp1 = (curr >= s.tp1) if s.direction == 1 else (curr <= s.tp1)
        if at_tp1:
            status_text = f"TP1 Hit ({pnl_val}) — Do Not Enter" if pnl_val else "TP1 Hit — Do Not Enter"
        else:
            status_text = f"TP1 Reached (Current: {pnl_val}) — Do Not Enter" if pnl_val else "TP1 Reached — Do Not Enter"
    else:
        if s.pnl_pct is not None and s.pnl_pct < 0:
            status_text = f"In Progress ({pnl_val}) — Do Not Chase"
        else:
            status_text = f"Extended ({pnl_val}) — Do Not Chase" if pnl_val else "Extended — Do Not Chase"

    lines.append(f"<i>Status:</i> {html.escape(status_text)}")
    lines.append(_REPORT_DIVIDER)
    return "\n".join(lines)


def _render_exit_event_card(ev: Any, curr_sym: str) -> str:
    """Render an indivisible compact card for a Section 2C exit or management event."""
    sym = html.escape(str(getattr(ev, "symbol", "")))
    ev_type = str(getattr(ev, "event_type", "EXIT"))

    event_meta = {
        "TP1_SCALE": ("💰", "PARTIAL PROFIT"),
        "TP2_EXIT": ("🏆", "FULL EXIT"),
        "STOP_LOSS": ("🛑", "STOP LOSS"),
        "BREAKEVEN_STOP": ("⚖️", "BREAKEVEN"),
        "TIME_EXIT": ("⏱️", "TIME EXIT"),
        "TIME_STOP_10D": ("⏱️", "TIME EXIT"),
        "FAILED_BREAKOUT": ("⚠️", "FAILED BREAKOUT"),
    }
    icon, label = event_meta.get(ev_type, ("⚠️", html.escape(ev_type)))

    entry_raw = getattr(ev, "entry_price", None)
    exit_raw = getattr(ev, "exit_price", None)
    pnl_pct = getattr(ev, "pnl_pct", None)
    realized = getattr(ev, "realized_pnl", None)

    lines = [f"{icon} <b>{sym}</b>  |  <b>{label}</b>"]

    price_parts: List[str] = []
    if entry_raw is not None:
        price_parts.append(f"<b>Entry:</b> <code>{_fmt_money(entry_raw, curr_sym)}</code>")
    if exit_raw is not None:
        price_parts.append(f"<b>Exit:</b> <code>{_fmt_money(exit_raw, curr_sym)}</code>")
    if price_parts:
        lines.append("  ·  ".join(price_parts))

    pnl_bits: List[str] = []
    if pnl_pct is not None:
        sign = "+" if pnl_pct >= 0 else ""
        pnl_bits.append(f"{sign}{pnl_pct:.2f}%")
    if realized is not None:
        pnl_bits.append(f"({_fmt_signed_money(float(realized), curr_sym)})")
    if pnl_bits:
        lines.append(f"<b>P&amp;L:</b> <code>{' '.join(pnl_bits)}</code>")

    lines.append(f"<i>Event:</i> <code>{html.escape(ev_type)}</code>")
    lines.append(_REPORT_DIVIDER)
    return "\n".join(lines)


def _render_scan_report_footer(market_upper: Optional[str], time_display: str) -> str:
    market_lbl = html.escape(market_upper) if market_upper else "ALL MARKETS"
    return "\n".join([
        "📊 <b>SCAN COMPLETED</b>",
        f"<b>Market:</b> {market_lbl}  ·  <i>{html.escape(time_display)}</i>",
    ])


def split_scan_report_html(report_html: str, max_length: int = 4000) -> List[str]:
    """
    Split a long MARKET SCAN REPORT strictly on logical card/section boundaries ('\\n\\n')
    so individual cards are never split across Telegram messages and order is preserved.
    """
    if not report_html:
        return []
    if len(report_html) <= max_length:
        return [report_html]

    blocks = report_html.split("\n\n")
    chunks: List[str] = []
    current: List[str] = []
    curr_len = 0

    for block in blocks:
        added_len = len(block) if not current else (len(block) + 2)
        if curr_len + added_len > max_length and current:
            chunks.append("\n\n".join(current))
            current = [block]
            curr_len = len(block)
        else:
            current.append(block)
            curr_len += added_len

    if current:
        chunks.append("\n\n".join(current))
    return chunks


def format_price(val: Optional[float]) -> str:
    """
    Precision price formatting tailored for stocks and crypto assets.
    """
    if val is None:
        return "N/A"
    if abs(val) >= 100:
        return f"{val:.2f}"
    elif abs(val) >= 1:
        return f"{val:.4f}"
    else:
        return f"{val:.5g}"


def format_setup_telegram_line(s: Setup, is_fresh: bool, risk_blocked: bool = False) -> str:
    """
    Formats a single breakout candidate into a Telegram line for manual review:
    • SYMBOL | DIR [ACTION] | CP | Entry | Stop | Risk | [HTF] | [Status (2B)] | Targets
    """
    sym = html.escape(s.symbol)
    tag = "🔄 RETEST" if s.retest_confirmed else "🚀 BREAKOUT"
    if s.direction == 1:
        dir_arrow = "▲ BUY"
    elif s.direction == -1:
        dir_arrow = "▼ SELL"
    else:
        dir_arrow = "• WATCH"
    dir_str = f"{dir_arrow} [{tag}]"

    cp_val = f"{s.current_price:.5g}" if s.current_price is not None else (f"{s.entry:.5g}" if s.entry is not None else "N/A")
    entry_val = f"{s.entry:.5g}" if s.entry is not None else "N/A"

    # Detect Breakeven / Trailed Stop to avoid confusing inverse stop display
    is_breakeven = False
    if s.stop is not None and s.entry is not None:
        if s.direction == 1 and s.stop >= s.entry:
            is_breakeven = True
        elif s.direction == -1 and s.stop <= s.entry:
            is_breakeven = True

    if is_breakeven:
        stop_val = f"{s.stop:.5g} [🔒 BE]"
        risk_val = "Risk: 0.00% (Protected)"
    else:
        stop_val = f"{s.stop:.5g}" if s.stop is not None else "N/A"
        risk_val = f"Risk: {s.risk_pct:.2f}%" if s.risk_pct is not None else ""

    # Multi-TF HTF Badging
    if s.htf_confirmed and getattr(s, 'htf_4h_confirmed', False):
        htf = "⭐⭐ Multi-TF (1D+4H)"
    elif s.htf_confirmed:
        htf = "⭐ 1D"
    elif getattr(s, 'htf_4h_confirmed', False):
        htf = "⭐ 4H"
    else:
        htf = ""

    targets = f"TP1: {s.tp1:.5g} | TP2: {s.tp2:.5g}" if (s.tp1 is not None and s.tp2 is not None) else ""

    parts = [
        f"• <b>{sym}</b>",
        dir_str,
        f"CP: {cp_val}",
        f"Entry: {entry_val}",
        f"Stop: {stop_val}",
    ]
    if risk_val:
        parts.append(risk_val)
    if htf:
        parts.append(htf)
    if getattr(s, "earnings_unverified", False):
        parts.append("⚠️ EARNINGS UNVERIFIED — check broker calendar")
    if getattr(s, "provisional_data_incomplete", False):
        parts.append("[⚠️ PROVISIONAL: DATA INCOMPLETE]")

    if is_fresh:
        if getattr(s, "is_next_session_candidate", False):
            parts.append("🌅 [NEXT-SESSION CANDIDATE — MANUAL REVIEW]")
        else:
            parts.append("🟢 [BREAKOUT CANDIDATE — MANUAL REVIEW]")

    if not is_fresh:
        pnl_sign = "+" if (s.pnl_pct and s.pnl_pct >= 0) else ""
        pnl_val = f"{pnl_sign}{s.pnl_pct:.2f}%" if s.pnl_pct is not None else ""
        if getattr(s, 'requires_confirmation', False):
            status_badge = "[⏳ AWAITING CONFIRMATION]"
        elif risk_blocked:
            status_badge = "[🛡️ RISK DISQUALIFIED - DO NOT ENTER]"
        elif s.is_tp1_reached:
            # Check if currently at/beyond TP1 or if it was reached earlier and pulled back
            curr = s.current_price if s.current_price is not None else s.entry
            at_tp1 = False
            if curr is not None and s.tp1 is not None:
                at_tp1 = (curr >= s.tp1) if s.direction == 1 else (curr <= s.tp1)
            if at_tp1:
                status_badge = f"[TP1 HIT: {pnl_val} - DO NOT ENTER]" if pnl_val else "[TP1 HIT - DO NOT ENTER]"
            else:
                status_badge = f"[TP1 REACHED (Current: {pnl_val}) - DO NOT ENTER]" if pnl_val else "[TP1 REACHED - DO NOT ENTER]"
        else:
            if s.pnl_pct is not None and s.pnl_pct < 0:
                status_badge = f"[IN PROGRESS: {pnl_val} - DO NOT CHASE]"
            else:
                status_badge = f"[EXTENDED: {pnl_val} - DO NOT CHASE]" if pnl_val else "[EXTENDED - DO NOT CHASE]"
        parts.append(status_badge)

    if targets:
        parts.append(targets)

    return " | ".join(parts)


def format_scan_report_html(
    setups: List[Setup],
    market: Optional[str] = None,
    timestamp: Optional[datetime] = None,
    timeframe: str = "1H",
    slate: Optional[Any] = None,
    exit_events: Optional[List[Any]] = None,
    scan_stats: Optional[Any] = None,
    open_positions: Optional[List[Any]] = None,
    allow_shorts: bool = True,
    fundamentals_by_symbol: Optional[Dict[str, Dict[str, Any]]] = None,
) -> str:
    """
    Full multi-symbol MARKET SCAN REPORT formatted for mobile Telegram (HTML).
    Preserves all existing filtering, sorting, grouping, and event semantics:
    - Section 2A: Fresh actionable entries (risk-approved & confirmed)
    - Section 2B: Trades in progress (persisted open positions / legacy fallback)
    - Section 2C: Exits & management events
    Each header, section heading, card, and footer is separated by '\\n\\n' so
    Telegram chunking splits cleanly on card boundaries without breaking cards.
    """
    market_upper = market.upper() if market and market.upper() not in ("DEFAULT", "NONE") else None
    curr_sym = "₹" if market_upper == "NSE" else "$"

    ts_utc = timestamp or datetime.now(timezone.utc)
    time_display = _format_report_time(ts_utc, market_upper)

    incomplete_banner = None
    scanned_count: Optional[int] = None
    if scan_stats:
        tot = scan_stats.get("total", 0)
        wd = scan_stats.get("with_data", 0)
        if tot > 0:
            scanned_count = int(tot)
        failed_list = scan_stats.get("failed_symbols", [])
        min_pct = scan_stats.get("min_scan_completeness_pct", 90.0)
        aborted = scan_stats.get("aborted", False)
        pct = (wd / tot * 100) if tot > 0 else 0.0
        if tot > 0 and (pct < min_pct or aborted):
            failed_str = html.escape(", ".join(failed_list[:10]) + ("..." if len(failed_list) > 10 else ""))
            incomplete_banner = (
                f"⚠️ <b>SCAN INCOMPLETE:</b> {wd}/{tot} symbols had data (failed: {failed_str}). "
                "Do NOT read 'no signals' as a quiet market."
            )
    if scanned_count is None and slate is not None and getattr(slate, "total_scanned", None):
        scanned_count = int(slate.total_scanned)

    prov_count = sum(1 for s in setups if getattr(s, "provisional_data_incomplete", False))

    if allow_shorts:
        active_setups = [s for s in setups if s.state in (State.BUY, State.SELL)]
    else:
        active_setups = [
            s for s in setups
            if s.state == State.BUY and s.direction == 1 and s.entry is not None
        ]

    # Approved and rejected symbols from institutional ActionableSlate / TradeSlate
    approved_symbols = set()
    rejected_map: Dict[str, str] = {}
    if slate is not None:
        if hasattr(slate, "selected_trades"):
            approved_symbols = set(t.symbol for t in (slate.selected_trades or []))
        elif hasattr(slate, "actionable_trades"):
            approved_symbols = set(t.symbol for t in (slate.actionable_trades or []))

        if hasattr(slate, "rejected_trades"):
            for r in (slate.rejected_trades or []):
                r_sym = getattr(r, "symbol", "")
                r_reason = getattr(r, "reason", None) or getattr(r, "rejection_code", "REJECTED")
                if r_sym:
                    rejected_map[r_sym] = str(r_reason)
        if hasattr(slate, "suppressed_trades"):
            for sp in (slate.suppressed_trades or []):
                sp_sym = getattr(sp, "symbol", "")
                sp_reason = getattr(sp, "reason", None) or getattr(sp, "suppression_code", "SUPPRESSED")
                if sp_sym and sp_sym not in rejected_map:
                    rejected_map[sp_sym] = str(sp_reason)

    effective_open_positions = open_positions
    if effective_open_positions is None and slate is not None and hasattr(slate, "open_positions"):
        effective_open_positions = slate.open_positions

    from .slate import partition_fresh_setups

    fresh_setups, fresh_rejected_setups = partition_fresh_setups(
        setups,
        slate=slate,
        allow_shorts=allow_shorts,
    )
    progress_setups: List[Tuple[Setup, bool]] = []  # (Setup, is_risk_blocked)
    fresh_syms = {s.symbol for s in fresh_setups}

    # Section 2B: TRADES IN PROGRESS (persisted positions store / legacy fallback — preserved identically)
    if effective_open_positions is not None:
        open_sym_map = {
            p.get("symbol"): p
            for p in effective_open_positions
            if p.get("status") in ("OPEN", "TP1_HIT", "AWAITING_FILL") and p.get("symbol")
        }
        setup_dict = {s.symbol: s for s in setups}
        for pos_sym, pos_dict in open_sym_map.items():
            if pos_sym in fresh_syms:
                continue
            pos_dir = int(pos_dict.get("direction", 1) or 1)
            pos_entry = pos_dict.get("modeled_fill") or pos_dict.get("entry_price")
            if not allow_shorts and (pos_dir != 1 or pos_entry is None):
                continue
            s_obj = setup_dict.get(pos_sym)
            if (
                s_obj is not None
                and s_obj.direction == pos_dir
                and s_obj.entry is not None
                and s_obj.state in (State.BUY, State.SELL)
            ):
                if pos_dict.get("status") == "TP1_HIT" or pos_dict.get("tp1_hit"):
                    s_obj.tp1_hit = True
                progress_setups.append((s_obj, False))
            else:
                s_synth = Setup(symbol=pos_sym)
                s_synth.direction = pos_dir
                s_synth.entry = pos_entry
                s_synth.stop = pos_dict.get("stop_loss") or pos_dict.get("stop")
                s_synth.tp1 = pos_dict.get("take_profit_1")
                s_synth.tp2 = pos_dict.get("take_profit_2")
                live_cp = getattr(s_obj, "current_price", None) if s_obj is not None else None
                s_synth.current_price = live_cp or pos_dict.get("current_price") or s_synth.entry
                s_synth.pnl_pct = pos_dict.get("pnl_pct", 0.0)
                s_synth.composite_score = pos_dict.get("score")
                s_synth.composite_grade = pos_dict.get("grade")
                s_synth.tp1_hit = bool(pos_dict.get("tp1_hit", False) or pos_dict.get("status") == "TP1_HIT")
                s_synth.bars_since_breakout = 5
                progress_setups.append((s_synth, False))
    else:
        for s in active_setups:
            if s.symbol in fresh_syms:
                continue
            is_risk_appr = (
                not getattr(s, "earnings_warning", False)
                and (s.risk_pct is None or s.risk_pct <= 5.0)
                and (getattr(s, "friction_r", None) is None or s.friction_r <= 0.15)
                and not getattr(s, "safeguard_rejected", False)
                and s.symbol not in rejected_map
            )
            progress_setups.append((s, not is_risk_appr and s.is_fresh_entry))

    def safe_sort_active(s: Setup):
        score = s.composite_score if (s.composite_score is not None and np.isfinite(s.composite_score)) else 0
        if (
            s.entry is not None
            and s.current_price is not None
            and np.isfinite(s.entry)
            and np.isfinite(s.current_price)
            and s.entry > 0
        ):
            prox = -abs(s.entry - s.current_price) / s.entry
            if not np.isfinite(prox):
                prox = -999.0
        else:
            prox = -999.0
        return (score, prox)

    fresh_setups.sort(key=safe_sort_active, reverse=True)
    progress_setups.sort(key=lambda item: safe_sort_active(item[0]), reverse=True)

    # Assemble report as '\n\n'-delimited logical blocks (header, sections, cards, footer)
    blocks: List[str] = []

    blocks.append(
        _render_scan_report_header(
            market_upper=market_upper,
            timeframe=timeframe,
            time_display=time_display,
            scanned_count=scanned_count,
            fresh_count=len(fresh_setups),
            active_count=len(progress_setups),
            exit_count=len(exit_events) if exit_events else 0,
            incomplete_banner=incomplete_banner,
            prov_count=prov_count,
            total_setups=len(setups),
        )
    )

    # 1. Section 2A — Fresh Actionable Entries
    is_next_session = any(getattr(s, "is_next_session_candidate", False) for s in fresh_setups)
    if is_next_session:
        sec_2a_head = _render_section_heading(
            "🌅 <b>FRESH ACTIONABLE ENTRIES — NEXT SESSION</b>",
            subtitle="Market closed — review before next open",
        )
    else:
        sec_2a_head = _render_section_heading("🟢 <b>FRESH ACTIONABLE ENTRIES</b>")

    show_fund_line = fundamentals_by_symbol is not None

    if not fresh_setups:
        if fresh_rejected_setups:
            blocks.append("\n".join([sec_2a_head, "<i>(None)</i>"]))
            blocks.append("⚠️ <b>Fresh but rejected:</b>")
            for s, r_reason in fresh_rejected_setups:
                blocks.append(
                    _render_rejected_fresh_card(
                        s,
                        r_reason,
                        curr_sym,
                        fundamentals_snapshot=(fundamentals_by_symbol.get(s.symbol) if show_fund_line else None),
                        include_fundamentals_line=show_fund_line,
                    )
                )
        else:
            blocks.append("\n".join([sec_2a_head, "<i>(None)</i>", _REPORT_DIVIDER]))
    else:
        blocks.append(sec_2a_head)
        for s in fresh_setups:
            blocks.append(
                _render_fresh_entry_card(
                    s,
                    curr_sym,
                    fundamentals_snapshot=(fundamentals_by_symbol.get(s.symbol) if show_fund_line else None),
                    include_fundamentals_line=show_fund_line,
                )
            )

    # 2. Section 2B — Trades in Progress
    sec_2b_head = _render_section_heading(
        "📌 <b>TRADES IN PROGRESS</b>",
        subtitle="Holders only — do not chase",
    )
    if not progress_setups:
        blocks.append("\n".join([sec_2b_head, "<i>(None)</i>", _REPORT_DIVIDER]))
    else:
        blocks.append(sec_2b_head)
        for s, risk_blocked in progress_setups:
            blocks.append(_render_active_trade_card(s, curr_sym, risk_blocked=risk_blocked))

    # When Section 2A had approved trades, still show Fresh but rejected in its own separate block
    if fresh_setups and fresh_rejected_setups:
        blocks.append("⚠️ <b>Fresh but rejected:</b>")
        for s, r_reason in fresh_rejected_setups:
            blocks.append(
                _render_rejected_fresh_card(
                    s,
                    r_reason,
                    curr_sym,
                    fundamentals_snapshot=(fundamentals_by_symbol.get(s.symbol) if show_fund_line else None),
                    include_fundamentals_line=show_fund_line,
                )
            )

    # 3. Section 2C — Exits & Management Events
    if exit_events:
        blocks.append(_render_section_heading("📤 <b>EXITS &amp; MANAGEMENT EVENTS</b>"))
        for ev in exit_events:
            blocks.append(_render_exit_event_card(ev, curr_sym))

    # Footer
    blocks.append(_render_scan_report_footer(market_upper, time_display))

    return "\n\n".join(blocks)



def format_instant_alert_html(
    setup: Setup,
    timeframe: str = "1H",
    allocation: Optional[Any] = None,
    fundamentals_snapshot: Optional[Dict[str, Any]] = None,
    include_fundamentals_line: bool = False,
) -> str:
    """
    High-priority instant push alert sent within 60s of candle close.
    Designed with a mobile-first card layout and clean HTML badges.
    Optionally enriched with institutional position sizing allocation.
    """
    is_buy = setup.direction == 1
    dir_badge = "▲ BUY" if is_buy else "▼ SELL"
    dir_emoji = "🟢" if is_buy else "🔴"
    action_type = "RETEST HOLD" if setup.retest_confirmed else ("BREAKOUT" if is_buy else "BREAKDOWN")
    
    headline_icon = "🚨" if not setup.retest_confirmed else "🔄"
    headline = f"{headline_icon} <b>FRESH {action_type} DETECTED: {setup.symbol}</b>"
    
    grade_str = f"{setup.composite_grade} [{setup.composite_score}]" if setup.composite_grade else "N/A"
    entry_str = format_price(setup.entry)
    stop_str = format_price(setup.stop)
    cp_str = format_price(setup.current_price)
    risk_str = f"{setup.risk_pct:.1f}%" if setup.risk_pct is not None else "N/A"

    lines = [
        headline,
        "<i>Breakout candidate (manual review) — paper only</i>",
        "━━━━━━━━━━━━━━━━━━━━",
        f"💎 <b>{setup.symbol}</b>  •  {dir_emoji} <b>{dir_badge} [{action_type}]</b>",
        f"• <b>Entry:</b> <code>{entry_str}</code> | <b>Stop:</b> <code>{stop_str}</code> | <b>Risk:</b> <code>{risk_str}</code>",
        f"• <b>Checklist Ref (non-predictive):</b> <code>{grade_str}</code>" + ("  •  ⭐ <b>1D Macro</b>" if setup.htf_confirmed else ""),
        f"• <b>Triggered:</b> <i>Just now ({timeframe} candle close)</i>",
        f"• <b>Current Price:</b> <code>{cp_str}</code>",
    ]

    if allocation and getattr(allocation, 'shares', 0) > 0:
        lines.append(
            f"• <b>Size:</b> <code>{allocation.shares:,} shares (${allocation.position_value:,.0f}) | Risk: ${allocation.dollar_risk:,.0f} ({allocation.risk_pct_of_equity:.1f}%)</code>"
        )

    if setup.tp1 is not None and setup.tp2 is not None:
        lines.append(f"• <b>Targets:</b> TP1: <code>{format_price(setup.tp1)}</code> | TP2: <code>{format_price(setup.tp2)}</code>")

    # Technical context (descriptive only)
    context_bullets = []
    if setup.rvol is not None:
        context_bullets.append(f"<code>Vol: {setup.rvol:.1f}x RVOL</code>")
    if setup.sector_name:
        trend = f" {setup.rs_trend}" if setup.rs_trend else ""
        rs_pct = f" RS: {setup.sector_rs_pct:+.1f}%" if setup.sector_rs_pct is not None else ""
        context_bullets.append(f"<code>{setup.sector_name}{rs_pct}{trend}</code>")

    if context_bullets:
        lines.append("• <b>Context:</b> " + " | ".join(context_bullets))
    if include_fundamentals_line:
        from .fundamentals_lite import format_fundamentals_telegram_line

        lines.append(f"• <i>{html.escape(format_fundamentals_telegram_line(fundamentals_snapshot))}</i>")

    if getattr(setup, "is_next_session_candidate", False):
        lines.append("• <b>Status:</b> 🌅 <b>[NEXT-SESSION CANDIDATE — MANUAL REVIEW]</b>")
    else:
        lines.append("• <b>Status:</b> 🟢 <b>[BREAKOUT CANDIDATE — MANUAL REVIEW]</b>")
    lines.append("━━━━━━━━━━━━━━━━━━━━")

    return "\n".join(lines)





def format_daily_briefing_html(
    contraction: List[Setup],
    breaking_out: List[Setup],
    retesting: List[Setup],
    idle: List[Setup]
) -> str:
    """
    Formats the pre-market daily briefing as a mobile card layout.
    """
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    lines = [
        "🌅 <b>PRE-MARKET VCP RADAR</b>",
        f"📅 <i>Scan Time: {now_str}</i>",
        "━━━━━━━━━━━━━━━━━━━━",
    ]

    # Active Breakouts
    lines.append("🚀 <b>ACTIVELY BREAKING OUT (MOMENTUM)</b>")
    lines.append("────────────────────")
    if breaking_out:
        for s in breaking_out:
            dir_emoji = "🟢" if s.direction == 1 else "🔴"
            dir_str = "BUY" if s.direction == 1 else "SELL"
            pnl_sign = "+" if (s.pnl_pct and s.pnl_pct >= 0) else ""
            pnl_val = f"{pnl_sign}{s.pnl_pct:.1f}%" if s.pnl_pct is not None else ""
            status = "🟢 <b>[BREAKOUT CANDIDATE — MANUAL REVIEW]</b>" if s.is_fresh_entry else (
                f"🛑 <b>[TP1 HIT: {pnl_val}]</b>" if s.is_tp1_reached else f"⚠️ <b>[EXTENDED: {pnl_val}]</b>"
            )
            vol_str = f" | Vol: <code>{s.rvol:.1f}x</code>" if s.rvol is not None else ""
            card = (
                f"🎯 <b>{s.symbol}</b>  {dir_emoji} <b>{dir_str}</b>\n"
                f"• <b>Price:</b> <code>{format_price(s.current_price)}</code> | <b>In:</b> <code>{format_price(s.entry)}</code> | <b>SL:</b> <code>{format_price(s.stop)}</code>{vol_str}\n"
                f"• <b>Status:</b> {status}\n"
            )
            lines.append(card)
    else:
        lines.append("<i>None currently breaking out.</i>\n")

    # Retests
    lines.append("🔄 <b>CONFIRMED PIVOT RETESTS</b>")
    lines.append("────────────────────")
    if retesting:
        for s in retesting:
            dir_emoji = "🟢" if s.direction == 1 else "🔴"
            dir_str = "BUY" if s.direction == 1 else "SELL"
            pnl_sign = "+" if (s.pnl_pct and s.pnl_pct >= 0) else ""
            pnl_val = f"{pnl_sign}{s.pnl_pct:.1f}%" if s.pnl_pct is not None else ""
            status = "🟢 <b>[BREAKOUT CANDIDATE — MANUAL REVIEW]</b>" if s.is_fresh_entry else (
                f"🛑 <b>[TP1 HIT: {pnl_val}]</b>" if s.is_tp1_reached else f"⚠️ <b>[EXTENDED: {pnl_val}]</b>"
            )
            card = (
                f"🔄 <b>{s.symbol}</b>  {dir_emoji} <b>{dir_str} [RETEST]</b>\n"
                f"• <b>Price:</b> <code>{format_price(s.current_price)}</code> | <b>In:</b> <code>{format_price(s.entry)}</code> | <b>SL:</b> <code>{format_price(s.stop)}</code>\n"
                f"• <b>Status:</b> {status}\n"
            )
            lines.append(card)
    else:
        lines.append("<i>None currently in pivot retest.</i>\n")

    # VCP Bases
    lines.append("📦 <b>TIGHT BASES / VCP COILING</b>")
    lines.append("────────────────────")
    if contraction:
        for s in contraction:
            w_str = f"W: <code>{s.base_width_pct:.1f}%</code>" if s.base_width_pct is not None else ""
            coil_str = f" | 🗜️ <code>{s.decay_ratio:.1f}x</code>" if (s.decay_ratio is not None and s.tightening_confirmed) else ""
            vdu_str = f" | 💧 <code>{s.vdu_ratio:.1f}x</code>" if s.vdu_confirmed else ""
            htf_str = " | ⭐ 1D" if s.htf_confirmed else ""
            res_str = format_price(s.resistance)
            sup_str = format_price(s.support)
            lines.append(
                f"• <b>{s.symbol:8}</b> | {w_str}{coil_str}{vdu_str}{htf_str}\n"
                f"  <i>Range:</i> <code>{sup_str} – {res_str}</code>"
            )
    else:
        lines.append("<i>None currently forming a box.</i>\n")

    if idle:
        lines.append("")
        lines.append("💤 <b>IDLE / FAILED</b>")
        lines.append("<code>" + ", ".join([s.symbol for s in idle]) + "</code>")

    lines.append("━━━━━━━━━━━━━━━━━━━━")
    return "\n".join(lines)


def format_actionable_slate_html(slate: Any) -> str:
    """
    Formats the authoritative institutional ActionableSlate for Telegram.
    Presents Top-N approved trades with exact position sizes and risk limits,
    while explicitly logging suppressed and rejected candidates.
    """
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    profile = getattr(slate, "profile_name", "Production")
    equity = getattr(slate, "portfolio_equity", 100000.0)
    risk_cap = getattr(slate, "max_daily_dollar_risk", 2000.0)
    risk_pct = getattr(slate, "max_daily_risk_pct", 2.0)
    allocated_risk = getattr(slate, "total_daily_risk_allocated", 0.0)
    open_slots = getattr(slate, "remaining_trade_slots", 4)
    max_slots = getattr(slate, "max_active_trades", 4)
    is_illustrative = getattr(slate, "is_illustrative_sizing", False)

    lines = [
        "🏛️ <b>INSTITUTIONAL ACTIONABLE SLATE</b>",
        f"📋 <i>Profile: {profile} | {now_str}</i>",
        "━━━━━━━━━━━━━━━━━━━━",
        f"💰 <b>Equity:</b> <code>${equity:,.0f}</code> | <b>Risk Cap:</b> <code>${risk_cap:,.0f} ({risk_pct:.1f}%)</code>",
        f"📊 <b>Allocated Risk:</b> <code>${allocated_risk:,.2f}</code> | <b>Slots:</b> <code>{open_slots}/{max_slots}</code>",
    ]

    if is_illustrative:
        lines.append("⚠️ <i>Note: Portfolio Guard is disabled; sizing is illustrative.</i>")

    lines.append("────────────────────")

    selected = getattr(slate, "selected_trades", [])
    if not selected:
        lines.append("🟢 <b>TOP-N APPROVED TRADES (PLAYABLE NOW)</b>")
        lines.append("<i>(No trades approved for capital allocation in this scan)</i>")
    else:
        lines.append(f"🟢 <b>TOP-N APPROVED TRADES ({len(selected)} PLAYABLE NOW)</b>")
        for t in selected:
            sym = html.escape(t.symbol)
            dir_arrow = "▲ BUY" if t.direction == 1 else "▼ SELL"
            shares_str = f"{t.shares:,} shares" if t.shares > 0 else "N/A"
            pos_val = f"${t.position_value:,.0f}" if t.position_value > 0 else "N/A"
            risk_val = f"${t.dollar_risk:,.0f}" if t.dollar_risk > 0 else "N/A"

            tp_str = ""
            if t.take_profit_1 > 0 and t.take_profit_2 > 0:
                tp_str = f" | TP1: <code>{format_price(t.take_profit_1)}</code> | TP2: <code>{format_price(t.take_profit_2)}</code>"

            lines.append(
                f"• <b>{sym}</b> {dir_arrow} | <b>In:</b> <code>{format_price(t.entry_price)}</code> | <b>SL:</b> <code>{format_price(t.stop_loss)}</code>\n"
                f"  <i>Size:</i> <code>{shares_str} ({pos_val})</code> | <i>Risk:</i> <code>{risk_val}</code>{tp_str}"
            )

    suppressed = getattr(slate, "suppressed_trades", [])
    if suppressed:
        lines.append("")
        lines.append(f"🔒 <b>SUPPRESSED ({len(suppressed)} BLOCKED BY PORTFOLIO GUARD)</b>")
        lines.append("────────────────────")
        for s in suppressed:
            sym = html.escape(s.symbol)
            lines.append(f"• <b>{sym}</b>: <i>{s.reason}</i>")

    rejected = getattr(slate, "rejected_trades", [])
    if rejected:
        lines.append("")
        lines.append(f"🛡️ <b>DISQUALIFIED ({len(rejected)} BLOCKED BY RISK GATE)</b>")
        lines.append("────────────────────")
        for r in rejected:
            sym = html.escape(r.symbol)
            lines.append(f"• <b>{sym}</b> [<code>{r.rejection_code}</code>]: <i>{r.reason}</i>")

    lines.append("━━━━━━━━━━━━━━━━━━━━")
    return "\n".join(lines)

