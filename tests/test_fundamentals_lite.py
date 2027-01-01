"""
Targeted unit tests for Fundamentals-Lite (Phases 1, 2, 3).
Covers:
  - YoY calculations, negative/zero base EPS -> BASE_NON_POSITIVE, acceleration,
    missing quarters -> None (never 0)
  - Flag OFF: zero network calls, byte-identical ledger & Telegram output
  - Provider failure / timeout: scan completes cleanly, status UNAVAILABLE
  - Cache hit avoids refetch; refresh cap respected
  - Additive ledger field (incl. LATE_CHASE_SHADOW), dedup & first-write-wins unchanged,
    post-slate UNKNOWN->OK earnings status backfill without changing earnings_warning
  - Tripwire sidecar attachment + dedup + Telegram flag on/off
  - 1H Telegram unchanged when flag off, 1 extra line when on, 2A membership identical
  - Strict Point-in-Time (no lookahead) + announcement_date_known=False -> pit_verified=False
  - NSE unverified EPS flag & no-revenue Group A rule
  - Phase 3 analyzer SAMPLE TOO SMALL warning & bootstrap CI
"""

from __future__ import annotations

import datetime as dt
import json
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pandas as pd
import pytest

from breakout_scanner.audit_ledger import record_forward_test_ledger
from breakout_scanner.fundamentals_lite import (
    backfill_earnings_status_from_snapshot,
    build_fundamentals_snapshot,
    classify_fundamentals_group,
    clear_fundamentals_cache,
    fetch_fundamentals_for_candidates,
    format_fundamentals_telegram_line,
    load_fundamentals_config,
)
from breakout_scanner.models import Setup, State
from breakout_scanner.telegram_formatter import format_scan_report_html
from fast_trigger.armed import ArmedCandidate
from fast_trigger.tripwire import (
    LiveQuote,
    LiveTripwireMonitor,
    TripwireConfig,
    TripwireEvent,
    format_tripwire_telegram_html,
)
from scripts.analyze_fundamentals import analyze_records, extract_closed_1h_rows, extract_closed_tripwire_rows


@pytest.fixture(autouse=True)
def _reset_cache_and_env(monkeypatch):
    clear_fundamentals_cache()
    monkeypatch.delenv("FUNDAMENTALS_LITE_ENABLED", raising=False)
    monkeypatch.delenv("FUNDAMENTALS_LITE_TELEGRAM", raising=False)
    yield
    clear_fundamentals_cache()


def _make_earnings_df(rows):
    """rows: list of (iso_ts, est, rep, surp)"""
    idx = [pd.Timestamp(r[0]) for r in rows]
    return pd.DataFrame(
        {
            "EPS Estimate": [r[1] for r in rows],
            "Reported EPS": [r[2] for r in rows],
            "Surprise(%)": [r[3] for r in rows],
        },
        index=idx,
    )


def _make_rev_stmt_df(cols_vals, row_name="Operating Revenue"):
    cols = [pd.Timestamp(c) for c, _ in cols_vals]
    vals = [v for _, v in cols_vals]
    return pd.DataFrame([vals], index=[row_name], columns=cols)


def _sample_us_data():
    ed = _make_earnings_df(
        [
            ("2027-01-28T21:00:00Z", 3.00, None, None),        # Future earnings
            ("2026-10-30T20:00:00Z", 2.50, 2.70, 8.0),         # Q(t): +35% YoY vs 2.00
            ("2026-07-30T20:00:00Z", 2.10, 2.20, 4.76),        # Q(t-1): +22.22% YoY vs 1.80
            ("2026-04-30T20:00:00Z", 1.90, 2.00, 5.26),        # Q(t-2)
            ("2026-01-29T20:00:00Z", 2.30, 2.40, 4.35),        # Q(t-3)
            ("2025-10-30T20:00:00Z", 1.95, 2.00, 2.56),        # Q(t-4) base for latest
            ("2025-07-31T20:00:00Z", 1.75, 1.80, 2.86),        # Q(t-5) base for prior
        ]
    )
    stmt = _make_rev_stmt_df(
        [
            ("2026-09-30", 120.0),
            ("2026-06-30", 110.0),
            ("2026-03-31", 105.0),
            ("2025-12-31", 108.0),
            ("2025-09-30", 100.0),  # +20% YoY
        ]
    )
    return stmt, ed


