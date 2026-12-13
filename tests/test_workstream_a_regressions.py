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


def test_a2_effective_config_us_snapshot_and_collect_logs_hash_parity(tmp_path):
    """
    A2: US daemon_start snapshot shows min_auto_entry_score=80, max_stale_data_seconds=600,
    universe_size, all required keys, and exact config_hash parity with collect_logs/print_effective_config.
    """
    import json
    from pathlib import Path
    from breakout_scanner.run_logger import log_startup_snapshot
    from scripts.print_effective_config import get_effective_config

    us_cfg_path = "config/profiles/us_production.yaml"
    us_wl = "config/us_watchlist.txt"
    syms = [ln.split("#")[0].strip() for ln in Path(us_wl).read_text().splitlines() if ln.split("#")[0].strip()]

    log_startup_snapshot(
        market="US",
        config_path=us_cfg_path,
        watchlist_file=us_wl,
        symbols=syms,
        base_dir=str(tmp_path),
    )

    events_files = list(tmp_path.rglob("events.jsonl"))
    assert len(events_files) == 1
    ev = json.loads(events_files[0].read_text().splitlines()[0])
    assert ev["event"] == "daemon_start"
    eff = ev["effective_config"]
    assert eff["min_auto_entry_score"] == 80
    assert eff["confirmation_policy"]["enabled"] is True
    assert eff["max_stale_data_seconds"] == 600
    assert eff["shorts_enabled"] is False
    assert eff["universe_size"] == len(syms)
    assert "cost_model" in eff and "extension_tolerance" in eff

    # Parity with collect_logs -> get_effective_config
    cli_snap = get_effective_config(config_path=us_cfg_path, watchlist_file=us_wl)
    assert cli_snap["config_hash"] == ev["config_hash"]
    assert cli_snap["effective_config"]["min_auto_entry_score"] == 80
    assert cli_snap["effective_config"]["max_stale_data_seconds"] == 600
    assert cli_snap["effective_config"]["universe_size"] == len(syms)


