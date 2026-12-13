"""Workstream A Regression Tests (A1–A6): TDD Red -> Green Verification."""
from __future__ import annotations

import io
from contextlib import redirect_stdout
from unittest.mock import MagicMock

from breakout_scanner.models import Setup, State
from breakout_scanner.scanner import MultiSymbolScanner
from breakout_scanner.slate import ActionableSlate, PositionAllocation, RejectionRecord
from breakout_scanner.telegram_formatter import format_scan_report_html


def _make_buy_setup(symbol: str, score: int = 92, grade: str = "A+", fresh: bool = True) -> Setup:
    return Setup(
        symbol=symbol,
        state=State.BUY,
        direction=1,
        entry=100.2,
        current_price=100.2,
        breakout_level=100.0,
        resistance=100.0,
        stop=98.0,
        risk_pct=2.2,
        tp1=104.0,
        tp2=108.0,
        composite_score=score,
        composite_grade=grade,
        bars_since_breakout=0 if fresh else 4,
        breakout_time="2026-12-10T15:30:00+00:00",
    )


def test_a1_empty_slate_late_chase_absent_from_2a_in_both_telegram_and_console():
    """
    A1: Empty slate + fresh A+ setup rejected LATE_CHASE ->
    absent from 2A in BOTH Telegram and console output, present under Fresh but rejected.
    """
    s_rej = _make_buy_setup("SLV", score=95, grade="A+", fresh=True)
    slate = ActionableSlate(
        slate_id="s_empty",
        timestamp="2026-12-10T16:01:00Z",
        profile_name="US Production",
        total_scanned=10,
        portfolio_equity=100000.0,
        max_daily_risk_pct=2.0,
        max_daily_dollar_risk=2000.0,
        selected_trades=[],
        rejected_trades=[
            RejectionRecord(
                symbol="SLV",
                rejection_code="LATE_CHASE",
                reason="LATE_CHASE: ext 1.99% vs tol 0.32%",
                setup=s_rej,
            )
        ],
    )

    # Telegram check
    html = format_scan_report_html([s_rej], market="US", slate=slate)
    sec_2a_end = html.find("Fresh but rejected")
    assert sec_2a_end > 0
    assert "SLV" not in html[:sec_2a_end]
    assert "LATE_CHASE: ext 1.99% vs tol 0.32%" in html[sec_2a_end:]

    # Console report() check
    scanner = MultiSymbolScanner(MagicMock(), cfg={})
    buf = io.StringIO()
    with redirect_stdout(buf):
        scanner.report([s_rej], slate=slate)
    console_out = buf.getvalue()
    assert "SECTION 2A" in console_out
    idx_rej = console_out.find("Fresh but rejected")
    assert idx_rej > 0, f"Console report missing 'Fresh but rejected' section:\n{console_out}"
    assert "SLV" not in console_out[:idx_rej], f"Rejected SLV leaked into console 2A:\n{console_out}"
    assert "SLV" in console_out[idx_rej:]
    assert "LATE_CHASE: ext 1.99% vs tol 0.32%" in console_out[idx_rej:]


def test_a1_slate_with_one_approved_and_one_rejected_matches_across_renderers():
    """
    A1: Slate with one approved (NVDA) + one rejected (SLV) ->
    ONLY NVDA in 2A in BOTH Telegram and console; SLV under Fresh but rejected in BOTH.
    Also enforces strict renderer-vs-slate agreement via shared partition helper.
    """
    from breakout_scanner.slate import partition_fresh_setups

    s_ok = _make_buy_setup("NVDA", score=91, grade="A+", fresh=True)
    s_rej = _make_buy_setup("SLV", score=88, grade="A", fresh=True)
    slate = ActionableSlate(
        slate_id="s_one",
        timestamp="2026-12-10T16:01:00Z",
        profile_name="US Production",
        total_scanned=10,
        portfolio_equity=100000.0,
        max_daily_risk_pct=2.0,
        max_daily_dollar_risk=2000.0,
        selected_trades=[
            PositionAllocation(
                symbol="NVDA",
                shares=100,
                dollar_risk=400.0,
                entry_price=102.0,
                stop_loss=98.0,
                take_profit_1=106.0,
                take_profit_2=110.0,
                setup=s_ok,
            )
        ],
        rejected_trades=[
            RejectionRecord(
                symbol="SLV",
                rejection_code="LATE_CHASE",
                reason="LATE_CHASE: ext 1.99% vs tol 0.32%",
                setup=s_rej,
            )
        ],
    )

    approved, fresh_rejected = partition_fresh_setups([s_ok, s_rej], slate=slate)
    assert [s.symbol for s in approved] == ["NVDA"]
    assert [s.symbol for s, _ in fresh_rejected] == ["SLV"]

    html = format_scan_report_html([s_ok, s_rej], market="US", slate=slate)
    idx_rej_tg = html.find("Fresh but rejected")
    assert idx_rej_tg > 0, "Telegram hid 'Fresh but rejected' when approved trades existed!"
    assert "NVDA" in html[:idx_rej_tg]
    assert "SLV" not in html[:idx_rej_tg]
    assert "SLV" in html[idx_rej_tg:]

    scanner = MultiSymbolScanner(MagicMock(), cfg={})
    buf = io.StringIO()
    with redirect_stdout(buf):
        scanner.report([s_ok, s_rej], slate=slate)
    out = buf.getvalue()
    idx_rej_cli = out.find("Fresh but rejected")
    assert idx_rej_cli > 0
    assert "NVDA" in out[:idx_rej_cli]
    assert "SLV" not in out[:idx_rej_cli]
    assert "SLV" in out[idx_rej_cli:]


def test_a1_slate_none_preserves_legacy_behavior():
    """A1: slate=None preserves legacy behavior in both Telegram and console report()."""
    s_ok = _make_buy_setup("MSFT", score=90, grade="A+", fresh=True)
    html = format_scan_report_html([s_ok], market="US", slate=None)
    assert "MSFT" in html

    scanner = MultiSymbolScanner(MagicMock(), cfg={})
    buf = io.StringIO()
    with redirect_stdout(buf):
        scanner.report([s_ok])
    assert "MSFT" in buf.getvalue()