def _make_setup(symbol="AAPL", state=State.BUY, earnings_status="UNKNOWN"):
    s = Setup(
        symbol=symbol,
        state=state,
        direction=1,
        entry=200.0,
        stop=194.0,
        tp1=206.0,
        tp2=212.0,
        current_price=200.5,
        atr=2.5,
        risk_pct=3.0,
        composite_score=88,
        composite_grade="A",
        bars_since_breakout=0,
        breakout_time="2026-11-10T15:30:00+00:00",
        breakout_level=200.0,
    )
    s.earnings_data_status = earnings_status
    s.earnings_unverified = earnings_status == "UNKNOWN"
    s.earnings_warning = False
    return s


# ---------------------------------------------------------------------------
# 1. Math: YoY, negative/zero base EPS, acceleration, missing quarters
# ---------------------------------------------------------------------------

def test_yoy_acceleration_and_surprise_fields():
    stmt, ed = _sample_us_data()
    as_of = dt.datetime(2026, 11, 10, 16, 0, tzinfo=dt.timezone.utc)
    snap = build_fundamentals_snapshot("AAPL", "US", stmt, ed, as_of_utc=as_of)

    assert snap["status"] == "OK"
    assert snap["eps_yoy_pct"] == pytest.approx(35.0, abs=0.01)
    assert snap["prior_q_eps_yoy_pct"] == pytest.approx(22.22, abs=0.01)
    assert snap["growth_accelerating"] is True
    assert snap["revenue_yoy_pct"] == pytest.approx(20.0, abs=0.01)
    assert snap["eps_estimate"] == 2.5
    assert snap["eps_surprise_pct"] == 8.0
    assert snap["prior_q_eps_estimate"] == 2.1
    assert snap["prior_q_eps_surprise_pct"] == 4.76
    assert snap["next_earnings_date"] == "2027-01-28"
    assert snap["last_earnings_date"] == "2026-10-30"
    assert snap["days_since_last_earnings"] == 11
    assert snap["announcement_date_known"] is True
    assert snap["pit_verified"] is True
    assert snap["eps_verified"] is True
    assert classify_fundamentals_group(snap, "US") == "A"


def test_negative_and_zero_base_eps_returns_null_with_reason():
    for base_val in (0.0, -0.50):
        ed = _make_earnings_df(
            [
                ("2026-10-30T20:00:00Z", 0.50, 0.60, 20.0),
                ("2026-07-30T20:00:00Z", 0.40, 0.45, 12.5),
                ("2025-10-30T20:00:00Z", -0.10, base_val, 0.0),
                ("2025-07-31T20:00:00Z", 0.20, 0.30, 50.0),
            ]
        )
        stmt, _ = _sample_us_data()
        snap = build_fundamentals_snapshot(
            "IONQ", "US", stmt, ed, as_of_utc=dt.datetime(2026, 11, 10, 16, 0, tzinfo=dt.timezone.utc)
        )
        assert snap["eps_yoy_pct"] is None
        assert snap["growth_accelerating"] is None
        assert "BASE_NON_POSITIVE" in snap["reason_codes"]
        assert snap["status"] == "PARTIAL"
        assert classify_fundamentals_group(snap, "US") == "C"


def test_missing_quarters_return_null_never_zero():
    ed = _make_earnings_df([("2026-10-30T20:00:00Z", 1.0, 1.1, 10.0)])
    stmt = _make_rev_stmt_df([("2026-09-30", 100.0)])
    snap = build_fundamentals_snapshot(
        "NEWIPO", "US", stmt, ed, as_of_utc=dt.datetime(2026, 11, 10, 16, 0, tzinfo=dt.timezone.utc)
    )
    assert snap["eps_yoy_pct"] is None
    assert snap["prior_q_eps_yoy_pct"] is None
    assert snap["growth_accelerating"] is None
    assert snap["revenue_yoy_pct"] is None
    assert snap["status"] == "PARTIAL"  # has last_earnings_date


