"""Regression tests for the 5 P0 safeguards & execution-integrity fixes."""
from __future__ import annotations

from pathlib import Path
import time
from unittest.mock import MagicMock

import yaml

from breakout_scanner.models import Setup, State
from breakout_scanner.portfolio_guard import PositionSizer
from breakout_scanner.providers.yfinance_provider import YFinanceProvider
from breakout_scanner.rejection_gate import TradeRejectionGate
from breakout_scanner.risk import RiskEngine
from breakout_scanner.safeguards import ProductionSafeguards


def test_p0_1_docker_compose_does_not_override_kill_switch() -> None:
    """docker-compose.yml must never hardcode KILL_SWITCH=FALSE in `environment:` (which overrides .env)."""
    dc = yaml.safe_load(Path("docker-compose.yml").read_text(encoding="utf-8"))
    svc = dc["services"]["breakout-scanner"]
    env_entries = svc.get("environment", [])
    if isinstance(env_entries, list):
        keys = [str(item).split("=", 1)[0].strip() for item in env_entries]
    else:
        keys = list(env_entries.keys())
    assert "KILL_SWITCH" not in keys


def test_p0_2_missing_timestamp_fails_closed() -> None:
    """Missing, None, or <=0 timestamps must FAIL CLOSED when stale-data enforcement is enabled."""
    sg = ProductionSafeguards({"safeguards": {"enforce_stale_data": True, "max_stale_data_seconds": 600}})
    assert sg.check_stale_data("AAPL", None) is False
    assert sg.check_stale_data("AAPL", 0) is False
    assert sg.check_stale_data("AAPL", -10.0) is False

    s = Setup(symbol="AAPL", state=State.BUY, direction=1, entry=100.0, stop=98.0, risk_pct=2.0)
    assert sg.pre_trade_validation(s, current_capital=100_000.0, current_timestamp=None) is False
    assert "MISSING_TIMESTAMP" in (sg.last_rejection_reason or "")
    assert sg.pre_trade_validation(s, current_capital=100_000.0, current_timestamp=0.0) is False
    assert "MISSING_TIMESTAMP" in (sg.last_rejection_reason or "")

    # Fresh valid timestamp passes
    assert sg.pre_trade_validation(s, current_capital=100_000.0, current_timestamp=time.time()) is True

    # Explicitly disabling enforce_stale_data allows None timestamp (test/offline mode)
    sg_off = ProductionSafeguards({"safeguards": {"enforce_stale_data": False}})
    assert sg_off.check_stale_data("AAPL", None) is True
    assert sg_off.pre_trade_validation(s, current_capital=100_000.0, current_timestamp=None) is True


def test_p0_3_and_4_no_fabricated_volume_and_estimated_vs_real_spread(monkeypatch) -> None:
    """get_ticker_quote must never fabricate 100k volume and must distinguish real quotes from estimated spreads."""
    provider = YFinanceProvider()

    # Case A: Missing bid/ask & missing volume -> volume is None (NOT 100000.0!), spread marked ESTIMATED_SPREAD
    from types import SimpleNamespace
    mock_ticker_est = SimpleNamespace(
        fast_info=SimpleNamespace(last_price=150.0, bid=None, ask=None, last_volume=None, regular_market_volume=None)
    )
    monkeypatch.setattr("yfinance.Ticker", lambda sym: mock_ticker_est)

    q_est = provider.get_ticker_quote("NOQUOTE", fallback_price=150.0, atr=3.0)
    assert q_est["volume"] is None  # No fabricated 100,000 liquidity!
    assert q_est["is_estimated_spread"] is True
    assert q_est["quote_source"] == "ESTIMATED_SPREAD"
    assert q_est["estimated_spread_pct"] == q_est["spread_pct"]

    # Safeguards must reject when volume is None AND can optionally reject estimated spreads when strict
    sg = ProductionSafeguards({"safeguards": {"enforce_stale_data": False, "min_liquidity_volume": 10000}})
    s = Setup(symbol="NOQUOTE", state=State.BUY, direction=1, entry=150.0, stop=145.0, risk_pct=3.3)
    assert sg.pre_trade_validation(
        s, current_capital=100_000.0,
        bid=q_est["bid"], ask=q_est["ask"], volume=q_est["volume"],
        is_estimated_spread=q_est["is_estimated_spread"], quote_source=q_est["quote_source"],
    ) is False
    assert "MISSING_VOLUME" in (sg.last_rejection_reason or "")
    assert getattr(s, "is_estimated_spread", False) is True
    assert getattr(s, "quote_source", None) == "ESTIMATED_SPREAD"

    sg_strict = ProductionSafeguards({
        "safeguards": {"enforce_stale_data": False, "require_real_quote_spread": True, "min_liquidity_volume": 10000}
    })
    assert sg_strict.pre_trade_validation(
        s, current_capital=100_000.0,
        bid=q_est["bid"], ask=q_est["ask"], volume=50000.0,
        is_estimated_spread=True, quote_source="ESTIMATED_SPREAD",
    ) is False
    assert "ESTIMATED_SPREAD_REJECTED" in (sg_strict.last_rejection_reason or "")

    # Case B: Real Level-1 bid/ask + real volume -> REAL_QUOTE, is_estimated_spread=False
    mock_ticker_real = SimpleNamespace(
        fast_info=SimpleNamespace(last_price=150.0, bid=149.95, ask=150.05, last_volume=250000.0)
    )
    monkeypatch.setattr("yfinance.Ticker", lambda sym: mock_ticker_real)

    q_real = provider.get_ticker_quote("REALQUOTE")
    assert q_real["volume"] == 250000.0
    assert q_real["is_estimated_spread"] is False
    assert q_real["quote_source"] == "REAL_QUOTE"
    assert q_real["estimated_spread_pct"] is None
    assert sg_strict.pre_trade_validation(
        s, current_capital=100_000.0,
        bid=q_real["bid"], ask=q_real["ask"], volume=q_real["volume"],
        is_estimated_spread=q_real["is_estimated_spread"], quote_source=q_real["quote_source"],
    ) is True