def test_a3_scheduler_safeguard_demotion_reconciles_ledger_status(tmp_path, monkeypatch):
    """
    A3: Ledger write in slate.evaluate_setups happens BEFORE scheduler.py safeguard demotion.
    When safeguards demote a trade from selected_trades -> rejected_trades, ledger MUST sync
    its status from APPROVED -> REJECTED while preserving LATE_CHASE_SHADOW rows intact.
    """
    import json
    from pathlib import Path
    from unittest.mock import patch
    from breakout_scanner.scheduler import SessionScheduler
    from breakout_scanner.slate import ActionableSlate, PositionAllocation, RejectionRecord
    from breakout_scanner.audit_ledger import record_forward_test_ledger

    us_cfg_abs = str(Path("config/profiles/us_production.yaml").resolve())
    monkeypatch.chdir(tmp_path)
    (tmp_path / "logs").mkdir(parents=True, exist_ok=True)
    (tmp_path / "data").mkdir(parents=True, exist_ok=True)
    (tmp_path / "config").mkdir(parents=True, exist_ok=True)
    (tmp_path / "config" / "wl.txt").write_text("NVDA\nSLV\n")

    s_ok = _make_buy_setup("NVDA", score=92, grade="A+", fresh=True)
    s_lc = _make_buy_setup("SLV", score=88, grade="A", fresh=True)
    s_lc.current_price = 102.0

    sched = SessionScheduler(
        cfg_path=us_cfg_abs,
        watchlist_files=[str(tmp_path / "config" / "wl.txt")],
        dedup_file=str(tmp_path / "data" / "dedup.json"),
        log_file=str(tmp_path / "logs" / "scanner.log"),
        market_id="US",
    )
    sched.cfg = {
        "profile_name": "US Production",
        "risk": {"account_size": 100000.0, "max_spread_pct": 0.5, "min_liquidity_volume": 10000},
        "safeguards": {"enforce_stale_data": False, "max_spread_pct": 0.5, "min_liquidity_volume": 10000},
        "rejection_gate": {"enabled": True, "max_extension_pct": 1.0, "enforce_anti_chase": True},
        "portfolio_guard": {"enabled": True, "account_equity": 100000.0},
    }
    sched.safeguards.cfg = sched.cfg

    # Mock scanner.scan -> returns s_ok (passes slate) + s_lc (LATE_CHASE_SHADOW)
    sched.scanner.scan = MagicMock(return_value=[s_ok, s_lc])
    sched.scanner.flush_scan_logs = MagicMock()
    sched.portfolio_state.update_market_data = MagicMock(return_value=[])
    sched.portfolio_state.get_open_positions = MagicMock(return_value=[])
    sched.safeguards.check_kill_switch_triggers = MagicMock(return_value=False)
    sched.safeguards.check_daily_loss_limit = MagicMock(return_value=True)
    # Safeguards reject NVDA due to wide spread!
    sched.provider.get_ticker_quote = MagicMock(return_value={"bid": 95.0, "ask": 105.0, "volume": 50000})

    slate = ActionableSlate(
        slate_id="a3_test",
        timestamp="2026-12-10T16:01:00Z",
        profile_name="US Production",
        total_scanned=2,
        portfolio_equity=100000.0,
        max_daily_risk_pct=2.0,
        max_daily_dollar_risk=2000.0,
        selected_trades=[
            PositionAllocation(
                symbol="NVDA", shares=100, dollar_risk=220.0,
                entry_price=100.2, stop_loss=98.0, take_profit_1=104.0, take_profit_2=108.0,
                setup=s_ok,
            )
        ],
        rejected_trades=[
            RejectionRecord(
                symbol="SLV", rejection_code="LATE_CHASE",
                reason="LATE_CHASE: ext 2.0% vs tol 1.0%", setup=s_lc,
                details={"is_late_chase_only": True, "all_failed_codes": ["LATE_CHASE"]},
            )
        ],
    )

    def _fake_eval(setups, total_scanned=0, open_positions=None):
        record_forward_test_ledger(setups, sched.cfg, slate=slate, ledger_path="logs/forward_test_ledger.jsonl")
        return slate

    sched.pipeline.evaluate_setups = _fake_eval
    sched.send_telegram_alert = MagicMock(return_value=False)
    sched.scan_and_alert(force=True)

    rows = [json.loads(ln) for ln in (tmp_path / "logs" / "forward_test_ledger.jsonl").read_text().splitlines() if ln.strip()]
    by_sym = {r["symbol"]: r for r in rows}
    assert by_sym["SLV"]["bucket"] == "LATE_CHASE_SHADOW"
    # NVDA was demoted by safeguards -> ledger must reconcile status to REJECTED!
    assert by_sym["NVDA"]["status"] == "REJECTED"
    assert by_sym["NVDA"]["code"] == "SAFEGUARD_REJECTED"


def test_a5a_safeguards_rejects_missing_volume_no_synthetic_10000():
    """A5(a): Missing volume MUST reject explicitly, never invent 10000.0."""
    from breakout_scanner.safeguards import ProductionSafeguards

    sg = ProductionSafeguards({"safeguards": {"enforce_stale_data": False, "max_spread_pct": 0.5, "min_liquidity_volume": 10000}})
    s = _make_buy_setup("NVDA")
    ok = sg.pre_trade_validation(s, current_capital=100000.0, bid=100.15, ask=100.20, volume=None)
    assert ok is False
    assert sg.last_rejection_reason and "VOLUME" in sg.last_rejection_reason.upper()