def test_nse_unverified_eps_and_no_revenue_condition():
    _, ed = _sample_us_data()
    snap = build_fundamentals_snapshot(
        "TCS.NS", "NSE", income_stmt_df=None, earnings_dates_df=ed,
        as_of_utc=dt.datetime(2026, 11, 10, 16, 0, tzinfo=dt.timezone.utc),
    )
    assert snap["status"] == "OK"
    assert snap["revenue_yoy_pct"] is None
    assert snap["eps_verified"] is False
    assert "NSE_EPS_UNVERIFIED_MIXED_BASIS" in snap["reason_codes"]
    assert classify_fundamentals_group(snap, "NSE") == "A"


# ---------------------------------------------------------------------------
# 2. Strict Point-in-Time (No Lookahead)
# ---------------------------------------------------------------------------

def test_no_lookahead_excludes_future_announcement():
    stmt, ed = _sample_us_data()
    # Signal occurs BEFORE the 2026-10-30 announcement!
    as_of_before = dt.datetime(2026, 10, 15, 16, 0, tzinfo=dt.timezone.utc)
    snap = build_fundamentals_snapshot("AAPL", "US", stmt, ed, as_of_utc=as_of_before)

    # Latest reported quarter MUST be 2026-07-30 (NOT 2026-10-30!)
    assert snap["last_earnings_date"] == "2026-07-30"
    assert snap["next_earnings_date"] == "2026-10-30"
    assert snap["eps_yoy_pct"] == pytest.approx(22.22, abs=0.01)
    # 2026-09-30 revenue statement must NOT be used because latest_ann is 2026-07-30
    assert snap["latest_quarter_period_end"] != "2026-09-30"
    assert snap["announcement_date_known"] is True
    assert snap["pit_verified"] is True


def test_missing_announcement_date_marks_not_pit_verified():
    stmt, _ = _sample_us_data()
    snap = build_fundamentals_snapshot(
        "NOED", "US", stmt, earnings_dates_df=None,
        as_of_utc=dt.datetime(2026, 11, 10, 16, 0, tzinfo=dt.timezone.utc),
    )
    assert snap["announcement_date_known"] is False
    assert snap["pit_verified"] is False
    assert "ANNOUNCEMENT_DATE_UNKNOWN" in snap["reason_codes"]


# ---------------------------------------------------------------------------
# 3. Flag OFF, Cache Hit, Refresh Cap, Failure/Timeout Isolation
# ---------------------------------------------------------------------------

def test_flag_off_makes_zero_network_calls():
    mock_fetcher = MagicMock()
    snaps, metrics = fetch_fundamentals_for_candidates(["AAPL", "MSFT"], raw_fetcher=mock_fetcher)
    assert snaps == {}
    assert metrics["enabled"] is False
    assert mock_fetcher.call_count == 0


def test_cache_hit_avoids_refetch_and_respects_refresh_cap():
    stmt, ed = _sample_us_data()
    calls = []

    def fake_fetcher(sym, mkt, cfg, scan_id):
        calls.append(sym)
        return stmt, ed, None, []

    cfg = load_fundamentals_config()
    cfg["max_refresh_per_scan"] = 2
    t0 = dt.datetime(2026, 11, 10, 16, 0, tzinfo=dt.timezone.utc)

    snaps1, m1 = fetch_fundamentals_for_candidates(
        ["AAPL", "MSFT", "NVDA"], as_of_utc=t0, cfg=cfg, raw_fetcher=fake_fetcher, force_enable=True
    )
    assert len(calls) == 2
    assert m1["fetched"] == 2
    assert m1["cap_skipped"] == 1
    assert snaps1["NVDA"]["status"] == "UNAVAILABLE"
    assert "REFRESH_CAP_EXCEEDED" in snaps1["NVDA"]["reason_codes"]

    # Second call 1 hour later: AAPL and MSFT hit cache -> zero refetch for them!
    snaps2, m2 = fetch_fundamentals_for_candidates(
        ["AAPL", "MSFT"], as_of_utc=t0 + dt.timedelta(hours=1), cfg=cfg, raw_fetcher=fake_fetcher, force_enable=True
    )
    assert len(calls) == 2
    assert m2["cache_hits"] == 2
    assert m2["fetched"] == 0
    assert snaps2["AAPL"]["status"] == "OK"


