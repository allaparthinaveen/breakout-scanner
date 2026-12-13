"""Unit tests for Workstream C (`analyze_ledger.py` — isolated, read-only)."""
from __future__ import annotations

import json
import pytest

from analyze_ledger import analyze_forward_ledger, format_analysis_markdown


def test_c1_c2_analyze_ledger_excludes_stale_and_separates_shadow(tmp_path):
    ledger_p = tmp_path / "forward_test_ledger.jsonl"
    outcomes_p = tmp_path / "forward_test_outcomes.jsonl"

    ledger_rows = [
        # 1. Valid closed MAIN A+ US win
        {"signal_id": "M1", "symbol": "NVDA", "profile_name": "US Production", "bucket": "MAIN", "status": "APPROVED", "grade": "A+", "score": 92, "extension_pct": 0.20, "rvol": 2.1, "sector": "Semiconductors"},
        # 2. Valid closed MAIN A NSE loss
        {"signal_id": "M2", "symbol": "TCS.NS", "profile_name": "NSE Production", "bucket": "MAIN", "status": "APPROVED", "grade": "A", "score": 84, "extension_pct": 0.40, "rvol": 1.5, "sector": "IT"},
        # 3. Open (not yet evaluated) -> MUST be excluded
        {"signal_id": "M_OPEN", "symbol": "MSFT", "profile_name": "US Production", "bucket": "MAIN", "status": "APPROVED", "grade": "A+", "score": 91},
        # 4. Stale/hindsight row -> MUST be excluded
        {"signal_id": "M_STALE", "symbol": "AAPL", "profile_name": "US Production", "bucket": "MAIN", "status": "APPROVED", "grade": "A+", "score": 95, "data_health": {"stale_data": True}},
        # 5. LATE_CHASE_SHADOW with pullback filled
        {"signal_id": "S1", "symbol": "SLV", "profile_name": "US Production", "bucket": "LATE_CHASE_SHADOW", "status": "REJECTED", "grade": "A+", "score": 90, "extension_pct": 1.60},
        # 6. LATE_CHASE_SHADOW without pullback fill
        {"signal_id": "S2", "symbol": "AMD", "profile_name": "US Production", "bucket": "LATE_CHASE_SHADOW", "status": "REJECTED", "grade": "A", "score": 82, "extension_pct": 1.40},
    ]
    outcome_rows = [
        {"signal_id": "M1", "status": "EVALUATED", "evaluated": True, "hypothetical_r": 2.0, "fill_basis": "BREAKOUT_NEXT_OPEN"},
        {"signal_id": "M2", "status": "EVALUATED", "evaluated": True, "hypothetical_r": -1.0, "fill_basis": "SCAN_NEXT_OPEN"},
        {"signal_id": "M_OPEN", "status": "IN_PROGRESS", "evaluated": False, "hypothetical_r": 0.5, "fill_basis": "BREAKOUT_NEXT_OPEN"},
        {"signal_id": "M_STALE", "status": "EXCLUDED_STALE_HINDSIGHT", "evaluated": True, "stale_or_hindsight": True, "hypothetical_r": None},
        {
            "signal_id": "S1", "status": "EVALUATED", "evaluated": True, "hypothetical_r": -0.5, "fill_basis": "BREAKOUT_NEXT_OPEN",
            "signal_close_fill": {"hypothetical_r": -0.5},
            "pullback_to_pivot_fill": {"filled": True, "hypothetical_r": 1.5},
        },
        {
            "signal_id": "S2", "status": "EVALUATED", "evaluated": True, "hypothetical_r": 0.8, "fill_basis": "BREAKOUT_NEXT_OPEN",
            "signal_close_fill": {"hypothetical_r": 0.8},
            "pullback_to_pivot_fill": {"filled": False, "hypothetical_r": None},
        },
    ]

    ledger_p.write_text("\n".join(json.dumps(r) for r in ledger_rows) + "\n")
    outcomes_p.write_text("\n".join(json.dumps(r) for r in outcome_rows) + "\n")

    rep = analyze_forward_ledger(str(ledger_p), str(outcomes_p))
    assert rep["excluded_stale_hindsight_legacy"] == 1

    # C1 main closed = M1 (+2.0R) and M2 (-1.0R) ONLY!
    m_ov = rep["main_closed"]["overall"]
    assert m_ov["count"] == 2
    assert m_ov["mean_r"] == pytest.approx(0.5, abs=1e-4)
    assert m_ov["win_rate_pct"] == 50.0
    assert m_ov["profit_factor"] == 2.0
    assert m_ov["sample_too_small"] is True
    assert set(rep["main_closed"]["breakdowns"]["grade"].keys()) == {"A+", "A"}
    assert set(rep["main_closed"]["breakdowns"]["market"].keys()) == {"US", "NSE"}
    assert set(rep["main_closed"]["breakdowns"]["fill_basis"].keys()) == {"BREAKOUT_NEXT_OPEN", "SCAN_NEXT_OPEN"}

    # C2 LATE_CHASE_SHADOW separated cleanly: 2 signal-close fills, 1 pullback fill (50% fill rate)
    sh = rep["late_chase_shadow"]
    assert sh["total_closed_shadow_rows"] == 2
    assert sh["pullback_fill_rate_pct"] == 50.0
    assert sh["signal_close_fill"]["overall"]["count"] == 2
    assert sh["signal_close_fill"]["overall"]["mean_r"] == pytest.approx(0.15, abs=1e-4)
    assert sh["pullback_to_pivot_fill"]["overall"]["count"] == 1
    assert sh["pullback_to_pivot_fill"]["overall"]["mean_r"] == pytest.approx(1.5, abs=1e-4)

    md = format_analysis_markdown(rep)
    assert "SAMPLE TOO SMALL" in md
    assert "LATE_CHASE_SHADOW" in md
    assert "Descriptive Only" in md