def test_p0_5_stop_direction_validated_across_all_gates() -> None:
    """Inverted stops (Long stop >= entry; Short stop <= entry) must be rejected everywhere."""
    gate = TradeRejectionGate({"rejection_gate": {"enabled": True, "enforce_earnings_check": False}})
    sg = ProductionSafeguards({"safeguards": {"enforce_stale_data": False}})
    pg = PositionSizer(account_equity=100_000.0)
    rm = RiskEngine({"risk": {"max_stop_pct": 5.0, "min_stop_pct": 0.5, "risk_per_trade_pct": 1.0}})

    # Inverted LONG: entry=100, stop=102 (stop ABOVE entry!)
    bad_long = Setup(symbol="BADL", state=State.BUY, direction=1, entry=100.0, stop=102.0, tp1=104.0, risk_pct=2.0)
    rej_l = gate.evaluate_setup(bad_long)
    assert rej_l.approved is False
    assert rej_l.rejection_code == "INVALID_STOP_DIRECTION"
    assert sg.pre_trade_validation(bad_long, current_capital=100_000.0) is False
    assert "INVALID_STOP_DIRECTION" in (sg.last_rejection_reason or "")
    alloc_l = pg.calculate_size(entry=100.0, stop=102.0, direction=1, symbol="BADL")
    assert alloc_l.status == "REJECTED" and "INVALID_STOP_DIRECTION" in alloc_l.reason
    ok_rm_l, _, rsn_l = rm.validate_structural_risk(100.0, 102.0, direction=1)
    assert ok_rm_l is False and "INVALID_STOP_DIRECTION" in rsn_l
    assert rm.calculate_position_size(100_000.0, 100.0, 102.0, direction=1) == 0.0

    # Inverted SHORT: entry=100, stop=98 (stop BELOW entry!)
    bad_short = Setup(symbol="BADS", state=State.SELL, direction=-1, entry=100.0, stop=98.0, tp1=96.0, risk_pct=2.0)
    rej_s = gate.evaluate_setup(bad_short)
    assert rej_s.approved is False
    assert rej_s.rejection_code == "INVALID_STOP_DIRECTION"
    assert sg.pre_trade_validation(bad_short, current_capital=100_000.0) is False
    assert "INVALID_STOP_DIRECTION" in (sg.last_rejection_reason or "")
    alloc_s = pg.calculate_size(entry=100.0, stop=98.0, direction=-1, symbol="BADS")
    assert alloc_s.status == "REJECTED" and "INVALID_STOP_DIRECTION" in alloc_s.reason
    ok_rm_s, _, rsn_s = rm.validate_structural_risk(100.0, 98.0, direction=-1)
    assert ok_rm_s is False and "INVALID_STOP_DIRECTION" in rsn_s
    assert rm.calculate_position_size(100_000.0, 100.0, 98.0, direction=-1) == 0.0


def test_scheduler_retest_uses_fresh_retest_time_instead_of_old_breakout_time(tmp_path) -> None:
    """BUY · Retest must validate staleness against retest_time, not the 2-hour-old original breakout_time."""
    from datetime import datetime, timedelta, timezone
    from breakout_scanner.scheduler import SessionScheduler

    sched = SessionScheduler(
        cfg_path="config/profiles/us_production.yaml",
        watchlist_files=[],
        dedup_file=str(tmp_path / "dedup.json"),
        log_file=str(tmp_path / "sched.log"),
    )
    sched.portfolio_state.active_positions.clear()
    sched.send_telegram_alert = MagicMock(return_value=True)
    sched.load_symbols = MagicMock(return_value=["TENB"])
    sched.provider.get_ticker_quote = MagicMock(return_value={
        "symbol": "TENB", "last_price": 59.35, "bid": 59.30, "ask": 59.40,
        "volume": 250000.0, "spread_pct": 0.168, "quote_source": "REAL_QUOTE",
        "is_estimated_spread": False, "estimated_spread_pct": None,
    })

    now_dt = datetime.now(timezone.utc)
    s_retest = Setup(
        symbol="TENB",
        state=State.BUY,
        direction=1,
        entry=59.32,
        stop=58.06,
        current_price=59.35,
        risk_pct=2.12,
        composite_grade="A+",
        composite_score=90,
        tp1=60.58,
        tp2=61.84,
        bars_since_breakout=1,
        retest_confirmed=True,
        breakout_type="RETEST_HOLD",
        breakout_time=(now_dt - timedelta(hours=3)).isoformat(),  # Old original breakout bar
        retest_time=(now_dt - timedelta(minutes=2)).isoformat(),  # Fresh retest bar!
        friction_r=0.05,
    )
    sched.scanner.scan = MagicMock(return_value=[s_retest])

    res = sched.scan_and_alert()
    assert res["safeguards_rejected"] == 0
    assert res["actionable_trades"] == 1