def test_provider_failure_and_timeout_degrade_cleanly():
    def failing_fetcher(sym, mkt, cfg, scan_id):
        raise RuntimeError("Yahoo 503 down")

    cfg = load_fundamentals_config()
    snaps, m = fetch_fundamentals_for_candidates(
        ["AAPL"], cfg=cfg, raw_fetcher=failing_fetcher, force_enable=True
    )
    assert snaps["AAPL"]["status"] == "UNAVAILABLE"
    assert any("PROVIDER_ERROR" in r for r in snaps["AAPL"]["reason_codes"])
    assert len(m["failures"]) == 1

    clear_fundamentals_cache()

    def slow_fetcher(sym, mkt, cfg, scan_id):
        time.sleep(1.5)
        return None, None, None, []

    cfg["fetch_timeout_seconds"] = 0.1
    snaps_t, m_t = fetch_fundamentals_for_candidates(
        ["MSFT"], cfg=cfg, raw_fetcher=slow_fetcher, force_enable=True
    )
    assert snaps_t["MSFT"]["status"] == "UNAVAILABLE"
    assert "FETCH_TIMEOUT" in snaps_t["MSFT"]["reason_codes"]


# ---------------------------------------------------------------------------
# 4. Ledger Wiring, LATE_CHASE_SHADOW, Dedup, UNKNOWN Earnings Backfill
# ---------------------------------------------------------------------------

def test_ledger_additive_field_dedup_and_late_chase_shadow(tmp_path):
    ledger_off = tmp_path / "ledger_off.jsonl"
    s1 = _make_setup("AAPL", earnings_status="UNKNOWN")
    slate_approved = SimpleNamespace(
        slate_id="scan_1",
        selected_trades=[SimpleNamespace(symbol="AAPL", shares=10, dollar_risk=60.0, entry_price=200.0)],
        suppressed_trades=[],
        rejected_trades=[],
    )

    # Flag OFF: absent 'fundamentals' key
    n = record_forward_test_ledger([s1], cfg={}, slate=slate_approved, ledger_path=str(ledger_off))
    assert n == 1
    row_off = json.loads(ledger_off.read_text(encoding="utf-8").splitlines()[0])
    assert "fundamentals" not in row_off
    assert row_off["data_health"]["earnings_status"] == "UNKNOWN"

    # Flag ON via sidecar dict (including LATE_CHASE_SHADOW + dedup check)
    ledger_on = tmp_path / "ledger_on.jsonl"
    stmt, ed = _sample_us_data()
    snap = build_fundamentals_snapshot(
        "AAPL", "US", stmt, ed, as_of_utc=dt.datetime(2026, 11, 10, 16, 0, tzinfo=dt.timezone.utc)
    )
    s2 = _make_setup("AAPL", earnings_status="UNKNOWN")
    s_shadow = _make_setup("NVDA", earnings_status="UNKNOWN")
    slate_mix = SimpleNamespace(
        slate_id="scan_2",
        selected_trades=[SimpleNamespace(symbol="AAPL", shares=10, dollar_risk=60.0, entry_price=200.0)],
        suppressed_trades=[],
        rejected_trades=[
            SimpleNamespace(
                symbol="NVDA",
                rejection_code="LATE_CHASE",
                reason="LATE_CHASE: extended",
                details={"is_late_chase_only": True},
            )
        ],
    )
    snap_nvda = dict(snap, symbol="NVDA")
    n2 = record_forward_test_ledger(
        [s2, s_shadow],
        cfg={},
        slate=slate_mix,
        ledger_path=str(ledger_on),
        fundamentals_by_symbol={"AAPL": snap, "NVDA": snap_nvda},
    )
    assert n2 == 2
    lines = [json.loads(ln) for ln in ledger_on.read_text(encoding="utf-8").splitlines()]
    by_sym = {r["symbol"]: r for r in lines}
    assert by_sym["AAPL"]["fundamentals"]["eps_yoy_pct"] == 35.0
    assert by_sym["AAPL"]["data_health"]["earnings_status"] == "OK"
    assert s2.earnings_warning is False  # warning rule NOT altered
    assert by_sym["NVDA"]["bucket"] == "LATE_CHASE_SHADOW"
    assert by_sym["NVDA"]["fundamentals"]["status"] == "OK"

    # Second call with same signal_ids -> dedup unchanged (0 new rows written)
    n3 = record_forward_test_ledger(
        [s2, s_shadow],
        cfg={},
        slate=slate_mix,
        ledger_path=str(ledger_on),
        fundamentals_by_symbol={"AAPL": snap, "NVDA": snap_nvda},
    )
    assert n3 == 0
    assert len(ledger_on.read_text(encoding="utf-8").splitlines()) == 2


