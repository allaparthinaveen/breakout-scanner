"""Unit tests for Live Breakout Tripwire (US Alpaca + NSE Upstox, anti-wick, dedupe, live .env reload)."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from fast_trigger.armed import ArmedCandidate, build_armed_candidates
from fast_trigger.tripwire import (
    LiveTripwireMonitor,
    TripwireConfig,
    UpstoxInstrumentResolver,
    _read_fresh_env_value,
    fetch_upstox_live_prices,
    format_tripwire_telegram_html,
    save_armed_from_scan,
)


def _mock_setup(symbol: str, state: str, price: float, pivot: float, support: float, atr: float, score: float = 85.0):
    return SimpleNamespace(
        symbol=symbol,
        state=SimpleNamespace(value=state),
        current_price=price,
        entry=price,
        breakout_level=pivot,
        resistance=pivot,
        support=support,
        stop=round(support * 0.9975, 4),
        atr=atr,
        composite_score=score,
    )


def test_build_armed_candidates_supports_both_us_and_nse() -> None:
    setups = [
        _mock_setup("DIS", "CONTRACTION", 133.0, 134.0, 130.5, 2.0),
        _mock_setup("RELIANCE.NS", "CONTRACTION", 1230.0, 1240.0, 1210.0, 15.0),
        _mock_setup("BTC-USD", "CONTRACTION", 90000.0, 91000.0, 88000.0, 1500.0),
    ]
    us_armed = build_armed_candidates(setups, "2026-12-24", market="US")
    nse_armed = build_armed_candidates(setups, "2026-12-24", market="NSE")
    assert [c.symbol for c in us_armed] == ["DIS"]
    assert [c.symbol for c in nse_armed] == ["RELIANCE.NS"]


def test_anti_wick_two_tick_guard_and_session_dedupe(tmp_path: Path) -> None:
    sent_msgs = []
    cfg = TripwireConfig(
        enabled=True,
        telegram_enabled=True,
        allow_1h_vcp_telegram=True,
        confirm_ticks=2,
        min_hold_seconds=0,
        max_extension_pct=1.5,
        data_dir=str(tmp_path),
    )
    mon = LiveTripwireMonitor(cfg=cfg, telegram_sender=lambda m: (sent_msgs.append(m), True)[1])
    cand = ArmedCandidate(
        symbol="DIS", session_date="2026-12-24", pivot=134.0, structural_stop=130.5,
        atr=2.0, score=88.0, time_armed_utc="2026-12-24T15:31:00+00:00",
    )

    # Tick 1 above pivot -> armed streak = 1 (not fired yet)
    assert mon.evaluate_prices("US", [cand], {"DIS": 134.20}, "Alpaca Live (IEX)") == []
    assert len(sent_msgs) == 0

    # Tick 2 dips back below pivot -> fake wick! Streak resets to 0
    assert mon.evaluate_prices("US", [cand], {"DIS": 133.90}, "Alpaca Live (IEX)") == []
    assert len(sent_msgs) == 0

    # Tick 3 above pivot (+0.19% >= 0.15% min push) -> streak = 1
    assert mon.evaluate_prices("US", [cand], {"DIS": 134.25}, "Alpaca Live (IEX)") == []

    # Tick 4 still above pivot -> streak = 2 -> FIRES once + sends Telegram + logs JSONL!
    evs = mon.evaluate_prices("US", [cand], {"DIS": 134.35}, "Alpaca Live (IEX)")
    assert len(evs) == 1
    assert evs[0].symbol == "DIS"
    assert evs[0].live_price == 134.35
    assert len(sent_msgs) == 1
    assert "1H_VCP BREAKOUT — DIS" in sent_msgs[0]

    # Tick 5 higher -> strictly DEDUPED (no repeat Telegram!)
    assert mon.evaluate_prices("US", [cand], {"DIS": 135.00}, "Alpaca Live (IEX)") == []
    assert len(sent_msgs) == 1

    # Verify persisted JSONL event
    lines = (tmp_path / "tripwire_events.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["symbol"] == "DIS"


def test_max_extension_guard_blocks_late_gap_alert(tmp_path: Path) -> None:
    cfg = TripwireConfig(enabled=True, telegram_enabled=False, confirm_ticks=1, max_extension_pct=1.5, data_dir=str(tmp_path))
    mon = LiveTripwireMonitor(cfg=cfg)
    cand = ArmedCandidate(
        symbol="DIS", session_date="2026-12-24", pivot=134.0, structural_stop=130.5,
        atr=2.0, score=88.0, time_armed_utc="2026-12-24T15:31:00+00:00",
    )
    # $137.00 is +2.24% above $134.00 (> 1.5% cap) -> must NOT fire late chase alert!
    assert mon.evaluate_prices("US", [cand], {"DIS": 137.00}, "Alpaca Live (IEX)") == []


def test_live_dotenv_reload_without_daemon_restart(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("UPSTOX_ACCESS_TOKEN=token_day1\n", encoding="utf-8")
    assert _read_fresh_env_value(["UPSTOX_ACCESS_TOKEN"], env_path=str(env_file)) == "token_day1"

    # Simulate user updating EC2 .env next morning without restarting service
    env_file.write_text("UPSTOX_ACCESS_TOKEN=token_day2\n", encoding="utf-8")
    assert _read_fresh_env_value(["UPSTOX_ACCESS_TOKEN"], env_path=str(env_file)) == "token_day2"


def test_upstox_ltp_parsing_and_single_401_expiry_notice(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("UPSTOX_ACCESS_TOKEN=live_tok\n", encoding="utf-8")

    resolver = UpstoxInstrumentResolver(str(tmp_path / "inst.json"))
    (tmp_path / "inst.json").write_text(json.dumps({"RELIANCE": "NSE_EQ|INE002A01018"}), encoding="utf-8")

    # 1. Valid Upstox LTP response
    mock_ok = MagicMock(status_code=200)
    mock_ok.raise_for_status.return_value = None
    mock_ok.json.return_value = {
        "status": "success",
        "data": {
            "NSE_EQ:RELIANCE": {
                "last_price": 1245.5,
                "instrument_token": "NSE_EQ|INE002A01018",
            }
        },
    }
    monkeypatch.setattr("fast_trigger.tripwire.requests.get", lambda *a, **kw: mock_ok)
    prices, err = fetch_upstox_live_prices(["RELIANCE.NS"], resolver=resolver, env_path=str(env_file))
    assert err is None
    assert prices == {"RELIANCE.NS": 1245.5}

    # 2. Expired token (401) sends ONLY ONE Telegram reminder per NSE session
    (tmp_path / "upstox_nse_instruments.json").write_text(
        json.dumps({"RELIANCE": "NSE_EQ|INE002A01018"}), encoding="utf-8"
    )
    save_armed_from_scan(
        "NSE",
        [_mock_setup("RELIANCE.NS", "CONTRACTION", 1230.0, 1240.0, 1210.0, 15.0)],
        session_date="2026-12-24",
        data_dir=str(tmp_path),
    )
    mock_401 = MagicMock(status_code=401)
    monkeypatch.setattr("fast_trigger.tripwire.requests.get", lambda *a, **kw: mock_401)
    notices = []
    cfg = TripwireConfig(enabled=True, telegram_enabled=True, data_dir=str(tmp_path))
    mon = LiveTripwireMonitor(cfg=cfg, telegram_sender=lambda m: (notices.append(m), True)[1], env_path=str(env_file))

    from datetime import datetime, timezone
    test_now = datetime(2026, 12, 24, 6, 0, tzinfo=timezone.utc)  # 11:30 IST on 2026-12-24
    r1 = mon.poll_market_once("NSE", now_utc=test_now)
    r2 = mon.poll_market_once("NSE", now_utc=test_now)
    # Stale next-day poll must ignore prior-day armed file safely
    r_next_day = mon.poll_market_once("NSE", now_utc=datetime(2026, 12, 28, 6, 0, tzinfo=timezone.utc))
    assert r_next_day["armed"] == 0
    assert r1["error"] == "UPSTOX_TOKEN_EXPIRED_401"
    assert r2["error"] == "UPSTOX_TOKEN_EXPIRED_401"
    assert len(notices) == 1
    assert "UPSTOX TOKEN EXPIRED" in notices[0]


def test_contraction_without_atr_arms_and_broken_down_symbol_disarms(tmp_path: Path) -> None:
    # Mimics real engine.py CONTRACTION setup where atr and breakout_level may be None
    s_valid = SimpleNamespace(
        symbol="DIS",
        state=SimpleNamespace(value="CONTRACTION"),
        current_price=133.0,
        entry=None,
        breakout_level=None,
        resistance=134.0,
        support=130.5,
        stop=None,
        atr=None,
        composite_score=84.0,
    )
    # Already above pivot -> must NOT arm
    s_already_above = SimpleNamespace(
        symbol="OVER",
        state=SimpleNamespace(value="CONTRACTION"),
        current_price=135.0,
        entry=None,
        breakout_level=None,
        resistance=134.0,
        support=130.5,
        stop=None,
        atr=1.5,
        composite_score=84.0,
    )
    # Second valid symbol that breaks down next hour
    s_breaks_down = SimpleNamespace(
        symbol="WEAK",
        state=SimpleNamespace(value="CONTRACTION"),
        current_price=99.0,
        entry=None,
        breakout_level=None,
        resistance=100.0,
        support=97.0,
        stop=None,
        atr=1.0,
        composite_score=78.0,
    )

    n1 = save_armed_from_scan("US", [s_valid, s_already_above, s_breaks_down], "2026-12-28", data_dir=str(tmp_path))
    assert n1 == 2  # DIS & WEAK armed; OVER skipped

    from fast_trigger.armed import ArmedListStore
    from fast_trigger.tripwire import get_armed_store_path
    store = ArmedListStore(get_armed_store_path("US", str(tmp_path)))
    armed1 = {c.symbol: c for c in store.load("2026-12-28")}
    assert set(armed1.keys()) == {"DIS", "WEAK"}
    assert armed1["DIS"].pivot == round(134.0 * 1.001, 4)  # +0.10% buffer applied
    assert armed1["DIS"].atr > 0
    first_ts = armed1["DIS"].time_armed_utc

    # Next hour: WEAK broke down (no longer in CONTRACTION), DIS still coiled
    n2 = save_armed_from_scan("US", [s_valid], "2026-12-28", data_dir=str(tmp_path))
    assert n2 == 1
    armed2 = {c.symbol: c for c in store.load("2026-12-28")}
    assert set(armed2.keys()) == {"DIS"}  # WEAK cleanly disarmed!
    assert armed2["DIS"].time_armed_utc == first_ts  # Preserved original arm timestamp


def test_phoenixltd_stop_tightening_score_floor_min_push_and_rich_card(tmp_path: Path) -> None:
    """Reproduces Dec 28 PHOENIXLTD.NS (-7.1% stop bug), BHEL (score 54), and IOC (+0.01% kiss)."""
    phoenix = SimpleNamespace(
        symbol="PHOENIXLTD.NS",
        state=SimpleNamespace(value="CONTRACTION"),
        current_price=2318.0,
        entry=None,
        breakout_level=None,
        resistance=2322.60,
        support=2165.80,   # Deep -6.8% base low -> MUST tighten via 1.5*ATR!
        stop=None,
        atr=10.65,
        composite_score=85.0,
        htf_confirmed=True,
        htf_4h_confirmed=True,
        sector_name="NSE Market",
        sector_rs_pct=6.2,
        vdu_ratio=0.92,
        failed_breakouts_in_base=2,
    )
    bhel = SimpleNamespace(
        symbol="BHEL.NS",
        state=SimpleNamespace(value="CONTRACTION"),
        current_price=452.0,
        entry=None,
        breakout_level=None,
        resistance=454.05,
        support=438.85,
        stop=None,
        atr=4.5,
        composite_score=54.0,  # Below 70 score floor -> must be blocked!
    )
    ioc = SimpleNamespace(
        symbol="IOC.NS",
        state=SimpleNamespace(value="CONTRACTION"),
        current_price=146.20,
        entry=None,
        breakout_level=None,
        resistance=146.77,
        support=142.80,
        stop=None,
        atr=1.2,
        composite_score=74.0,
    )

    armed = build_armed_candidates([phoenix, bhel, ioc], "2026-12-28", market="NSE")
    by_sym = {c.symbol: c for c in armed}
    assert "PHOENIXLTD.NS" in by_sym
    # Stop MUST be ATR-tightened (~₹2307-2309, <1.5% risk), NOT raw -7.1% (₹2160)!
    ph = by_sym["PHOENIXLTD.NS"]
    risk_pct = (ph.pivot - ph.structural_stop) / ph.pivot * 100.0
    assert 0.70 <= risk_pct <= 1.50
    assert "Multi-TF (1D+4H)" in ph.context_summary

    from fast_trigger.tripwire import LiveQuote
    sent = []
    cfg = TripwireConfig(
        enabled=True, telegram_enabled=True, allow_1h_vcp_telegram=True, confirm_ticks=1,
        min_hold_seconds=0, min_extension_pct=0.15, max_extension_pct=1.5, min_score_to_alert=70.0,
        data_dir=str(tmp_path),
    )
    mon = LiveTripwireMonitor(cfg=cfg, telegram_sender=lambda m: (sent.append(m), True)[1])
    evs = mon.evaluate_prices(
        "NSE",
        armed,
        {
            "PHOENIXLTD.NS": LiveQuote(price=ph.pivot * 1.0020, volume=1_420_000, vwap=2318.40),
            "BHEL.NS": LiveQuote(price=by_sym["BHEL.NS"].pivot * 1.0030, volume=500_000, vwap=451.0),
            "IOC.NS": LiveQuote(price=by_sym["IOC.NS"].pivot * 1.0001, volume=200_000, vwap=146.5),  # +0.01% kiss!
        },
        provider_label="Upstox Live NSE",
    )
    # ONLY PHOENIXLTD.NS should fire (BHEL blocked by score<70, IOC blocked by +0.01% < 0.15% push!)
    assert [e.symbol for e in evs] == ["PHOENIXLTD.NS"]
    assert len(sent) == 1
    assert "IST | " in sent[0]
    assert "NSE exchange" in sent[0]
    assert "VWAP" in sent[0] and "Above ₹" in sent[0]
    assert "Multi-TF (1D+4H)" in sent[0]


def test_calibrated_score_monotonic_rejects_hair_trigger_and_dead_vol() -> None:
    from fast_trigger.armed import compute_calibrated_tripwire_score

    # Old scorer gave A+ (90+) to hair-trigger <=1.2% stop + dead VDU <=0.70 + 0 pierces -> calibrated MUST score LOW!
    inverted_trap = SimpleNamespace(
        htf_confirmed=False, htf_trend=0, htf_4h_confirmed=False,
        sector_rs_pct=-2.0, rs_trend="↘", vdu_ratio=0.55, failed_breakouts_in_base=0,
    )
    trap_score = compute_calibrated_tripwire_score(inverted_trap, pivot=100.0, stop=99.1)  # 0.9% hair-trigger stop
    assert trap_score < 20.0

    # High-scoring setup across all 5 frozen factors: 1D Bull + Positive RS + 2.5% Stop Room + Base Vol + 2 Pierces -> 100!
    strong_setup = SimpleNamespace(
        htf_confirmed=True, htf_trend=1, htf_4h_confirmed=True,
        sector_rs_pct=4.5, rs_trend="↗", vdu_ratio=0.95, failed_breakouts_in_base=2,
    )
    strong_score = compute_calibrated_tripwire_score(strong_setup, pivot=100.0, stop=97.5)  # 2.5% stop room
    assert strong_score >= 85.0
    assert strong_score > trap_score


def test_daily_55d_pivot_arming_and_gold_banner_live_trigger(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import numpy as np
    import pandas as pd
    from datetime import datetime, timezone
    from daily_trend.config import get_market_config
    from daily_trend.swing_engine import build_daily_pivot_armed_candidates
    from fast_trigger.tripwire import LiveQuote, load_fresh_daily_armed, save_daily_armed_candidates

    dates = pd.bdate_range("2025-06-01", periods=250)
    bench = pd.DataFrame({
        "Open": np.linspace(20000, 25000, 250),
        "High": np.linspace(20100, 25100, 250),
        "Low": np.linspace(19900, 24900, 250),
        "Close": np.linspace(20000, 25000, 250),
        "Volume": np.full(250, 1e8),
    }, index=dates)
    # Coiled leader sitting 1.5% below its 55-day High (3100)
    closes = np.linspace(2000, 3050, 250)
    highs = closes * 1.005
    highs[-10] = 3100.0  # 55-day high pivot = 3100.0; latest close = 3050 (1.6% below pivot)
    leader = pd.DataFrame({
        "Open": closes * 0.998,
        "High": highs,
        "Low": closes * 0.99,
        "Close": closes,
        "Volume": np.full(250, 500_000.0),
    }, index=dates)

    cfg = get_market_config("NSE")
    reg, armed_dicts = build_daily_pivot_armed_candidates({"^NSEI": bench, "GLENMARK.NS": leader}, cfg)
    assert reg["swing_regime_bull"] is True
    assert len(armed_dicts) == 1
    assert armed_dicts[0]["symbol"] == "GLENMARK.NS"
    assert armed_dicts[0]["pivot"] == 3100.0

    as_of = str(dates[-1].date())
    next_day = str((dates[-1] + pd.offsets.BDay(1)).date())
    assert save_daily_armed_candidates("NSE", armed_dicts, as_of_date=as_of, data_dir=str(tmp_path)) == 1
    loaded = load_fresh_daily_armed("NSE", today_local=next_day, data_dir=str(tmp_path))
    assert len(loaded) == 1
    assert loaded[0].source_timeframe == "DAILY_55D"
    # Too stale (> 5 days) -> ignored
    assert load_fresh_daily_armed("NSE", today_local="2027-06-01", data_dir=str(tmp_path)) == []

    # Verify gold banner fires on live cross > 3100 + 0.15%
    sent = []
    tw_cfg = TripwireConfig(
        enabled=True, telegram_enabled=True, confirm_ticks=1,
        daily_min_hold_seconds=0, min_extension_pct=0.15, data_dir=str(tmp_path),
    )
    mon = LiveTripwireMonitor(cfg=tw_cfg, telegram_sender=lambda m: (sent.append(m), True)[1])
    monkeypatch.setattr(
        "fast_trigger.tripwire.fetch_upstox_live_quotes",
        lambda syms, resolver, env_path=None: ({"GLENMARK.NS": LiveQuote(price=3110.0, volume=1_100_000, vwap=3095.0)}, None),
    )
    dt_next = datetime.strptime(next_day, "%Y-%m-%d").replace(hour=6, tzinfo=timezone.utc)
    res = mon.poll_market_once("NSE", now_utc=dt_next)
    assert res["fired"] == 1
    assert len(sent) == 1
    assert "DAILY_55D BREAKOUT — GLENMARK.NS" in sent[0]
    assert "20-day low trailing" in sent[0]


def test_shared_live_htf_trend_and_rs_20bar() -> None:
    import numpy as np
    from breakout_scanner.confluence import compute_live_htf_trend, compute_live_rs_20bar

    # Rising 60-day uptrend -> Close > SMA50 and SMA50[-1] > SMA50[-5]
    up = np.linspace(100.0, 150.0, 60)
    trend, conf, above = compute_live_htf_trend(up, direction=1)
    assert (trend, conf, above) == (1, True, True)

    # Flat/falling SMA50 even if last close pops slightly above -> NOT confirmed
    down = np.linspace(150.0, 100.0, 59).tolist() + [125.0]
    trend2, conf2, _ = compute_live_htf_trend(down, direction=1)
    assert conf2 is False
    assert trend2 == 0

    # 20-bar 1H RS: stock +10%, proxy +2% -> rs_delta == +8.0%, positive slope ↗
    stock_1h = np.linspace(100.0, 110.0, 25)
    proxy_1h = np.linspace(100.0, 102.0, 25)
    rs_delta, rs_slope, rs_trend = compute_live_rs_20bar(stock_1h, proxy_1h)
    assert rs_delta is not None and rs_delta > 5.0
    assert rs_slope is not None and rs_slope > 0.05
    assert rs_trend == "↗"


def test_phase4_logs_below_70_with_all_factors_and_backfills_outcomes(tmp_path: Path) -> None:
    import pandas as pd
    from datetime import datetime, timezone
    from fast_trigger.tripwire import LiveQuote, backfill_tripwire_outcomes

    low_setup = SimpleNamespace(
        symbol="WEAK.NS",
        state=SimpleNamespace(value="CONTRACTION"),
        current_price=199.0,
        entry=None,
        breakout_level=None,
        resistance=200.0,
        support=198.2,   # Tight ~1% stop -> low stop-room score
        stop=None,
        atr=1.2,
        htf_confirmed=False,
        htf_trend=0,
        htf_4h_confirmed=False,
        sector_rs_pct=-2.5,
        rs_trend="↘",
        vdu_ratio=0.55,
        failed_breakouts_in_base=0,
    )
    armed = build_armed_candidates([low_setup], "2026-12-28", market="NSE")
    assert len(armed) == 1
    assert armed[0].score < 70.0  # Below live alert threshold

    sent = []
    cfg = TripwireConfig(
        enabled=True, telegram_enabled=True, allow_1h_vcp_telegram=True, confirm_ticks=1,
        min_hold_seconds=0, min_extension_pct=0.15, max_extension_pct=1.5, min_score_to_alert=70.0,
        data_dir=str(tmp_path),
    )
    mon = LiveTripwireMonitor(cfg=cfg, telegram_sender=lambda m: (sent.append(m), True)[1])
    now_ist_1130 = datetime(2026, 12, 28, 6, 0, tzinfo=timezone.utc)  # 11:30 IST -> 240 mins to 15:30 close
    evs = mon.evaluate_prices(
        "NSE",
        armed,
        {"WEAK.NS": LiveQuote(price=armed[0].pivot * 1.003, volume=300_000, vwap=199.5)},
        provider_label="Upstox Live NSE",
        now_utc=now_ist_1130,
    )
    # Below-70 must NOT alert Telegram or return in alerted events...
    assert evs == []
    assert sent == []
    # ...BUT MUST be logged to tripwire_events.jsonl with alert_sent=False + all 5 factors + minutes_to_close!
    events_file = tmp_path / "tripwire_events.jsonl"
    rows = [json.loads(line) for line in events_file.read_text(encoding="utf-8").splitlines()]
    assert len(rows) == 1
    r = rows[0]
    assert r["symbol"] == "WEAK.NS"
    assert r["alert_sent"] is False
    assert r["source_timeframe"] == "1H_VCP"
    assert r["minutes_to_close"] == 240
    assert r["factor_htf_confirmed"] is False
    assert r["factor_sector_rs_pct"] == -2.5
    assert r["factor_vdu_ratio"] == 0.55
    assert r["factor_pierced_count"] == 0
    assert r["factor_risk_pct"] is not None

    # Verify nightly backfill: stays OPEN if stop/TP2 not hit within 3 bars, while next_day_open is separate!
    daily_df = pd.DataFrame(
        {
            "Open": [200.0, 202.0, 203.0, 204.0],
            "High": [202.0, 203.0, 204.0, 205.0],
            "Low": [199.5, 201.0, 202.0, 203.0],
            "Close": [201.5, 202.5, 203.5, 204.5],
        },
        index=pd.to_datetime(["2026-12-28", "2026-12-29", "2026-12-30", "2026-12-31"]),
    )
    updated = backfill_tripwire_outcomes(str(events_file), {"WEAK.NS": daily_df})
    assert updated == 1
    r2 = json.loads(events_file.read_text(encoding="utf-8").splitlines()[0])
    assert r2["next_day_open"] == 202.0
    assert r2["next_day_open_r_after_costs"] is not None
    assert r2["trade_status"] == "OPEN"
    assert r2["outcome_r_after_costs"] is None  # Still OPEN — NOT prematurely closed at next-day open!
    assert r2["outcome_model_version"] == "v2_stop_trail"


def test_1h_vcp_telegram_suppressed_by_default_while_logged_and_daily_55d_still_alerts(tmp_path: Path) -> None:
    sent = []
    # Default config: allow_1h_vcp_telegram=False (net negative across all 1H_VCP score buckets)
    cfg = TripwireConfig(
        enabled=True,
        telegram_enabled=True,
        confirm_ticks=1,
        min_hold_seconds=0,
        daily_min_hold_seconds=0,
        min_extension_pct=0.15,
        max_extension_pct=1.5,
        min_score_to_alert=70.0,
        data_dir=str(tmp_path),
    )
    assert cfg.allow_1h_vcp_telegram is False
    mon = LiveTripwireMonitor(cfg=cfg, telegram_sender=lambda m: (sent.append(m), True)[1])

    cand_1h = ArmedCandidate(
        symbol="AAPL", session_date="2026-12-29", pivot=200.0, structural_stop=195.0,
        atr=3.0, score=100.0, time_armed_utc="2026-12-29T15:31:00+00:00",
        source_timeframe="1H_VCP",
    )
    cand_55d = ArmedCandidate(
        symbol="MSFT", session_date="2026-12-29", pivot=400.0, structural_stop=380.0,
        atr=8.0, score=90.0, time_armed_utc="2026-12-29T00:00:00+00:00",
        source_timeframe="DAILY_55D",
    )
    evs = mon.evaluate_prices(
        "US",
        [cand_1h, cand_55d],
        {"AAPL": 200.50, "MSFT": 401.00},
        provider_label="Alpaca Live (IEX)",
    )
    # ONLY DAILY_55D alerts Telegram; 1H_VCP is suppressed even at score=100
    assert [e.symbol for e in evs] == ["MSFT"]
    assert len(sent) == 1
    assert "DAILY_55D BREAKOUT — MSFT" in sent[0]

    # BOTH are logged in tripwire_events.jsonl with accurate alert_sent flags
    rows = [json.loads(ln) for ln in (tmp_path / "tripwire_events.jsonl").read_text(encoding="utf-8").splitlines()]
    by_sym = {r["symbol"]: r for r in rows}
    assert set(by_sym.keys()) == {"AAPL", "MSFT"}
    assert by_sym["AAPL"]["alert_sent"] is False
    assert by_sym["MSFT"]["alert_sent"] is True


def test_backfill_daily_55d_stop_check_stays_open_trails_20d_low_and_recomputes_legacy(tmp_path: Path) -> None:
    import numpy as np
    import pandas as pd
    from fast_trigger.tripwire import backfill_tripwire_outcomes

    events_file = tmp_path / "tripwire_events.jsonl"

    # Row 1: Same-day stop hit on trigger day (Low <= initial_stop)
    ev_same_day_stop = {
        "market": "US", "session_date": "2026-11-02", "symbol": "STOPME",
        "pivot": 100.0, "live_price": 100.2, "structural_stop": 95.0,
        "source_timeframe": "DAILY_55D",
        # Simulate legacy broken backfill that ignored stop and used next-day open!
        "next_day_open": 98.0, "outcome_r_after_costs": -0.44,
    }
    # Row 2: Survives trigger day, trends up, stays OPEN, then later hits 20-day low trailing stop!
    ev_runner = {
        "market": "US", "session_date": "2026-11-02", "symbol": "RUNNER",
        "pivot": 100.0, "live_price": 100.2, "structural_stop": 94.0,
        "source_timeframe": "DAILY_55D",
        # Legacy broken backfill prematurely closed at next-day open!
        "next_day_open": 101.0, "outcome_r_after_costs": 0.12,
    }
    events_file.write_text(
        json.dumps(ev_same_day_stop) + "\n" + json.dumps(ev_runner) + "\n",
        encoding="utf-8",
    )

    # STOPME daily data: on trigger day 2026-11-02 Low drops to 94.0 (<= 95.0 stop!)
    dates_s = pd.bdate_range("2026-10-01", "2026-11-05")
    df_stopme = pd.DataFrame(
        {"Open": 100.0, "High": 101.0, "Low": 99.0, "Close": 100.0},
        index=dates_s,
    )
    df_stopme.loc["2026-11-02", "Low"] = 94.0
    df_stopme.loc["2026-11-03", "Open"] = 98.0

    # RUNNER daily data (Part 1): 20 prior bars + 5 post-entry rising bars (NO stop hit yet -> MUST stay OPEN!)
    dates_r1 = pd.bdate_range("2026-10-05", periods=25)  # 2026-11-02 is index 20
    lows_r1 = np.linspace(92.0, 114.0, 25)
    df_runner_open = pd.DataFrame(
        {"Open": lows_r1 + 1.0, "High": lows_r1 + 3.0, "Low": lows_r1, "Close": lows_r1 + 2.0},
        index=dates_r1,
    )
    df_runner_open.loc["2026-11-02", "Low"] = 99.0
    df_runner_open.loc["2026-11-03", "Open"] = 101.5

    # Pass 1: Recomputes BOTH legacy rows cleanly
    n1 = backfill_tripwire_outcomes(str(events_file), {"STOPME": df_stopme, "RUNNER": df_runner_open})
    assert n1 == 2
    rows1 = {r["symbol"]: r for r in (json.loads(l) for l in events_file.read_text(encoding="utf-8").splitlines())}

    # STOPME MUST be CLOSED via STOP_SAME_DAY with ~ -1.0R (NOT -0.44 from next-day open!)
    assert rows1["STOPME"]["trade_status"] == "CLOSED"
    assert rows1["STOPME"]["exit_reason"] == "STOP_SAME_DAY"
    assert rows1["STOPME"]["exit_date"] == "2026-11-02"
    assert rows1["STOPME"]["outcome_r_after_costs"] < -0.95
    assert rows1["STOPME"]["next_day_open"] == 98.0
    assert rows1["STOPME"]["next_day_open_r_after_costs"] is not None

    # RUNNER MUST stay OPEN (outcome_r_after_costs=None!) with next_day_open separate & current_stop trailed > 94.0!
    assert rows1["RUNNER"]["trade_status"] == "OPEN"
    assert rows1["RUNNER"]["outcome_r_after_costs"] is None
    assert rows1["RUNNER"]["next_day_open"] == 101.5
    assert rows1["RUNNER"]["next_day_open_r_after_costs"] is not None
    assert rows1["RUNNER"]["current_stop"] > 94.0
    assert rows1["RUNNER"]["unrealized_r_after_costs"] > 1.0

    # Pass 2: Append 20 more rising bars so 20-day low trails well above entry, then a breakdown bar hits trail!
    extra_dates = pd.bdate_range(dates_r1[-1] + pd.offsets.BDay(1), periods=21)
    extra_lows = np.full(21, 120.0)
    extra_lows[-1] = 110.0  # Final bar drops below 20-day low (120.0) -> triggers STOP_TRAIL_HIT!
    df_extra = pd.DataFrame(
        {"Open": 122.0, "High": 124.0, "Low": extra_lows, "Close": 121.0},
        index=extra_dates,
    )
    df_extra.iloc[-1, df_extra.columns.get_loc("Open")] = 121.0
    df_extra.iloc[-1, df_extra.columns.get_loc("Close")] = 112.0
    df_runner_closed = pd.concat([df_runner_open, df_extra])

    n2 = backfill_tripwire_outcomes(str(events_file), {"STOPME": df_stopme, "RUNNER": df_runner_closed})
    assert n2 == 1  # ONLY RUNNER updated; STOPME already CLOSED v2
    rows2 = {r["symbol"]: r for r in (json.loads(l) for l in events_file.read_text(encoding="utf-8").splitlines())}
    assert rows2["RUNNER"]["trade_status"] == "CLOSED"
    assert rows2["RUNNER"]["exit_reason"] == "STOP_TRAIL_HIT"
    assert rows2["RUNNER"]["exit_price"] == 120.0
    assert rows2["RUNNER"]["outcome_r_after_costs"] > 3.0  # Captured the +3R winner via 20-day low trail!


def test_five_alert_hygiene_fixes_iex_label_hold_time_atr_sizing_and_no_rank(tmp_path: Path) -> None:
    from datetime import datetime, timedelta, timezone
    from fast_trigger.tripwire import LiveQuote

    sent = []
    # Production defaults: daily_min_hold_seconds=300 (5 min acceptance), confirm_ticks=2
    cfg = TripwireConfig(
        enabled=True,
        telegram_enabled=True,
        confirm_ticks=2,
        daily_min_hold_seconds=300,
        min_extension_pct=0.15,
        max_extension_pct=1.5,
        data_dir=str(tmp_path),
    )
    mon = LiveTripwireMonitor(cfg=cfg, telegram_sender=lambda m: (sent.append(m), True)[1])
    cand = ArmedCandidate(
        symbol="NVDA",
        session_date="2026-12-29",
        pivot=150.0,
        structural_stop=135.0,  # ~10% wide trend stop
        atr=6.0,
        score=99.0,
        time_armed_utc="2026-12-29T00:00:00+00:00",
        context_summary="RS60 +24.0% ↗ · 1D > 50 > 200 SMA · SPY Bull",
        source_timeframe="DAILY_55D",
    )
    t0 = datetime(2026, 12, 29, 14, 45, 0, tzinfo=timezone.utc)
    q = {"NVDA": LiveQuote(price=150.60, volume=7100.0, vwap=150.10)}  # +0.40% = 0.10xATR

    # Tick 1 at t0 -> starts hold timer, must NOT fire
    assert mon.evaluate_prices("US", [cand], q, "Alpaca Live (IEX)", now_utc=t0) == []
    # Tick 2 at t0 + 60s -> 2 ticks reached, but only 60s < 300s -> MUST NOT fire!
    assert mon.evaluate_prices("US", [cand], q, "Alpaca Live (IEX)", now_utc=t0 + timedelta(seconds=60)) == []
    # Dip below pivot at t0 + 120s -> resets hold timer cleanly!
    assert mon.evaluate_prices("US", [cand], {"NVDA": LiveQuote(price=149.90, volume=7200.0, vwap=150.0)}, "Alpaca Live (IEX)", now_utc=t0 + timedelta(seconds=120)) == []
    # Re-breaks above at t0 + 180s -> new hold timer starts at t0 + 180s
    assert mon.evaluate_prices("US", [cand], q, "Alpaca Live (IEX)", now_utc=t0 + timedelta(seconds=180)) == []
    # At t0 + 360s (only 180s since re-break < 300s) -> still MUST NOT fire!
    assert mon.evaluate_prices("US", [cand], q, "Alpaca Live (IEX)", now_utc=t0 + timedelta(seconds=360)) == []
    # At t0 + 480s (exact 300s since re-break) -> FIRES!
    evs = mon.evaluate_prices("US", [cand], q, "Alpaca Live (IEX)", now_utc=t0 + timedelta(seconds=480))
    assert len(evs) == 1
    assert evs[0].hold_seconds == 300
    assert evs[0].extension_atr == 0.10
    assert evs[0].max_size_pct_at_1pct_risk is not None and 9.0 <= evs[0].max_size_pct_at_1pct_risk <= 10.5

    assert len(sent) == 1
    msg = sent[0]
    # 1. Partial IEX feed labeled honestly (never pretends to be consolidated Day Vol)
    assert "IEX partial" in msg
    assert "VWAP" in msg and "Above $" in msg and "(IEX)" in msg and "PASS" in msg
    assert "<b>Confirmation</b>\n<pre>" in msg
    # 2. Time-based acceptance shown clearly
    assert "5m 00s hold" in msg
    # 3. ATR-relative extension shown
    assert "+0.10 × ATR" in msg
    # 4. Position sizing for wide stop shown in Risk management block
    assert "Risk management" in msg and "Max alloc @ 1% risk" in msg
    # 5. Misleading 99/100 conviction badge removed on DAILY_55D!
    assert "99/100" not in msg and "Rank:" not in msg


def test_skip_last_15_minutes_suppresses_telegram_but_keeps_first_15_mins_and_logs(tmp_path: Path) -> None:
    from datetime import datetime, timezone
    from fast_trigger.tripwire import LiveQuote

    sent = []
    cfg = TripwireConfig(
        enabled=True,
        telegram_enabled=True,
        allow_1h_vcp_telegram=True,
        confirm_ticks=1,
        min_hold_seconds=0,
        daily_min_hold_seconds=0,
        skip_last_minutes=15,
        min_extension_pct=0.15,
        max_extension_pct=1.5,
        data_dir=str(tmp_path),
    )
    mon = LiveTripwireMonitor(cfg=cfg, telegram_sender=lambda m: (sent.append(m), True)[1])

    # 1. Final 15 mins of NSE (15:20 IST = 09:50 UTC -> 10 mins to 15:30 close): SUPPRESSED on Telegram, STILL LOGGED!
    c_late = ArmedCandidate(
        symbol="PRESTIGE.NS", session_date="2026-12-30", pivot=1690.0, structural_stop=1665.0,
        atr=12.0, score=90.0, time_armed_utc="2026-12-30T09:00:00+00:00", source_timeframe="1H_VCP",
    )
    t_late = datetime(2026, 12, 30, 9, 50, 0, tzinfo=timezone.utc)  # 15:20 IST (10m to close)
    evs_late = mon.evaluate_prices(
        "NSE", [c_late], {"PRESTIGE.NS": LiveQuote(price=1696.0, volume=500_000, vwap=1692.0)},
        "Upstox Live NSE", now_utc=t_late,
    )
    assert evs_late == []
    assert sent == []

    # 2. First 15 mins of NSE (09:26 IST = 03:56 UTC -> 364 mins to close): ALLOWED (still observing first 15m!)
    c_open = ArmedCandidate(
        symbol="SONACOMS.NS", session_date="2026-12-30", pivot=1016.0, structural_stop=952.0,
        atr=25.0, score=90.0, time_armed_utc="2026-12-30T00:00:00+00:00", source_timeframe="DAILY_55D",
    )
    t_open = datetime(2026, 12, 30, 3, 56, 0, tzinfo=timezone.utc)  # 09:26 IST
    evs_open = mon.evaluate_prices(
        "NSE", [c_open], {"SONACOMS.NS": LiveQuote(price=1020.5, volume=374_000, vwap=1014.5)},
        "Upstox Live NSE", now_utc=t_open,
    )
    assert [e.symbol for e in evs_open] == ["SONACOMS.NS"]
    assert len(sent) == 1

    # Verify BOTH are logged in tripwire_events.jsonl with accurate alert_sent & minutes_to_close
    rows = {r["symbol"]: r for r in (json.loads(l) for l in (tmp_path / "tripwire_events.jsonl").read_text(encoding="utf-8").splitlines())}
    assert rows["PRESTIGE.NS"]["alert_sent"] is False
    assert rows["PRESTIGE.NS"]["minutes_to_close"] == 10
    assert rows["SONACOMS.NS"]["alert_sent"] is True
    assert rows["SONACOMS.NS"]["minutes_to_close"] == 364




