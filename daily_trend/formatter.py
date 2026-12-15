"""Calm, once-per-day EOD Telegram HTML & Console Markdown formatter for Daily Trend + Monthly Core."""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence

from .config import MarketDailyConfig
from .momentum_engine import MonthlyBasketPlan
from .swing_engine import PositionTrailUpdate, SwingSignalCandidate


def format_daily_eod_digest_html(
    cfg: MarketDailyConfig,
    regime: Dict[str, Any],
    candidates: Sequence[SwingSignalCandidate],
    lifecycle: Dict[str, Any],
    scorecard: Dict[str, Any],
    monthly_plan: Optional[MonthlyBasketPlan] = None,
    paper_mode: bool = True,
) -> str:
    cur = cfg.currency
    mode_tag = "🧪 PAPER MODE" if paper_mode else "🟢 LIVE WATCH"
    as_of = regime.get("as_of_date") or "N/A"
    reg_icon = "🟢 BULL" if regime.get("swing_regime_bull") else "🔴 DEFENSIVE / NO NEW SWING LONGS"

    lines: List[str] = [
        f"📊 <b>DAILY TREND EOD DIGEST — {cfg.market}</b> ({mode_tag})",
        f"<i>As of {as_of} · Strategy: {cfg.swing_strategy} (Uncapped Trail)</i>",
        f"<b>Regime ({cfg.benchmark_symbol}):</b> {reg_icon} | Close {regime.get('close')} | SMA50 {regime.get('sma50')} | SMA200 {regime.get('sma200')}",
        "━━━━━━━━━━━━━━━━━━━━",
    ]

    # 1. New EOD Swing Entries (for NEXT Session Open!)
    lines.append(f"🚀 <b>NEW BREAKOUT SIGNALS (Buy Next Open, Max Gap +{cfg.max_gap_cap_pct:.1f}%)</b>")
    if not candidates:
        lines.append("<i>(None — disciplined wait)</i>")
    else:
        for c in candidates[:6]:
            vol_str = f" · Vol {c.vol_ratio:.1f}x" if cfg.breakout_vol_mult else ""
            lines.append(
                f"• <b>{c.symbol}</b> | Close <code>{cur}{c.signal_close:.2f}</code> "
                f"(BO > <code>{cur}{c.breakout_level:.2f}</code>)\n"
                f"  Max Open Cap: <code>{cur}{c.max_entry_price:.2f}</code> | Init SL: <code>{cur}{c.est_initial_stop:.2f}</code> (-{c.est_risk_pct:.1f}%)\n"
                f"  RS60: <code>{c.rs60_pct:+.1f}%</code>{vol_str} | Paper Qty: <code>{c.suggested_shares}</code>"
            )

    # 2. Today's Fills / Skips / Exits
    filled = lifecycle.get("filled_today") or []
    skipped = lifecycle.get("skipped_today") or []
    closed = lifecycle.get("closed_today") or []
    if filled or skipped or closed:
        lines.append("━━━━━━━━━━━━━━━━━━━━")
        lines.append("⚙️ <b>TODAY'S PAPER EXECUTIONS</b>")
        for f in filled:
            lines.append(f"• ✅ FILLED <b>{f['symbol']}</b>: {f['shares']} sh @ <code>{cur}{f['entry_price']:.2f}</code> | SL <code>{cur}{f['stop']:.2f}</code>")
        for s in skipped:
            lines.append(f"• ⏭️ SKIPPED <b>{s['symbol']}</b>: {s['reason']}")
        for cl in closed:
            emoji = "💰" if cl["net_pnl"] > 0 else "🛑"
            lines.append(
                f"• {emoji} CLOSED <b>{cl['symbol']}</b> ({cl['exit_reason']}): "
                f"<code>{cl['net_r']:+.2f}R</code> ({cl['net_ret_pct']:+.1f}%, {cur}{cl['net_pnl']:+,.0f}, {cl['days_held']}d)"
            )

    # 3. Open Positions & Trailing Stop Updates
    trails: List[PositionTrailUpdate] = lifecycle.get("trail_updates") or []
    active_trails = [t for t in trails if t.action not in ("EXIT_STOP_HIT", "EXIT_TIME")]
    lines.append("━━━━━━━━━━━━━━━━━━━━")
    lines.append(f"📌 <b>OPEN SWING POSITIONS & TRAILING STOPS ({len(active_trails)}/{cfg.max_active_trades})</b>")
    if not active_trails:
        lines.append("<i>(No open swing positions)</i>")
    else:
        for t in active_trails:
            tag = "⬆️ TRAIL UP" if t.action == "TRAIL_RAISED" else ("⚠️ EXIT NEXT OPEN" if t.action == "EXIT_NEXT_OPEN_SMA50" else "HOLD")
            lines.append(
                f"• <b>{t.symbol}</b> [{tag}] | Last <code>{cur}{t.last_close:.2f}</code> "
                f"({t.unrealized_pct:+.1f}% / {t.unrealized_r:+.2f}R · {t.days_held}d)\n"
                f"  Stop: <code>{cur}{t.prev_stop:.2f}</code> → <code>{cur}{t.new_stop:.2f}</code>"
            )

    # 4. Monthly Momentum Core (`S5`) Plan (when rebalance due or requested)
    if monthly_plan is not None:
        lines.append("━━━━━━━━━━━━━━━━━━━━")
        lines.append(
            f"🏛️ <b>MONTHLY CORE REBALANCE — S5 ({monthly_plan.regime_label})</b>"
        )
        if monthly_plan.buys or monthly_plan.sells:
            lines.append(f"• BUY: {', '.join(monthly_plan.buys) or 'None'} | SELL: {', '.join(monthly_plan.sells) or 'None'}")
        if not monthly_plan.picks:
            lines.append("<i>100% CASH — Benchmark below 200 SMA.</i>")
        else:
            for p in monthly_plan.picks:
                lines.append(
                    f"  {p.rank}. <b>{p.symbol}</b> — Wt <code>{p.target_weight_pct:.1f}%</code> "
                    f"({p.target_shares} sh @ {cur}{p.close:.2f}) | 6M <code>{p.ret_6m_pct:+.1f}%</code> | Vol {p.vol_63_pct:.0f}%"
                )

    # 5. Running Paper Scorecard
    lines.append("━━━━━━━━━━━━━━━━━━━━")
    lines.append(
        f"📈 <b>PAPER SCORECARD ({cfg.market})</b>\n"
        f"• Swing ({cfg.swing_strategy}): <code>{cur}{scorecard['swing_equity']:,.0f}</code> "
        f"(<code>{scorecard['swing_ret_pct']:+.2f}%</code>) | Closed: {scorecard['swing_closed']} | "
        f"WR: {scorecard['swing_wr_pct']}% | PF: {scorecard['swing_pf']} | MeanR: {scorecard['swing_mean_r']:+.2f}R\n"
        f"• Monthly Core (S5): <code>{cur}{scorecard['monthly_equity']:,.0f}</code> "
        f"(<code>{scorecard['monthly_ret_pct']:+.2f}%</code>) | Regime: {scorecard['monthly_regime']} | Picks: {scorecard['monthly_positions']}"
    )
    return "\n".join(lines)