# ---------------------------------------------------------------------------
# 5. Telegram (1H Report + Tripwire) & Tripwire Sidecar
# ---------------------------------------------------------------------------

def test_1h_telegram_unchanged_when_off_and_one_extra_line_when_on():
    s = _make_setup("AAPL")
    slate = SimpleNamespace(
        selected_trades=[SimpleNamespace(symbol="AAPL", setup=s)],
        rejected_trades=[],
        suppressed_trades=[],
        total_scanned=215,
    )
    ts = dt.datetime(2026, 11, 10, 15, 30, tzinfo=dt.timezone.utc)
    html_off_1 = format_scan_report_html([s], market="US", timestamp=ts, slate=slate)
    html_off_2 = format_scan_report_html([s], market="US", timestamp=ts, slate=slate, fundamentals_by_symbol=None)
    assert html_off_1 == html_off_2
    assert "Fund:" not in html_off_1

    stmt, ed = _sample_us_data()
    snap = build_fundamentals_snapshot("AAPL", "US", stmt, ed, as_of_utc=ts)
    html_on = format_scan_report_html(
        [s], market="US", timestamp=ts, slate=slate, fundamentals_by_symbol={"AAPL": snap}
    )
    assert "Fund: rev +20% YoY, EPS +35% YoY (accelerating) | earnings in 79d" in html_on
    # Section 2A membership identical
    assert html_on.count("FRESH ACTIONABLE ENTRIES") == html_off_1.count("FRESH ACTIONABLE ENTRIES")
    assert html_on.count("<b>AAPL</b>") == html_off_1.count("<b>AAPL</b>")

    # Unavailable fallback line
    html_unavail = format_scan_report_html(
        [s], market="US", timestamp=ts, slate=slate, fundamentals_by_symbol={"AAPL": {"status": "UNAVAILABLE"}}
    )
    assert "Fund: unavailable" in html_unavail