def test_a5b_outcome_tracker_excludes_stale_and_hindsight_rows(tmp_path):
    """A5(b): Stale or hindsight ledger rows must NOT receive outcomes and must be excluded from stats."""
    import json
    import pandas as pd
    from breakout_scanner.outcome_tracker import evaluate_setup_outcome_from_df, update_ledger_outcomes

    dates = pd.date_range("2026-11-16 09:30:00", periods=10, freq="1h")
    df = pd.DataFrame({
        "Open": [100 + i for i in range(10)],
        "High": [101 + i for i in range(10)],
        "Low": [99 + i for i in range(10)],
        "Close": [100.5 + i for i in range(10)],
        "Volume": [100000] * 10,
    }, index=dates)

    # Case 1: Explicitly stale row
    stale_rec = {
        "signal_id": "STALE_1",
        "symbol": "AAPL",
        "direction": "BUY",
        "status": "APPROVED",
        "timestamp": "2026-11-16 10:31:00",
        "breakout_time": "2026-11-16 09:30:00",
        "data_health": {"stale_data": True},
        "price": {"entry": 100.5, "stop": 98.0, "tp1": 103.0, "tp2": 106.0},
    }
    out_stale = evaluate_setup_outcome_from_df(stale_rec, df)
    assert out_stale["status"] == "EXCLUDED_STALE_HINDSIGHT"
    assert out_stale["stale_or_hindsight"] is True
    assert out_stale["hypothetical_r"] is None

    # Case 2: Hindsight row (logged >24h after breakout bar)
    hindsight_rec = {
        "signal_id": "HIND_1",
        "symbol": "AAPL",
        "direction": "BUY",
        "status": "APPROVED",
        "timestamp": "2026-11-18 15:00:00",
        "breakout_time": "2026-11-16 09:30:00",
        "price": {"entry": 100.5, "stop": 98.0, "tp1": 103.0, "tp2": 106.0},
    }
    out_hind = evaluate_setup_outcome_from_df(hindsight_rec, df)
    assert out_hind["status"] == "EXCLUDED_STALE_HINDSIGHT"
    assert out_hind["stale_or_hindsight"] is True
    assert out_hind["hypothetical_r"] is None

    # Verify excluded from aggregate approved_count in update_ledger_outcomes
    ledger_p = tmp_path / "ledger.jsonl"
    outcomes_p = tmp_path / "outcomes.jsonl"
    ledger_p.write_text(json.dumps(stale_rec) + "\n" + json.dumps(hindsight_rec) + "\n")
    mock_prov = MagicMock()
    mock_prov.candles.return_value = df
    res = update_ledger_outcomes(str(ledger_p), str(outcomes_p), provider=mock_prov)
    assert res["metrics"]["approved_count"] == 0
    assert res["metrics"]["stale_hindsight_excluded_count"] == 2


def test_a5d_funnel_counts_strictly_monotonic(tmp_path):
    """A5(d): Scanner funnel counts must be strictly non-increasing across stages."""
    from datetime import datetime, timezone
    from breakout_scanner.scanner import MultiSymbolScanner

    scanner = MultiSymbolScanner(MagicMock(), cfg={"confirmation_policy": {"min_auto_entry_score": 80}})
    scanner.last_scan_stats = {
        "total": 3,
        "with_data": 3,
        "failed_symbols": [],
        "actual_start_dt": datetime.now(timezone.utc),
        "duration_s": 1.0,
        "observed_bar_starts": [],
    }
    # Craft tricky traces: sym1 has base_range=True but trend_sma50=False; sym2 has BUY with friction_pass=True but score<80
    scanner.last_symbol_traces = [
        {
            "symbol": "S1",
            "fetch": {"status": "OK"},
            "engine": {"all_gates": {"trend_sma50": False, "base_range": True}, "state_after": "CONTRACTION"},
            "enrich": {"is_fresh": False},
            "score": {"composite_score": 40},
            "gates/slate": {"status": "WATCHLIST", "friction_pass": True},
        },
        {
            "symbol": "S2",
            "fetch": {"status": "OK"},
            "engine": {"all_gates": {"trend_sma50": True, "base_range": True}, "state_after": "BUY"},
            "enrich": {"is_fresh": True},
            "score": {"composite_score": 65},  # < 80!
            "gates/slate": {"status": "SUPPRESSED", "code": "AWAITING_CONFIRMATION", "friction_pass": True},
        },
        {
            "symbol": "S3",
            "fetch": {"status": "OK"},
            "engine": {"all_gates": {"trend_sma50": True, "base_range": True}, "state_after": "BUY"},
            "enrich": {"is_fresh": True},
            "score": {"composite_score": 90},
            "gates/slate": {"status": "APPROVED", "friction_pass": True},
        },
    ]
    scanner.flush_symbol_traces(scan_id="test_mono", market="US", telegram_sent=False)
    fn = scanner.last_scan_summary["funnel_counts"]
    stages = [
        fn["with_data"],
        fn["trend_ok"],
        fn["base_ok"],
        fn["contraction"],
        fn["breakout"],
        fn["passed_quality"],
        fn["passed_friction"],
        fn["approved"],
    ]
    for a, b in zip(stages, stages[1:]):
        assert a >= b, f"Funnel not monotonic: {fn}"


