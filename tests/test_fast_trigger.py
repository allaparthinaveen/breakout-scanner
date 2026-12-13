"""Unit tests for Workstream B (Fast-Trigger Shadow Module — isolated, no legacy suite)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import pandas as pd
import pytest

from fast_trigger import (
    ArmedCandidate,
    ArmedListStore,
    FastTriggerConfig,
    FastTriggerPoller,
    TriggerLogStore,
    build_armed_candidates,
    build_paired_comparison,
    compute_tod_rvol,
    drop_forming_candle,
    evaluate_trigger_outcome,
    evaluate_variants_for_candidate,
    format_comparison_markdown,
    is_in_hourly_scan_blackout,
)
from breakout_scanner.models import Setup, State

NY_TZ = ZoneInfo("America/New_York")


def test_b_forming_candle_strictly_dropped_no_lookahead():
    """Forming candle (bar_end > now_utc) MUST be dropped on 5m, 15m, and 1h."""
    idx = pd.date_range("2026-12-10 14:30:00", periods=4, freq="5min", tz="UTC")  # 09:30, 09:35, 09:40, 09:45 ET
    df = pd.DataFrame(
        {"Open": [100, 101, 102, 103], "High": [101, 102, 103, 105], "Low": [99, 100, 101, 102], "Close": [101, 102, 103, 105], "Volume": [1000] * 4},
        index=idx,
    )
    # At 14:43 UTC (09:43 ET): 14:30 (ends 14:35) and 14:35 (ends 14:40) are CLOSED; 14:40 (ends 14:45) & 14:45 are FORMING/FUTURE!
    now = datetime(2026, 12, 10, 14, 43, tzinfo=timezone.utc)
    closed = drop_forming_candle(df, timeframe_minutes=5, now_utc=now)
    assert len(closed) == 2
    assert closed.index[-1] == pd.Timestamp("2026-12-10 14:35:00", tz="UTC")


def test_b_time_of_day_rvol_and_cum_day_rvol_correct_zero_lookahead():
    """Time-of-day RVOL compares same HH:MM bar against prior sessions only (no future sessions)."""
    rows = []
    # 5 prior sessions (Dec 3..9): 09:30 vol=1000, 09:35 vol=2000; current session Dec 10: 09:30 vol=2000, 09:35 vol=6000
    prior_days = ["2026-12-03", "2026-12-04", "2026-12-07", "2026-12-08", "2026-12-09"]
    for d in prior_days:
        rows.append((pd.Timestamp(f"{d} 09:30:00", tz=NY_TZ).tz_convert("UTC"), 100, 101, 99, 100.5, 1000))
        rows.append((pd.Timestamp(f"{d} 09:35:00", tz=NY_TZ).tz_convert("UTC"), 100.5, 101, 100, 100.8, 2000))
    # Today Dec 10
    t_930 = pd.Timestamp("2026-12-10 09:30:00", tz=NY_TZ).tz_convert("UTC")
    t_935 = pd.Timestamp("2026-12-10 09:35:00", tz=NY_TZ).tz_convert("UTC")
    rows.append((t_930, 100, 101, 99.5, 100.8, 2000))
    rows.append((t_935, 100.8, 102, 100.5, 101.8, 6000))
    # Future session Dec 11 with giant volume (must be ignored!)
    rows.append((pd.Timestamp("2026-12-11 09:35:00", tz=NY_TZ).tz_convert("UTC"), 102, 103, 101, 102.5, 9999999))

    df = pd.DataFrame(rows, columns=["Timestamp", "Open", "High", "Low", "Close", "Volume"]).set_index("Timestamp")
    tod_rvol, cum_rvol = compute_tod_rvol(df, t_935, lookback_sessions=20)
    # Current 09:35 vol = 6000 vs prior mean 2000 -> 3.0x
    assert tod_rvol == pytest.approx(3.0, abs=1e-3)
    # Current cum vol through 09:35 = 2000 + 6000 = 8000 vs prior mean (1000+2000)=3000 -> 2.667x
    assert cum_rvol == pytest.approx(8000.0 / 3000.0, abs=1e-3)


def test_b_synthetic_breakout_variant_ordering_dedup_and_outcomes(tmp_path):
    """
    On a synthetic breakout:
      - T3 fires <= T2 <= T1 <= T0 (exact chronological close timestamps)
      - Re-evaluating produces zero duplicates (first fire per variant deduped)
      - Outcome filler computes +3/+6/+12/session_close R under 0.05% & 0.10% costs, MAE, MFE, failure flag
    """
    # Build 20 closed 5m bars on 2026-12-10 starting 09:30 ET (14:30 UTC):
    # Pivot = 100.0, Stop = 98.0, ATR = 2.0 -> T3 level = 100.20
    # Bar 0 (09:30, ends 09:35): below pivot (C=99.8)
    # Bar 1 (09:35, ends 09:40): High=100.30 (>=100.20 -> T3 fires!), Close=99.95 (below pivot -> T2 does NOT fire yet)
    # Bar 2 (09:40, ends 09:45): Close=100.50 (>100.0 -> T2 fires! 15m bar 09:30..09:45 also closes at 09:45 -> T1 fires!)
    # Bars 3..19 (09:45..11:10): trend up cleanly to 104.0; 1H bar 09:30..10:30 closes at 10:30 -> T0 fires!
    idx_5m = pd.date_range("2026-12-10 09:30:00", periods=20, freq="5min", tz=NY_TZ).tz_convert("UTC")
    o5 = [99.5, 99.8, 99.95] + [100.5 + 0.18 * i for i in range(17)]
    h5 = [99.9, 100.30, 100.60] + [100.8 + 0.18 * i for i in range(17)]
    l5 = [99.4, 99.7, 99.9] + [100.3 + 0.18 * i for i in range(17)]
    c5 = [99.8, 99.95, 100.50] + [100.65 + 0.18 * i for i in range(17)]
    v5 = [10000.0] * 20
    df_5m = pd.DataFrame({"Open": o5, "High": h5, "Low": l5, "Close": c5, "Volume": v5}, index=idx_5m)
    df_15m = df_5m.resample("15min").agg({"Open": "first", "High": "max", "Low": "min", "Close": "last", "Volume": "sum"}).dropna()
    df_1h = df_5m.resample("60min", offset="30min").agg({"Open": "first", "High": "max", "Low": "min", "Close": "last", "Volume": "sum"}).dropna()

    cand = ArmedCandidate(
        symbol="NVDA", session_date="2026-12-10", pivot=100.0, structural_stop=98.0,
        atr=2.0, score=88.0, time_armed_utc="2026-12-10T14:31:00+00:00",
    )

    # Evaluate at 09:41 ET (14:41 UTC): ONLY T3 should fire (Bar 2 hasn't closed yet -> NO lookahead!)
    early_now = pd.Timestamp("2026-12-10 09:41:00", tz=NY_TZ).tz_convert("UTC").to_pydatetime()
    early_evs = evaluate_variants_for_candidate(cand, bars_5m=df_5m, bars_15m=df_15m, bars_1h=df_1h, now_utc=early_now)
    assert [e.variant for e in early_evs] == ["T3"]
    assert early_evs[0].entry_price == pytest.approx(100.20, abs=1e-4)

    # Evaluate at 11:30 ET (16:30 UTC): all 4 variants fire, strictly ordered T3 <= T2 <= T1 <= T0
    late_now = pd.Timestamp("2026-12-10 11:30:00", tz=NY_TZ).tz_convert("UTC").to_pydatetime()
    all_evs = evaluate_variants_for_candidate(cand, bars_5m=df_5m, bars_15m=df_15m, bars_1h=df_1h, now_utc=late_now)
    by_v = {e.variant: e for e in all_evs}
    assert set(by_v.keys()) == {"T0", "T1", "T2", "T3"}
    assert by_v["T3"].trigger_close_ts_utc < by_v["T2"].trigger_close_ts_utc
    assert by_v["T2"].trigger_close_ts_utc <= by_v["T1"].trigger_close_ts_utc
    assert by_v["T1"].trigger_close_ts_utc < by_v["T0"].trigger_close_ts_utc

    # Dedup store: appending same events twice writes 4 then 0
    store = TriggerLogStore(str(tmp_path / "triggers.jsonl"))
    assert store.append_new(all_evs) == 4
    assert store.append_new(all_evs) == 0

    # Outcome filler + paired comparison report
    tr_dicts = store.load_all()
    outs = [evaluate_trigger_outcome(t, df_5m) for t in tr_dicts]
    assert all(o is not None for o in outs)
    for o in outs:
        assert "0.05%" in o["scenarios"] and "0.10%" in o["scenarios"]
        assert o["scenarios"]["0.05%"]["r_session_close"] > o["scenarios"]["0.10%"]["r_session_close"]
        assert o["failure_within_4_bars"] is False

    rep = build_paired_comparison(tr_dicts, outs)
    assert rep["paired_breakout_count"] == 1
    assert rep["sample_too_small"] is True
    md = format_comparison_markdown(rep)
    assert "SAMPLE TOO SMALL" in md
    assert "`T0`" in md and "`T3`" in md


def test_b_arming_blackout_and_kill_switch(tmp_path):
    # Arming: CONTRACTION armed, near-pivot (<1 ATR) armed, NSE ignored, >1 ATR ignored
    s_c = Setup(symbol="AAPL", state=State.CONTRACTION, resistance=200.0, support=195.0, current_price=198.0, atr=3.0, composite_score=82)
    s_near = Setup(symbol="MSFT", state=State.IDLE, resistance=400.0, support=392.0, current_price=398.5, atr=4.0, composite_score=75)
    s_far = Setup(symbol="FAR", state=State.IDLE, resistance=100.0, support=90.0, current_price=95.0, atr=2.0, composite_score=70)
    s_nse = Setup(symbol="TCS.NS", state=State.CONTRACTION, resistance=3000.0, support=2900.0, current_price=2980.0, atr=40.0, composite_score=85)

    armed = build_armed_candidates([s_c, s_near, s_far, s_nse], session_date="2026-12-10")
    assert {c.symbol for c in armed} == {"AAPL", "MSFT"}

    store = ArmedListStore(str(tmp_path / "armed.json"))
    store.save("2026-12-10", armed)
    assert len(store.load("2026-12-10")) == 2
    store.clear_session()
    assert store.load("2026-12-10") == []

    # Hourly scan blackout: scan_start 15:31:00 -> scan_end 15:32:00 + 60s = 15:33:00
    st = datetime(2026, 12, 10, 15, 31, 0, tzinfo=timezone.utc)
    en = datetime(2026, 12, 10, 15, 32, 0, tzinfo=timezone.utc)
    assert is_in_hourly_scan_blackout(datetime(2026, 12, 10, 15, 32, 30, tzinfo=timezone.utc), st, en, 60) is True
    assert is_in_hourly_scan_blackout(datetime(2026, 12, 10, 15, 33, 5, tzinfo=timezone.utc), st, en, 60) is False

    # Kill switch trips on elevated duration or 429 count
    cfg = FastTriggerConfig(enabled=True, kill_switch_max_scan_duration_s=90.0, kill_switch_max_429_count=2)
    poller = FastTriggerPoller(cfg)
    assert poller.check_health_kill_switch(hourly_scan_duration_s=50.0, hourly_scan_429_count=0) is False
    assert poller.check_health_kill_switch(hourly_scan_duration_s=125.0, hourly_scan_429_count=0) is True
    assert poller.kill_switch_tripped is True