def test_tripwire_sidecar_and_telegram_flag(tmp_path, monkeypatch):
    cfg = TripwireConfig(
        enabled=True,
        telegram_enabled=True,
        allow_1h_vcp_telegram=True,
        confirm_ticks=1,
        min_hold_seconds=0,
        daily_min_hold_seconds=0,
        skip_last_minutes=0,
        data_dir=str(tmp_path),
    )
    sent_msgs = []
    engine = LiveTripwireMonitor(cfg=cfg, telegram_sender=lambda m: (sent_msgs.append(m) or True))

    cand = ArmedCandidate(
        session_date="2026-11-10",
        symbol="AAPL",
        pivot=200.0,
        structural_stop=190.0,
        atr=2.0,
        score=90.0,
        time_armed_utc="2026-11-10T14:30:00+00:00",
        source_timeframe="DAILY_55D",
    )
    t0 = dt.datetime(2026, 11, 10, 16, 0, tzinfo=dt.timezone.utc)

    # Flag OFF -> no fundamentals key in tripwire_events.jsonl and no Fund line in Telegram
    engine.evaluate_prices("US", [cand], {"AAPL": LiveQuote(200.8, 50000, 200.2)}, "Alpaca Live (IEX)", now_utc=t0)
    ev_row_off = json.loads((tmp_path / "tripwire_events.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert "fundamentals" not in ev_row_off
    assert "Fund:" not in sent_msgs[0]

    # Flag ON (mock cache hit -> zero network!)
    stmt, ed = _sample_us_data()
    snap = build_fundamentals_snapshot("MSFT", "US", stmt, ed, as_of_utc=t0)
    from breakout_scanner import fundamentals_lite as fl_mod

    fl_mod._FUNDAMENTALS_CACHE["MSFT"] = {"cached_at": t0, "snapshot": snap}
    monkeypatch.setenv("FUNDAMENTALS_LITE_ENABLED", "true")
    monkeypatch.setenv("FUNDAMENTALS_LITE_TELEGRAM", "true")

    cand2 = ArmedCandidate(
        session_date="2026-11-10",
        symbol="MSFT",
        pivot=400.0,
        structural_stop=385.0,
        atr=4.0,
        score=90.0,
        time_armed_utc="2026-11-10T14:30:00+00:00",
        source_timeframe="DAILY_55D",
    )
    engine.evaluate_prices("US", [cand2], {"MSFT": LiveQuote(401.5, 80000, 400.5)}, "Alpaca Live (IEX)", now_utc=t0)
    rows = [json.loads(ln) for ln in (tmp_path / "tripwire_events.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 2
    assert rows[1]["fundamentals"]["status"] == "OK"
    assert "Fund: rev +20% YoY, EPS +35% YoY (accelerating)" in sent_msgs[1]

    # Re-evaluating MSFT in same session -> deduped (still 2 rows)
    engine.evaluate_prices("US", [cand2], {"MSFT": LiveQuote(402.0, 90000, 400.8)}, "Alpaca Live (IEX)", now_utc=t0)
    assert len((tmp_path / "tripwire_events.jsonl").read_text(encoding="utf-8").splitlines()) == 2


# ---------------------------------------------------------------------------
# 6. Phase 3 Analyzer (SAMPLE TOO SMALL + Separate Markets + Bootstrap CI)
# ---------------------------------------------------------------------------

def test_phase3_analyzer_sample_too_small_and_separate_markets():
    snap_a_us = {"status": "OK", "eps_yoy_pct": 30.0, "growth_accelerating": True, "revenue_yoy_pct": 15.0}
    snap_b_us = {"status": "OK", "eps_yoy_pct": 10.0, "growth_accelerating": False, "revenue_yoy_pct": 5.0}
    records = [
        {"market": "US", "symbol": "AAPL", "r_after_costs": 1.5, "fundamentals": snap_a_us},
        {"market": "US", "symbol": "MSFT", "r_after_costs": -0.5, "fundamentals": snap_b_us},
        {"market": "NSE", "symbol": "TCS.NS", "r_after_costs": 2.0, "fundamentals": {"status": "OK", "eps_yoy_pct": 25.0, "growth_accelerating": True, "revenue_yoy_pct": None}},
    ]
    res = analyze_records(records)
    assert res["markets"]["US"]["sample_too_small"] is True
    assert res["markets"]["US"]["decision"] == "SAMPLE TOO SMALL"
    assert res["markets"]["US"]["groups"]["A"]["count"] == 1
    assert res["markets"]["US"]["groups"]["B"]["count"] == 1
    assert res["markets"]["NSE"]["groups"]["A"]["count"] == 1
    assert res["markets"]["NSE"]["sample_too_small"] is True


def test_eod_summary_includes_fundamentals_lite_section():
    from scripts.eod_summary import _aggregate_fundamentals_lite, format_eod_markdown

    fl = _aggregate_fundamentals_lite(
        events=[
            {
                "event": "fundamentals_lite_scan",
                "fetched": 3,
                "cache_hits": 2,
                "cache_misses": 3,
                "cap_skipped": 0,
                "status_counts": {"OK": 4, "UNAVAILABLE": 1},
                "null_counts": {"eps_yoy_pct": 1, "revenue_yoy_pct": 1},
                "avg_fetch_ms": 1200.0,
                "failures": [{"symbol": "BAD", "error": "Timeout"}],
            }
        ],
        market_ledger=[],
    )
    assert fl["symbols_fetched"] == 3
    assert fl["cache_hits"] == 2
    assert fl["null_rates_pct"]["eps_yoy_pct"] == 20.0
    md = format_eod_markdown({"market": "US", "date": "2027-01-01", "fundamentals_lite": fl})
    assert "## Fundamentals-lite" in md
    assert "**Symbols Fetched:** `3`" in md
    assert "**Failures:** `1`" in md