def test_a5e_contraction_setup_never_gets_missing_structural_stop():
    """A5(e): Direct rejection_gate evaluation on CONTRACTION row must NOT emit MISSING_STRUCTURAL_STOP."""
    from breakout_scanner.rejection_gate import TradeRejectionGate

    gate = TradeRejectionGate({"rejection_gate": {"enabled": True}})
    s_cont = Setup(symbol="COIL", state=State.CONTRACTION, entry=None, stop=None)
    dec = gate.evaluate_setup(s_cont)
    assert dec.approved is True
    assert dec.rejection_code is None


def test_a6_eod_daily_health_check_pass_and_config_hash_fail(tmp_path):
    """
    A6: EOD summary generates a Daily Health Check with scan duration, completeness, 429s,
    Telegram delivery, funnel counts, approved/rejected/shadow counts, and PASS/FAIL lines
    for renderer-vs-slate consistency and config-hash match.
    """
    import json
    from scripts.eod_summary import generate_eod_summary, format_eod_markdown

    day_dir = tmp_path / "2026-12-10"
    day_dir.mkdir(parents=True, exist_ok=True)
    ledger_p = tmp_path / "forward_test_ledger.jsonl"

    # Matching config hash case -> PASS
    (day_dir / "events.jsonl").write_text(
        json.dumps({"event": "daemon_start", "market": "US", "config_hash": "abc123456789"}) + "\n"
        + json.dumps({"event": "telegram_send", "market": "US", "level": "INFO", "http_status": 200}) + "\n"
    )
    (day_dir / "scan_summary.jsonl").write_text(
        json.dumps({
            "scan_id": "s1", "market": "US", "start_delay_seconds": 1.2, "duration_s": 14.5,
            "completeness_pct": 99.5, "symbols_with_data": 214, "symbols_total": 215, "aborted": False,
            "funnel_counts": {"with_data": 214, "trend_ok": 80, "base_ok": 30, "contraction": 10, "breakout": 2, "passed_quality": 2, "passed_friction": 1, "approved": 1},
        }) + "\n"
    )
    (day_dir / "symbol_trace.jsonl").write_text(
        json.dumps({
            "scan_id": "s1", "market": "US", "symbol": "NVDA",
            "engine": {"state_after": "BUY", "all_gates": {"trend_sma50": True}},
            "score": {"composite_score": 92, "grade": "A+"},
            "gates/slate": {"status": "APPROVED", "code": "APPROVED_CANDIDATE"},
            "enrich": {"provisional": False, "earnings_unverified": False},
        }) + "\n"
    )
    ledger_p.write_text(
        json.dumps({
            "signal_id": "NVDA_1", "symbol": "NVDA", "profile_name": "US Production",
            "timestamp": "2026-12-10T15:31:00Z", "config_hash": "abc123456789",
            "status": "APPROVED", "bucket": "MAIN",
        }) + "\n"
        + json.dumps({
            "signal_id": "SLV_1", "symbol": "SLV", "profile_name": "US Production",
            "timestamp": "2026-12-10T15:31:00Z", "config_hash": "abc123456789",
            "status": "REJECTED", "bucket": "LATE_CHASE_SHADOW",
        }) + "\n"
    )

    summary = generate_eod_summary(market="US", date_str="2026-12-10", base_dir=str(tmp_path), ledger_path=str(ledger_p))
    hc = summary["health_check"]
    assert hc["avg_duration_s"] == 14.5
    assert hc["approved_count"] == 1
    assert hc["shadow_count"] == 1
    assert hc["renderer_vs_slate_consistency"] == "PASS"
    assert hc["config_hash_match"] == "PASS"

    md = format_eod_markdown(summary)
    assert "Daily Health Check" in md
    assert "**Renderer vs Slate Consistency:** `PASS`" in md
    assert "**Config Hash Match:** `PASS`" in md

    # Mismatched config hash -> FAIL
    (day_dir / "events.jsonl").write_text(
        json.dumps({"event": "daemon_start", "market": "US", "config_hash": "DIFFERENT999"}) + "\n"
    )
    summary_bad = generate_eod_summary(market="US", date_str="2026-12-10", base_dir=str(tmp_path), ledger_path=str(ledger_p))
    assert summary_bad["health_check"]["config_hash_match"] == "FAIL"