def format_scorecard_markdown(scorecards: Sequence[Dict[str, Any]], generated_utc: str) -> str:
    lines = [
        "# Daily Trend (`S1`/`S2`) & Monthly Core (`S5`) — Paper Trading Scorecard",
        "",
        f"- **Generated (UTC):** `{generated_utc}`",
        "- **Mode:** Paper Trading Validation (Zero live broker orders)",
        "",
        "| Market | Sleeve | Strategy | Paper Equity | Return % | Open | Closed | Win Rate | Profit Factor | Mean R | Gap Skips |",
        "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for sc in scorecards:
        cur = sc["currency"]
        lines.append(
            f"| **{sc['market']}** | Daily Swing | `{sc['swing_strategy']}` | `{cur}{sc['swing_equity']:,.0f}` | "
            f"`{sc['swing_ret_pct']:+.2f}%` | `{sc['swing_open']}` | `{sc['swing_closed']}` | "
            f"`{sc['swing_wr_pct']}%` | `{sc['swing_pf']}` | `{sc['swing_mean_r']:+.3f}R` | `{sc['swing_gap_skips']}` |"
        )
        lines.append(
            f"| **{sc['market']}** | Monthly Core | `S5_DUAL_VOLPARITY` | `{cur}{sc['monthly_equity']:,.0f}` | "
            f"`{sc['monthly_ret_pct']:+.2f}%` | `{sc['monthly_positions']}` | `—` | `—` | `—` | `Regime: {sc['monthly_regime']}` | `Last: {sc['monthly_last_rebalance']}` |"
        )
    return "\n".join(lines) + "\n"
