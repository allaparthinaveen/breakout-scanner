"""Comprehensive unit & lifecycle tests for daily_trend (S1/S2 Swing + S5 Monthly Core)."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from daily_trend.config import get_market_config
from daily_trend.data import drop_forming_daily_bar
from daily_trend.formatter import format_daily_eod_digest_html, format_scorecard_markdown
from daily_trend.indicators import compute_daily_indicators
from daily_trend.momentum_engine import compute_monthly_basket
from daily_trend.paper_ledger import DailyTrendPaperLedger
from daily_trend.swing_engine import evaluate_open_position_update, scan_eod_swing_candidates


def _make_uptrend_df(
    n: int = 260,
    start_price: float = 100.0,
    end_price: float = 180.0,
    breakout_last: bool = False,
    vol_base: float = 2_000_000.0,
    vol_last_mult: float = 1.0,
    noise: float = 0.005,
) -> pd.DataFrame:
    dates = pd.bdate_range("2025-01-02", periods=n)
    rng = np.random.default_rng(42)
    closes = np.linspace(start_price, end_price, n)
    # Keep last 20 bars flat near top so last bar can cleanly break above High20_Prev / High55_Prev
    if breakout_last:
        closes[-60:-1] = end_price * 0.96
        closes[-1] = end_price * 1.02
    opens = closes * (1.0 - noise * 0.3)
    highs = np.maximum(opens, closes) * (1.0 + noise)
    lows = np.minimum(opens, closes) * (1.0 - noise)
    vols = np.full(n, vol_base)
    vols[-1] = vol_base * vol_last_mult
    return pd.DataFrame(
        {"Open": opens, "High": highs, "Low": lows, "Close": closes, "Volume": vols},
        index=dates,
    )


def test_drop_forming_daily_bar_us_and_nse() -> None:
    dates = pd.DatetimeIndex(["2026-12-14", "2026-12-15"])
    df = pd.DataFrame({"Open": [10, 11], "High": [11, 12], "Low": [9, 10], "Close": [10.5, 11.5], "Volume": [100, 100]}, index=dates)

    # US: 14:00 ET = 19:00 UTC (session still open -> drop Dec 15)
    us_mid = drop_forming_daily_bar(df, "US", now_utc=datetime(2026, 12, 15, 19, 0, tzinfo=timezone.utc))
    assert len(us_mid) == 1
    assert str(us_mid.index[-1].date()) == "2026-12-14"

    # US: 16:15 ET = 21:15 UTC (session closed -> keep Dec 15)
    us_after = drop_forming_daily_bar(df, "US", now_utc=datetime(2026, 12, 15, 21, 15, tzinfo=timezone.utc))
    assert len(us_after) == 2

    # NSE: 14:00 IST = 08:30 UTC (open -> drop Dec 15)
    nse_mid = drop_forming_daily_bar(df, "NSE", now_utc=datetime(2026, 12, 15, 8, 30, tzinfo=timezone.utc))
    assert len(nse_mid) == 1

    # NSE: 15:45 IST = 10:15 UTC (closed -> keep Dec 15)
    nse_after = drop_forming_daily_bar(df, "NSE", now_utc=datetime(2026, 12, 15, 10, 15, tzinfo=timezone.utc))
    assert len(nse_after) == 2


def test_breakout_channel_is_strictly_shifted_no_lookahead() -> None:
    df = _make_uptrend_df(n=260, breakout_last=True)
    ind = compute_daily_indicators(df)
    # High20_Prev at last bar must equal max High of prior 20 bars, NOT including last bar's High
    expected_h20 = df["High"].iloc[-21:-1].max()
    assert abs(ind["High20_Prev"].iloc[-1] - expected_h20) < 1e-9
    assert ind["Close"].iloc[-1] > ind["High20_Prev"].iloc[-1]


def test_us_s1_and_nse_s2_eod_scans_and_regime_block() -> None:
    us_cfg = get_market_config("US")
    bench_bull = _make_uptrend_df(n=260, start_price=400.0, end_price=550.0)
    bench_bear = _make_uptrend_df(n=260, start_price=550.0, end_price=350.0)
    leader = _make_uptrend_df(n=260, start_price=100.0, end_price=200.0, breakout_last=True, vol_last_mult=1.8)
    low_vol_leader = _make_uptrend_df(n=260, start_price=100.0, end_price=200.0, breakout_last=True, vol_last_mult=0.8)

    # US S1 bull regime: leader passes (>=1.2x vol), low_vol_leader rejected
    reg, cands = scan_eod_swing_candidates(
        {"SPY": bench_bull, "NVDA": leader, "SLOW": low_vol_leader},
        us_cfg, equity=100_000.0, free_cash=100_000.0,
    )
    assert reg["swing_regime_bull"] is True
    assert [c.symbol for c in cands] == ["NVDA"]
    assert cands[0].suggested_shares > 0

    # US S1 bear regime: ZERO signals
    reg_b, cands_b = scan_eod_swing_candidates(
        {"SPY": bench_bear, "NVDA": leader}, us_cfg, equity=100_000.0, free_cash=100_000.0
    )
    assert reg_b["swing_regime_bull"] is False
    assert cands_b == []

    # NSE S2 Turtle: does NOT require volume spike, checks 55d breakout
    nse_cfg = get_market_config("NSE")
    nse_leader = _make_uptrend_df(n=260, start_price=500.0, end_price=1000.0, breakout_last=True, vol_base=1_000_000.0, vol_last_mult=0.9)
    reg_n, cands_n = scan_eod_swing_candidates(
        {"^NSEI": bench_bull, "HAL.NS": nse_leader}, nse_cfg, equity=1_000_000.0, free_cash=1_000_000.0
    )
    assert reg_n["swing_regime_bull"] is True
    assert [c.symbol for c in cands_n] == ["HAL.NS"]


def test_paper_ledger_gap_cap_fill_and_monotonic_trail(tmp_path: Path) -> None:
    db = str(tmp_path / "test_ledger.sqlite")
    ledger = DailyTrendPaperLedger(db)
    us_cfg = get_market_config("US")

    bench = _make_uptrend_df(n=260, start_price=400.0, end_price=550.0)
    ok_stock = _make_uptrend_df(n=260, start_price=100.0, end_price=200.0, breakout_last=True, vol_last_mult=1.8)
    gap_stock = _make_uptrend_df(n=260, start_price=100.0, end_price=200.0, breakout_last=True, vol_last_mult=1.8)

    # Day T: EOD scan queues both symbols
    _, cands = scan_eod_swing_candidates(
        {"SPY": bench, "OK": ok_stock, "GAP": gap_stock}, us_cfg, equity=100_000.0, free_cash=100_000.0
    )
    queued = ledger.queue_eod_signals(cands, us_cfg)
    assert len(queued) == 2

    # Day T+1 arrives: OK opens +0.5% (valid fill); GAP opens +5.0% (exceeds +2.5% cap -> SKIPPED_GAP!)
    next_day = ok_stock.index[-1] + pd.offsets.BDay(1)
    ok_c = float(ok_stock["Close"].iloc[-1])
    ok_next = pd.concat([
        ok_stock,
        pd.DataFrame({"Open": [ok_c * 1.005], "High": [ok_c * 1.04], "Low": [ok_c * 0.995], "Close": [ok_c * 1.03], "Volume": [2_500_000.0]}, index=[next_day]),
    ])
    gap_c = float(gap_stock["Close"].iloc[-1])
    gap_next = pd.concat([
        gap_stock,
        pd.DataFrame({"Open": [gap_c * 1.05], "High": [gap_c * 1.07], "Low": [gap_c * 1.04], "Close": [gap_c * 1.06], "Volume": [2_500_000.0]}, index=[next_day]),
    ])

    res1 = ledger.process_pending_and_open_swings({"SPY": bench, "OK": ok_next, "GAP": gap_next}, us_cfg)
    assert len(res1["filled_today"]) == 1
    assert res1["filled_today"][0]["symbol"] == "OK"
    assert len(res1["skipped_today"]) == 1
    assert res1["skipped_today"][0]["symbol"] == "GAP"
    assert res1["skipped_today"][0]["reason"] == "SKIPPED_GAP"

    # Day T+2 surges higher -> trailing stop MUST rise monotonically
    day2 = next_day + pd.offsets.BDay(1)
    ok_day2 = pd.concat([
        ok_next,
        pd.DataFrame({"Open": [ok_c * 1.03], "High": [ok_c * 1.15], "Low": [ok_c * 1.02], "Close": [ok_c * 1.14], "Volume": [3_000_000.0]}, index=[day2]),
    ])
    res2 = ledger.process_pending_and_open_swings({"SPY": bench, "OK": ok_day2}, us_cfg)
    assert len(res2["trail_updates"]) == 1
    upd = res2["trail_updates"][0]
    assert upd.new_stop >= upd.prev_stop
    assert upd.action in ("TRAIL_RAISED", "HOLD")


def test_monthly_s5_dual_regime_and_inverse_vol_weighting(tmp_path: Path) -> None:
    us_cfg = get_market_config("US")
    bench_full = _make_uptrend_df(n=260, start_price=400.0, end_price=550.0)
    bench_cash = _make_uptrend_df(n=260, start_price=550.0, end_price=350.0)

    # Half regime: above SMA200, below SMA50
    bench_half = _make_uptrend_df(n=260, start_price=350.0, end_price=550.0)
    bench_half.iloc[-1, bench_half.columns.get_loc("Close")] = float(bench_half["Close"].rolling(50).mean().iloc[-1]) * 0.97

    # Two stocks with realistic distinct annualized volatilities (~12% vs ~45%)
    low_vol = _make_uptrend_df(n=260, start_price=100.0, end_price=180.0, noise=0.004)
    low_vol["Close"] = low_vol["Close"] * (1.0 + 0.008 * np.sin(np.arange(260)))
    high_vol = _make_uptrend_df(n=260, start_price=100.0, end_price=180.0, noise=0.025)
    high_vol["Close"] = high_vol["Close"] * (1.0 + 0.03 * np.sin(np.arange(260)))

    plan_full = compute_monthly_basket({"SPY": bench_full, "LOWV": low_vol, "HIV": high_vol}, us_cfg, equity=100_000.0)
    assert plan_full.regime_label == "FULL_100%"
    assert abs(sum(p.target_weight_pct for p in plan_full.picks) - 100.0) < 0.2
    w_map = {p.symbol: p.target_weight_pct for p in plan_full.picks}
    assert w_map["LOWV"] > w_map["HIV"]  # Inverse-volatility weighting verified!

    plan_half = compute_monthly_basket({"SPY": bench_half, "LOWV": low_vol, "HIV": high_vol}, us_cfg, equity=100_000.0)
    assert plan_half.regime_label == "HALF_50%"
    assert abs(sum(p.target_weight_pct for p in plan_half.picks) - 50.0) < 0.2

    plan_cash = compute_monthly_basket({"SPY": bench_cash, "LOWV": low_vol}, us_cfg, equity=100_000.0, current_symbols=["LOWV"])
    assert plan_cash.regime_label == "CASH_0%"
    assert plan_cash.picks == []
    assert plan_cash.sells == ["LOWV"]

    # Test ledger monthly queue + execution + formatter
    ledger = DailyTrendPaperLedger(str(tmp_path / "m.sqlite"))
    ledger.queue_monthly_plan(plan_full, us_cfg)
    next_day = bench_full.index[-1] + pd.offsets.BDay(1)
    bench_next = pd.concat([bench_full, bench_full.iloc[[-1]].set_axis([next_day])])
    low_next = pd.concat([low_vol, low_vol.iloc[[-1]].set_axis([next_day])])
    hi_next = pd.concat([high_vol, high_vol.iloc[[-1]].set_axis([next_day])])
    ex = ledger.execute_pending_monthly_rebalance({"SPY": bench_next, "LOWV": low_next, "HIV": hi_next}, us_cfg)
    assert ex is not None
    assert ex["positions"] == 2

    sc = ledger.get_scorecard(us_cfg, {"SPY": bench_next, "LOWV": low_next, "HIV": hi_next})
    html = format_daily_eod_digest_html(us_cfg, {"as_of_date": "2026-12-15", "swing_regime_bull": True}, [], {}, sc, plan_full)
    md = format_scorecard_markdown([sc], "2026-12-15T15:00:00Z")
    assert "DAILY TREND EOD DIGEST" in html
    assert "S5_DUAL_VOLPARITY" in md


def test_runner_aborts_safely_on_empty_network_data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Network outage must NEVER queue a false CASH_0% monthly liquidation."""
    from daily_trend import runner

    monkeypatch.setattr(runner, "fetch_daily_universe", lambda cfg, symbols=None: {})
    ledger = DailyTrendPaperLedger(str(tmp_path / "net_fail.sqlite"))
    res = runner.run_market_eod("US", ledger=ledger, paper_mode=True, force_monthly=True)
    assert res.get("aborted_data_incomplete") is True
    st = ledger.get_monthly_state(get_market_config("US"))
    assert st["pending_plan"] is None

