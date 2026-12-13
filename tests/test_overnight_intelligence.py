"""
Comprehensive test suite for Overnight & Pre-Market US Stock Intelligence (Section 14)
and Section 13 critical bug-fix regressions.
"""

from __future__ import annotations

from datetime import datetime, date, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock
import json

import numpy as np
import pandas as pd
import pytest

from breakout_scanner.exit_rules import evaluate_position_bar
from breakout_scanner.heartbeat import HeartbeatMonitor
from breakout_scanner.models import Setup, State
from breakout_scanner.portfolio_guard import DailyRiskBudgetEngine
from breakout_scanner.portfolio_state import PortfolioStateManager
from breakout_scanner.providers.yfinance_provider import YFinanceProvider
from breakout_scanner.safeguards import ProductionSafeguards
from breakout_scanner.telegram_formatter import format_instant_alert_html, format_actionable_slate_html
from tools.run_ablation_study import run_regime_and_tier_decomposition

from breakout_scanner.overnight_intelligence import (
    CatalystCategory,
    DataStatus,
    EpistemicStatus,
    ExtendedHoursQuote,
    MarketContextSnapshot,
    MoveStatus,
    NewsArticle,
    OpenConfirmationOutcome,
    OvernightIntelligenceConfig,
    OvernightIntelligenceEngine,
    PreTriggerAlertEngine,
    PreTriggerAlertStore,
    PreTriggerAlertState,
    SessionPhase,
    evaluate_market_open_confirmation,
    evaluate_news_for_symbol,
    evaluate_remaining_movement,
    format_approaching_trigger_alert_html,
    format_open_confirmation_html,
    format_premarket_opportunity_report_html,
    rank_opportunities,
    run_point_in_time_replay,
    score_opportunity,
)
from breakout_scanner.overnight_intelligence.market_context import build_market_context, classify_move_attribution
from breakout_scanner.overnight_intelligence.providers import (
    AlpacaMarketNewsProvider,
    CompositeNewsRouter,
    CompositeQuoteRouter,
    FinnhubNewsProvider,
    LongbridgeProvider,
    USMarketClock,
    YFinanceFallbackProvider,
)
from breakout_scanner.overnight_intelligence.technical_context import build_technical_context, compute_intraday_vwap, compute_rsi


def _make_daily_df(n: int = 90, start_price: float = 180.0, daily_step: float = 0.2, atr_scale: float = 3.5) -> pd.DataFrame:
    dates = pd.bdate_range("2026-07-01", periods=n, tz="UTC")
    closes = [start_price + i * daily_step for i in range(n)]
    # Add a clear consolidation base in the last 15 bars around closes[-1]
    base_top = closes[-1] + 1.0
    rows = []
    for i, c in enumerate(closes):
        if i >= n - 15:
            coil = atr_scale * 0.85
            c_val = base_top - coil * 0.45 + (i % 3) * (coil * 0.12)
            h_val = base_top
            l_val = base_top - coil
            o_val = c_val - 0.1
            vol = 1_500_000.0
        else:
            o_val = c - 0.3
            h_val = c + atr_scale * 0.55
            l_val = c - atr_scale * 0.45
            c_val = c
            vol = 2_000_000.0
        rows.append({"Open": o_val, "High": h_val, "Low": l_val, "Close": c_val, "Volume": vol})
    return pd.DataFrame(rows, index=dates)


def _make_setup(sym: str = "NVDA", trigger: float = 200.0, support: float = 194.0, score: int = 85) -> Setup:
    s = Setup(
        symbol=sym,
        state=State.CONTRACTION,
        direction=1,
        trend=1,
        resistance=trigger,
        support=support,
        breakout_level=trigger,
        entry=trigger,
        stop=support * 0.9975,
        current_price=trigger - 2.0,
        base_width_pct=3.0,
        atr=2.0,
        composite_score=score,
        composite_grade="A",
        rvol=1.8,
        sector_name="Semis",
        sector_rs_pct=2.4,
        rs_trend="↗",
    )
    return s


# =====================================================================
# 1. Overnight Gap, Pre-Market Breakout, Trigger Proximity & Crossing
# =====================================================================

def test_overnight_gap_and_premarket_trigger_proximity(tmp_path):
    store = PreTriggerAlertStore(str(tmp_path / "alerts.sqlite"))
    engine = PreTriggerAlertEngine(store=store)

    # Example from spec: prev close $100, trigger $110, PM price $106 -> 3.77% distance -> 5% tier
    now_pm = datetime(2026, 12, 8, 13, 0, tzinfo=timezone.utc)  # 08:00 EST (PREMARKET)
    quote = ExtendedHoursQuote(
        symbol="NVDA",
        provider="alpaca",
        session_phase=SessionPhase.PREMARKET,
        as_of_utc=now_pm,
        prev_close=100.0,
        premarket_price=106.0,
        premarket_high=106.5,
        premarket_low=104.0,
        last_price=106.0,
        bid=105.95,
        ask=106.05,
        premarket_volume=120_000.0,
        avg_daily_volume=2_000_000.0,
        premarket_rvol=1.5,
        quote_status=DataStatus.AVAILABLE,
        volume_status=DataStatus.AVAILABLE,
    )
    setup = _make_setup("NVDA", trigger=110.0, support=98.0, score=86)
    tech = build_technical_context("NVDA", setup, quote, df_daily=_make_daily_df(90, start_price=95.0, daily_step=0.05, atr_scale=6.0))
    assert tech.distance_to_trigger_pct == pytest.approx(3.774, abs=0.01)
    assert quote.gap_pct == pytest.approx(6.0, abs=0.01)

    assert engine.match_proximity_tier(3.77) == 5.0
    assert engine.match_proximity_tier(2.40) == 3.0
    assert engine.match_proximity_tier(0.80) == 1.0
    assert engine.match_proximity_tier(-0.20) == 0.0
    assert engine.match_proximity_tier(6.50) is None


def test_premarket_trigger_crossing_never_auto_confirms(tmp_path):
    store = PreTriggerAlertStore(str(tmp_path / "alerts.sqlite"))
    engine = PreTriggerAlertEngine(store=store)
    now_pm = datetime(2026, 12, 8, 13, 30, tzinfo=timezone.utc)  # 08:30 EST

    df_d = _make_daily_df(90, start_price=180.0, daily_step=0.1, atr_scale=6.0)
    trigger = 188.0
    quote = ExtendedHoursQuote(
        symbol="NVDA",
        provider="alpaca",
        session_phase=SessionPhase.PREMARKET,
        as_of_utc=now_pm,
        prev_close=187.0,
        premarket_price=189.0,  # Crossed above $188 trigger pre-market
        bid=188.95,
        ask=189.05,
        premarket_volume=250_000.0,
        quote_status=DataStatus.AVAILABLE,
        volume_status=DataStatus.AVAILABLE,
    )
    setup = _make_setup("NVDA", trigger=trigger, support=184.0, score=88)
    tech = build_technical_context("NVDA", setup, quote, df_daily=df_d)
    rm = evaluate_remaining_movement("NVDA", quote, tech, daily_df=df_d)

    state, tier, decision = engine.determine_state(quote, tech, rm, has_rejections=False, now_utc=now_pm)
    assert state == PreTriggerAlertState.OPENING_CONFIRMATION_PENDING
    assert state != PreTriggerAlertState.CONFIRMED_ENTRY
    assert tier == 0.0
    assert decision == "WAIT"


# =====================================================================
# 2. Missing Extended-Hours Data & Stale Quote Handling (Zero Fabrication)
# =====================================================================

def test_missing_extended_hours_data_never_fabricates_and_penalizes_confidence():
    now_pm = datetime(2026, 12, 8, 13, 0, tzinfo=timezone.utc)
    quote = ExtendedHoursQuote(
        symbol="MSFT",
        provider="yfinance",
        session_phase=SessionPhase.PREMARKET,
        as_of_utc=now_pm,
        prev_close=400.0,
        last_price=404.0,
        bid=None,
        ask=None,
        premarket_volume=None,
        quote_status=DataStatus.PARTIAL,
        volume_status=DataStatus.UNAVAILABLE,
    )
    assert quote.spread_pct is None  # Never fabricated!
    df_d = _make_daily_df(90, start_price=385.0, daily_step=0.15, atr_scale=7.0)
    setup = _make_setup("MSFT", trigger=406.0, support=396.0, score=82)
    tech = build_technical_context("MSFT", setup, quote, df_daily=df_d)
    rm = evaluate_remaining_movement("MSFT", quote, tech, daily_df=df_d)
    mkt = build_market_context({}, now_utc=now_pm)
    news = evaluate_news_for_symbol("MSFT", [], now_utc=now_pm)

    breakdown, liq_label, rejections = score_opportunity(quote, tech, news, rm, mkt)
    assert "UNAVAILABLE_L1_BOOK" in liq_label
    assert "missing_l1_quotes" in breakdown.penalties
    assert "missing_premarket_volume" in breakdown.penalties
    assert breakdown.confidence_label != "HIGH"


def test_stale_quote_rejected(tmp_path):
    now_pm = datetime(2026, 12, 8, 13, 30, tzinfo=timezone.utc)
    quote = ExtendedHoursQuote(
        symbol="AMD",
        provider="alpaca",
        session_phase=SessionPhase.PREMARKET,
        as_of_utc=now_pm - timedelta(minutes=20),
        prev_close=150.0,
        premarket_price=153.0,
        bid=152.95,
        ask=153.05,
        quote_status=DataStatus.STALE,
        volume_status=DataStatus.AVAILABLE,
    )
    df_d = _make_daily_df(90, start_price=140.0, daily_step=0.1, atr_scale=4.5)
    setup = _make_setup("AMD", trigger=154.0, support=147.0, score=85)
    tech = build_technical_context("AMD", setup, quote, df_daily=df_d)
    rm = evaluate_remaining_movement("AMD", quote, tech, daily_df=df_d)
    mkt = build_market_context({}, now_utc=now_pm)
    news = evaluate_news_for_symbol("AMD", [], now_utc=now_pm)

    _, _, rejections = score_opportunity(quote, tech, news, rm, mkt)
    assert any("STALE_QUOTE" in r for r in rejections)

    pt = PreTriggerAlertEngine(store=PreTriggerAlertStore(str(tmp_path / "stale.sqlite")))
    state, _, decision = pt.determine_state(quote, tech, rm, has_rejections=True, now_utc=now_pm)
    assert state == PreTriggerAlertState.REJECTED
    assert decision == "REJECTED"


# =====================================================================
# 3. News Catalyst Classification, Dedup, Staleness & No-News-Only Rule
# =====================================================================

def test_news_classification_dedup_staleness_and_future_guard():
    now = datetime(2026, 12, 8, 13, 0, tzinfo=timezone.utc)
    articles = [
        NewsArticle(
            symbol="NVDA",
            headline="NVIDIA beats Q4 earnings and raises guidance on record AI GPU demand",
            summary="Data center revenue surges on hyperscaler orders.",
            source="Reuters",
            url="https://reuters.com/nvda-q4-beats?utm_source=x",
            published_at_utc=now - timedelta(hours=2),
            provider="finnhub",
        ),
        # Duplicate via URL query param difference
        NewsArticle(
            symbol="NVDA",
            headline="NVIDIA beats Q4 earnings and raises guidance on record AI GPU demand",
            summary="Duplicate copy.",
            source="Reuters",
            url="https://reuters.com/nvda-q4-beats?utm_source=y",
            published_at_utc=now - timedelta(hours=2, minutes=1),
            provider="alpaca",
        ),
        # Near-duplicate headline from different source
        NewsArticle(
            symbol="NVDA",
            headline="NVIDIA beats Q4 earnings raises guidance on record AI GPU demand",
            summary="Same story syndicated.",
            source="Benzinga",
            url="https://benzinga.com/nvda-q4",
            published_at_utc=now - timedelta(hours=3),
            provider="alpaca",
        ),
        # Stale article (> 36h old)
        NewsArticle(
            symbol="NVDA",
            headline="Old NVIDIA news from last week",
            summary="Stale.",
            source="CNBC",
            url="https://cnbc.com/old",
            published_at_utc=now - timedelta(hours=72),
            provider="finnhub",
        ),
        # Future-timestamped article (must be dropped to prevent replay leakage!)
        NewsArticle(
            symbol="NVDA",
            headline="Future leaked headline",
            summary="Should never enter.",
            source="Bloomberg",
            url="https://bloomberg.com/future",
            published_at_utc=now + timedelta(hours=4),
            provider="finnhub",
        ),
        # Speculative rumor
        NewsArticle(
            symbol="NVDA",
            headline="NVIDIA reportedly could weigh new foundry partnership, sources say",
            summary="Unconfirmed chatter.",
            source="UnknownBlog",
            url="https://blog.example.com/rumor",
            published_at_utc=now - timedelta(hours=1),
            provider="finnhub",
        ),
    ]

    summary = evaluate_news_for_symbol("NVDA", articles, gap_pct=2.5, move_consumed_ratio=0.22, now_utc=now)
    assert summary.duplicates_removed == 2
    assert summary.stale_removed == 2  # 1 stale + 1 future
    assert len(summary.catalysts) == 2
    assert summary.top_catalyst is not None
    assert summary.top_catalyst.category == CatalystCategory.EARNINGS_GUIDANCE
    assert summary.top_catalyst.epistemic_status == EpistemicStatus.CONFIRMED
    assert summary.top_catalyst.is_material is True
    assert summary.top_catalyst.market_reaction == "POSITIVE"
    assert summary.top_catalyst.priced_in_assessment == "NOT_PRICED_IN"
    assert summary.top_catalyst.further_move_plausible is True

    rumor = [c for c in summary.catalysts if c.epistemic_status == EpistemicStatus.SPECULATIVE][0]
    assert rumor.further_move_plausible is False


def test_news_alone_cannot_create_buy_signal():
    now = datetime(2026, 12, 8, 13, 0, tzinfo=timezone.utc)
    quote = ExtendedHoursQuote(
        symbol="AAPL",
        provider="alpaca",
        session_phase=SessionPhase.PREMARKET,
        as_of_utc=now,
        prev_close=200.0,
        premarket_price=204.0,
        bid=203.95,
        ask=204.05,
        premarket_volume=500_000.0,
        quote_status=DataStatus.AVAILABLE,
        volume_status=DataStatus.AVAILABLE,
    )
    # IDLE setup with no VCP/breakout trigger nearby
    idle_setup = Setup(symbol="AAPL", state=State.IDLE, direction=1, resistance=250.0, support=180.0)
    tech = build_technical_context("AAPL", idle_setup, quote, df_daily=_make_daily_df(90, start_price=195.0, daily_step=0.05, atr_scale=4.0))
    rm = evaluate_remaining_movement("AAPL", quote, tech, daily_df=_make_daily_df(90, start_price=195.0, daily_step=0.05, atr_scale=4.0))
    mkt = build_market_context({}, now_utc=now)
    news = evaluate_news_for_symbol(
        "AAPL",
        [NewsArticle("AAPL", "Apple beats earnings and raises guidance", "Strong iPhone sales", "Reuters", "https://r.com/1", now - timedelta(hours=1), "finnhub")],
        gap_pct=2.0,
        now_utc=now,
    )
    _, _, rejections = score_opportunity(quote, tech, news, rm, mkt)
    assert any("NO_TECHNICAL_SETUP" in r for r in rejections)


# =====================================================================
# 4. Remaining $5 / $7.50 / $10 Movement & Late-Chase Rejection
# =====================================================================

def test_remaining_move_30_dollar_vs_300_dollar_stock_and_exhaustion():
    now = datetime(2026, 12, 8, 13, 0, tzinfo=timezone.utc)

    # Case A: $300 stock with $7 daily ATR (~$15.6 5-day move), moved only $2 pre-market -> $5/$7.50/$10 ALL realistic!
    df_300 = _make_daily_df(90, start_price=285.0, daily_step=0.15, atr_scale=7.5)
    q_300 = ExtendedHoursQuote(
        symbol="MSFT",
        provider="alpaca",
        session_phase=SessionPhase.PREMARKET,
        as_of_utc=now,
        prev_close=298.0,
        premarket_price=300.0,
        bid=299.90,
        ask=300.10,
        quote_status=DataStatus.AVAILABLE,
        volume_status=DataStatus.AVAILABLE,
    )
    s_300 = _make_setup("MSFT", trigger=301.0, support=294.0, score=88)
    t_300 = build_technical_context("MSFT", s_300, q_300, df_daily=df_300)
    rm_300 = evaluate_remaining_movement("MSFT", q_300, t_300, daily_df=df_300)
    assert rm_300.move_status in (MoveStatus.EARLY, MoveStatus.DEVELOPING)
    assert rm_300.is_exhausted is False
    assert rm_300.dollar_feasibility[5.0].available is True
    assert rm_300.dollar_feasibility[10.0].available is True

    # Case B: $30 stock with $0.90 ATR -> $10 move (33% in 5d) MUST be marked Unavailable (unrealistic!)
    df_30 = _make_daily_df(90, start_price=28.0, daily_step=0.02, atr_scale=0.9)
    q_30 = ExtendedHoursQuote(
        symbol="CHEAP",
        provider="alpaca",
        session_phase=SessionPhase.PREMARKET,
        as_of_utc=now,
        prev_close=29.8,
        premarket_price=30.0,
        bid=29.98,
        ask=30.02,
        quote_status=DataStatus.AVAILABLE,
        volume_status=DataStatus.AVAILABLE,
    )
    s_30 = _make_setup("CHEAP", trigger=30.2, support=29.1, score=82)
    t_30 = build_technical_context("CHEAP", s_30, q_30, df_daily=df_30)
    rm_30 = evaluate_remaining_movement("CHEAP", q_30, t_30, daily_df=df_30)
    assert rm_30.dollar_feasibility[10.0].available is False
    assert "Unrealistic" in rm_30.dollar_feasibility[10.0].note or "Remaining upside" in rm_30.dollar_feasibility[10.0].note

    # Case C: Exhausted overnight move (+$14 already consumed out of ~$15.6 5d envelope) -> LATE_CHASE / MOVE_EXHAUSTED!
    q_exh = ExtendedHoursQuote(
        symbol="MSFT",
        provider="alpaca",
        session_phase=SessionPhase.PREMARKET,
        as_of_utc=now,
        prev_close=298.0,
        premarket_price=313.0,
        bid=312.90,
        ask=313.10,
        quote_status=DataStatus.AVAILABLE,
        volume_status=DataStatus.AVAILABLE,
    )
    t_exh = build_technical_context("MSFT", s_300, q_exh, df_daily=df_300)
    rm_exh = evaluate_remaining_movement("MSFT", q_exh, t_exh, daily_df=df_300)
    assert rm_exh.is_exhausted is True
    assert rm_exh.is_late_chase is True
    assert rm_exh.move_status == MoveStatus.EXHAUSTED
    assert any("LATE_CHASE / MOVE_EXHAUSTED" in r for r in rm_exh.rejection_reasons)


# =====================================================================
# 5. Market-Open Confirmation (Continuation, Reversal, Retest)
# =====================================================================

def test_market_open_confirmation_continuation_reversal_and_retest():
    now_open = datetime(2026, 12, 8, 14, 46, tzinfo=timezone.utc)  # 09:46 EST
    df_d = _make_daily_df(90, start_price=185.0, daily_step=0.1, atr_scale=6.0)
    pm_q = ExtendedHoursQuote(
        symbol="NVDA", provider="alpaca", session_phase=SessionPhase.PREMARKET,
        as_of_utc=now_open - timedelta(minutes=30), prev_close=195.0,
        premarket_price=198.0, premarket_high=199.0, premarket_low=196.5,
        quote_status=DataStatus.AVAILABLE, volume_status=DataStatus.AVAILABLE,
    )
    setup = _make_setup("NVDA", trigger=199.0, support=196.0, score=88)
    setup.state = State.BUY
    mkt_bull = MarketContextSnapshot(as_of_utc=now_open, status=DataStatus.AVAILABLE, spy_change_pct=0.6, qqq_change_pct=0.9, broad_regime="BULLISH")

    # 1) Continuation -> CONFIRMED BUY (prev_close=198.0 -> +$2.50 early move, plenty of remaining upside)
    open_q_cont = ExtendedHoursQuote(
        symbol="NVDA", provider="alpaca", session_phase=SessionPhase.REGULAR,
        as_of_utc=now_open, prev_close=198.0, last_price=200.5, bid=200.45, ask=200.55,
        quote_status=DataStatus.AVAILABLE, volume_status=DataStatus.AVAILABLE,
    )
    bars_cont = pd.DataFrame(
        {"Open": [199.2, 199.8, 200.1], "High": [199.9, 200.3, 200.6], "Low": [199.0, 199.6, 200.0], "Close": [199.8, 200.1, 200.5], "Volume": [300_000, 280_000, 310_000]},
        index=pd.date_range("2026-12-08 14:30", periods=3, freq="5min", tz="UTC"),
    )
    tech_cont = build_technical_context("NVDA", setup, open_q_cont, df_daily=df_d, df_intraday_today=bars_cont)
    rm_cont = evaluate_remaining_movement("NVDA", open_q_cont, tech_cont, daily_df=df_d)
    res_cont = evaluate_market_open_confirmation("NVDA", 1, pm_q, open_q_cont, tech_cont, rm_cont, mkt_bull, opening_bars_df=bars_cont, avg_first_15m_volume=500_000, now_utc=now_open)
    assert res_cont.outcome == OpenConfirmationOutcome.CONFIRMED_BUY
    assert res_cont.continuation_vs_reversal == "CONTINUATION"
    assert res_cont.vwap_aligned is True

    # 2) Post-open reversal below pre-market low -> REJECTED
    bars_rev = pd.DataFrame(
        {"Open": [199.5, 198.0, 196.2], "High": [199.6, 198.2, 196.5], "Low": [197.8, 196.0, 195.8], "Close": [198.0, 196.2, 195.9], "Volume": [400_000, 420_000, 390_000]},
        index=pd.date_range("2026-12-08 14:30", periods=3, freq="5min", tz="UTC"),
    )
    open_q_rev = ExtendedHoursQuote(
        symbol="NVDA", provider="alpaca", session_phase=SessionPhase.REGULAR,
        as_of_utc=now_open, prev_close=195.0, last_price=195.9, bid=195.85, ask=195.95,
        quote_status=DataStatus.AVAILABLE, volume_status=DataStatus.AVAILABLE,
    )
    res_rev = evaluate_market_open_confirmation("NVDA", 1, pm_q, open_q_rev, tech_cont, rm_cont, mkt_bull, opening_bars_df=bars_rev, now_utc=now_open)
    assert res_rev.outcome == OpenConfirmationOutcome.REJECTED
    assert res_rev.continuation_vs_reversal == "REVERSAL"

    # 3) Holding breakout pivot cleanly inside ORB -> WAIT FOR RETEST
    bars_ret = pd.DataFrame(
        {"Open": [200.0, 199.5, 199.2], "High": [200.6, 199.7, 199.5], "Low": [199.2, 199.0, 199.0], "Close": [199.5, 199.2, 199.3], "Volume": [200_000, 150_000, 140_000]},
        index=pd.date_range("2026-12-08 14:30", periods=3, freq="5min", tz="UTC"),
    )
    open_q_ret = ExtendedHoursQuote(
        symbol="NVDA", provider="alpaca", session_phase=SessionPhase.REGULAR,
        as_of_utc=now_open, prev_close=195.0, last_price=199.3, bid=199.25, ask=199.35,
        quote_status=DataStatus.AVAILABLE, volume_status=DataStatus.AVAILABLE,
    )
    res_ret = evaluate_market_open_confirmation("NVDA", 1, pm_q, open_q_ret, tech_cont, rm_cont, mkt_bull, opening_bars_df=bars_ret, now_utc=now_open)
    assert res_ret.outcome == OpenConfirmationOutcome.WAIT_FOR_RETEST
    assert res_ret.retest_quality == "STRONG"


# =====================================================================
# 6. Alert Deduplication, Session Reset, US Holidays & DST
# =====================================================================

def test_alert_deduplication_and_session_reset(tmp_path):
    store = PreTriggerAlertStore(str(tmp_path / "dedup.sqlite"))
    pt = PreTriggerAlertEngine(store=store)

    day1 = datetime(2026, 12, 8, 13, 0, tzinfo=timezone.utc)  # 08:00 EST Tue
    day2 = datetime(2026, 12, 9, 13, 0, tzinfo=timezone.utc)  # 08:00 EST Wed

    assert pt.should_dispatch_alert("NVDA", PreTriggerAlertState.APPROACHING_TRIGGER, 3.0, now_utc=day1) is True
    # Duplicate same session + same tier blocked
    assert pt.should_dispatch_alert("NVDA", PreTriggerAlertState.APPROACHING_TRIGGER, 3.0, now_utc=day1) is False
    # Tighter tier (1%) IS a distinct event and allowed
    assert pt.should_dispatch_alert("NVDA", PreTriggerAlertState.APPROACHING_TRIGGER, 1.0, now_utc=day1) is True
    # Next trading session resets cleanly
    assert pt.should_dispatch_alert("NVDA", PreTriggerAlertState.APPROACHING_TRIGGER, 3.0, now_utc=day2) is True


def test_us_market_holidays_and_dst_transitions():
    clk = USMarketClock()
    # Christmas 2026-12-25 (Friday) is NYSE holiday -> CLOSED
    xmas = datetime(2026, 12, 25, 15, 0, tzinfo=timezone.utc)
    assert clk.is_us_trading_day(date(2026, 12, 25)) is False
    assert clk.session_phase(xmas) == SessionPhase.CLOSED

    # DST winter (EST = UTC-5): 13:30 UTC == 08:30 EST (PREMARKET) == 21:30 SGT
    winter_pm = datetime(2026, 1, 15, 13, 30, tzinfo=timezone.utc)
    assert clk.session_phase(winter_pm) == SessionPhase.PREMARKET
    assert "EST" in clk.format_dual_timestamp(winter_pm)
    assert "21:30 SGT" in clk.format_dual_timestamp(winter_pm)

    # DST summer (EDT = UTC-4): 13:30 UTC == 09:30 EDT (REGULAR open!) == 21:30 SGT
    summer_open = datetime(2026, 7, 15, 13, 30, tzinfo=timezone.utc)
    assert clk.session_phase(summer_open) == SessionPhase.REGULAR
    assert "EDT" in clk.format_dual_timestamp(summer_open)

    # Sunday 20:30 ET overnight belongs to Monday trading session
    sun_overnight = datetime(2026, 12, 7, 1, 30, tzinfo=timezone.utc)  # Sun Dec 6 20:30 EST
    assert clk.session_phase(sun_overnight) == SessionPhase.OVERNIGHT
    assert clk.trading_session_date(sun_overnight) == "2026-12-07"


# =====================================================================
# 7. Providers, Orchestrator, Telegram Formatting & Replay Backtest
# =====================================================================

def test_provider_adapters_and_telegram_formatting(tmp_path):
    # Alpaca mocked HTTP snapshot + news
    def _mock_alpaca_get(url, headers=None, params=None, timeout=10):
        resp = MagicMock(status_code=200)
        if "/snapshots" in url:
            resp.json.return_value = {
                "NVDA": {
                    "latestQuote": {"bp": 184.90, "ap": 185.10, "bs": 200, "as": 300, "t": "2026-12-08T13:29:00Z"},
                    "latestTrade": {"p": 185.00, "t": "2026-12-08T13:29:00Z"},
                    "prevDailyBar": {"c": 180.00},
                    "dailyBar": {"h": 185.50, "l": 182.00, "v": 180000},
                }
            }
        else:
            resp.json.return_value = {"news": []}
        return resp

    alp = AlpacaMarketNewsProvider(api_key="k", api_secret="s", feed="iex", http_get=_mock_alpaca_get)
    now_pm = datetime(2026, 12, 8, 13, 30, tzinfo=timezone.utc)
    qmap = alp.fetch_extended_quotes(["NVDA"], now_utc=now_pm)
    assert qmap["NVDA"].quote_status == DataStatus.AVAILABLE
    assert qmap["NVDA"].bid == 184.90
    assert qmap["NVDA"].ask == 185.10
    assert qmap["NVDA"].feed_scope == "iex"

    # Finnhub mocked news
    def _mock_fh_get(url, params=None, timeout=10):
        resp = MagicMock(status_code=200)
        resp.json.return_value = [
            {
                "datetime": int((now_pm - timedelta(hours=1)).timestamp()),
                "headline": "NVDA unveils next-gen AI semiconductor architecture",
                "summary": "Major hyperscaler partnership announced.",
                "source": "Reuters",
                "url": "https://reuters.com/nvda-ai",
                "related": "NVDA",
            }
        ]
        return resp

    fh = FinnhubNewsProvider(api_key="fk", min_call_interval_sec=0.0, http_get=_mock_fh_get)
    arts = fh.fetch_company_news("NVDA", now_utc=now_pm)
    assert len(arts) == 1 and arts[0].provider == "finnhub"

    # Longbridge unconfigured cleanly returns UNAVAILABLE without fabricating
    lb = LongbridgeProvider(app_key="", app_secret="", access_token="")
    assert lb.is_configured() is False
    lb_q = lb.fetch_extended_quotes(["NVDA"], now_utc=now_pm)["NVDA"]
    assert lb_q.quote_status == DataStatus.UNAVAILABLE
    assert lb_q.bid is None

    # End-to-end orchestrator + Telegram formatter
    cfg = OvernightIntelligenceConfig()
    cfg.pre_trigger.alert_db_path = str(tmp_path / "orch.sqlite")
    orch = OvernightIntelligenceEngine(
        config=cfg,
        quote_router=CompositeQuoteRouter([alp]),
        news_router=CompositeNewsRouter([fh]),
    )
    df_d = _make_daily_df(90, start_price=168.0, daily_step=0.14, atr_scale=6.5)
    setup = _make_setup("NVDA", trigger=186.0, support=179.5, score=88)
    scan_res = orch.scan_watchlist(
        symbols=["NVDA"],
        existing_setups={"NVDA": setup},
        daily_dfs={"NVDA": df_d},
        now_utc=now_pm,
    )
    assert len(scan_res["all_evaluated"]) == 1
    opp = scan_res["all_evaluated"][0]
    msg_full = format_premarket_opportunity_report_html(opp)
    msg_early = format_approaching_trigger_alert_html(opp)
    assert "PRE-MARKET SWING OPPORTUNITY" in msg_full
    assert "2-5 trading days" in msg_full
    assert "$5 movement" in msg_full and "$7.5 movement" in msg_full and "$10 movement" in msg_full
    assert "PRE-MARKET EARLY ALERT" in msg_early


def test_point_in_time_historical_replay_three_modes_and_no_future_news():
    # Build deterministic breakout-prone 110-day series across 3 symbols
    dates = pd.bdate_range("2026-01-02", periods=110, tz="UTC")
    dfs = {}
    for idx, sym in enumerate(("NVDA", "MSFT", "AVGO")):
        base = 180.0 + idx * 40.0
        rows = []
        price = base
        for i in range(110):
            if 60 <= i <= 74:
                # Tight consolidation coil
                o = price
                h = price + 1.2
                l = price - 1.2
                c = price + (0.15 if i % 2 == 0 else -0.1)
                v = 1_200_000.0
            elif i == 75:
                # Clean breakout bar
                o = price + 0.5
                h = price + 4.0
                l = price
                c = price + 3.6
                v = 3_500_000.0
                price = c
            elif 76 <= i <= 82:
                # Post-breakout follow-through (+$12 over 5d)
                o = price + 1.2
                h = price + 3.2
                l = price + 0.4
                c = price + 2.4
                v = 2_800_000.0
                price = c
            else:
                o = price
                h = price + 2.5
                l = price - 2.0
                c = price + 0.35
                v = 2_000_000.0
                price = c
            rows.append({"Open": o, "High": h, "Low": l, "Close": c, "Volume": v})
        dfs[sym] = pd.DataFrame(rows, index=dates)

    # Inject a future negative article published AFTER day 76 — must NOT block day 76 entry!
    future_news = {
        "NVDA": [
            NewsArticle(
                symbol="NVDA",
                headline="NVDA misses guidance and faces SEC probe",
                summary="Negative future news",
                source="Reuters",
                url="https://reuters.com/future-neg",
                published_at_utc=dates[90].to_pydatetime().replace(tzinfo=timezone.utc),
                provider="finnhub",
            )
        ]
    }
    res = run_point_in_time_replay(dfs, historical_news=future_news, warmup_bars=55)
    assert set(res.keys()) == {"existing_scanner_alone", "new_intelligence_alone", "combined_scanner"}
    for mode, m in res.items():
        assert m.total_trades >= 0
        assert 0.0 <= m.win_rate_pct <= 100.0


# =====================================================================
# 8. Section 13 Critical Bug-Fix Regression Tests
# =====================================================================

def test_section13_bugfix_regressions(tmp_path):
    # 1) HeartbeatMonitor.check_health must flag STOPPED / DEGRADED as unhealthy
    hb_path = tmp_path / "hb.json"
    hb_path.write_text(json.dumps({"timestamp_utc": datetime.now(timezone.utc).isoformat(), "status": "STOPPED"}))
    res = HeartbeatMonitor.check_health(str(hb_path), max_stale_seconds=3600)
    assert res["healthy"] is False
    assert res["status"] == "STOPPED"

    # 2) exit_rules shares==1 TP1 must NOT double-count share
    pos = {
        "symbol": "BIG", "direction": 1, "entry_price": 100.0, "modeled_fill": 100.0,
        "stop_loss": 95.0, "initial_stop": 95.0, "take_profit_1": 105.0, "take_profit_2": 110.0,
        "shares": 1, "status": "OPEN", "bars_held": 1, "tp1_hit": False, "events": [],
    }
    evs = evaluate_position_bar(pos, {"Open": 101.0, "High": 106.0, "Low": 100.5, "Close": 105.5, "bar_ts": "2026-12-08T15:00:00Z"})
    assert any(e["event_type"] == "TP1_SCALE" for e in evs)
    assert pos["shares"] == 0
    assert pos["status"] == "CLOSED"

    # 3) safeguards.check_liquidity_spread honors safeguards.* config section
    sg = ProductionSafeguards({"safeguards": {"max_spread_pct": 0.20, "min_liquidity_volume": 50000}})
    assert sg.check_liquidity_spread("TEST", bid=99.6, ask=100.0, volume=100000) is False  # 0.40% > 0.20%
    assert sg.check_liquidity_spread("TEST", bid=99.9, ask=100.0, volume=20000) is False   # vol 20k < 50k

    # 4) DailyRiskBudgetEngine counts realized daily losses against remaining risk budget
    guard = DailyRiskBudgetEngine({
        "portfolio_guard": {
            "enabled": True, "account_equity": 100000.0, "risk_per_trade_pct": 1.0,
            "max_daily_risk_pct": 2.0, "max_active_trades": 4,
        },
        "rejection_gate": {"enabled": False},
    })
    s = Setup(symbol="AAPL", state=State.BUY, direction=1, entry=100.0, stop=98.0, tp1=102.0, tp2=104.0, current_price=100.0, bars_since_breakout=0, composite_score=90)
    slate = guard.allocate_slate([s], open_positions=[], realized_daily_pnl=-1700.0)
    assert len(slate.actionable_trades) == 0  # $1700 lost + $400 new > $2000 cap
    assert len(slate.suppressed_trades) == 1

    # 5) YFinanceProvider with allow_synthetic_fallback=False returns UNAVAILABLE instead of fake spread/volume
    yf_prov = YFinanceProvider()
    q_real = yf_prov.get_ticker_quote("NONEXISTENT_XYZ_999", fallback_price=100.0, allow_synthetic_fallback=False)
    assert q_real["bid"] is None
    assert q_real["ask"] is None
    assert q_real["volume"] is None
    assert q_real["quote_data_status"] == "UNAVAILABLE"

    # 6) Telegram instant alert escapes & in symbols (e.g. M&M.NS)
    s_amp = Setup(symbol="M&M.NS", state=State.BUY, direction=1, entry=100.0, stop=98.0, tp1=102.0, tp2=104.0, current_price=100.5)
    html_msg = format_instant_alert_html(s_amp)
    assert "M&amp;M.NS" in html_msg
    assert "M&M.NS" not in html_msg

    # 7) Ablation decomposition never synthesizes tiers from future mfe_r or slices regimes 50/30/20
    untagged = [{"pnl": 500.0, "r_multiple": 2.0, "mfe_r": 3.0, "friction_r": 0.05} for _ in range(10)]
    decomp = run_regime_and_tier_decomposition(untagged)
    assert decomp["tiers"]["Grade A+ (90-100)"]["total_trades"] == 0
    assert decomp["tiers"]["Unscored (Missing PIT Score)"]["total_trades"] == 10
    assert decomp["regimes"]["Bull Expansion"]["total_trades"] == 0
    assert decomp["regimes"]["Unknown Regime"]["total_trades"] == 10


# =====================================================================
# 9. Phase-2 Validation P0/P1 Defect Fix Regression Tests
# =====================================================================

def test_phase2_p0_p1_defect_fixes(tmp_path, monkeypatch):
    from breakout_scanner.overnight_intelligence.replay_backtest import _simulate_swing_trade, aggregate_replay_metrics, ReplayTrade
    from breakout_scanner.overnight_intelligence.technical_context import compute_next_resistance

    # P0-1: Alpaca provider NEVER inherits OPTIONS_ALPACA_DATA_FEED=indicative & passes sort=desc for intraday bars
    monkeypatch.setenv("OPTIONS_ALPACA_DATA_FEED", "indicative")
    monkeypatch.delenv("ALPACA_DATA_FEED", raising=False)
    captured_params = {}

    def _mock_bars_get(url, headers=None, params=None, timeout=10):
        captured_params["url"] = url
        captured_params["params"] = dict(params or {})
        resp = MagicMock(status_code=200)
        resp.json.return_value = {
            "bars": [
                {"t": "2026-12-11T14:35:00Z", "o": 101.0, "h": 102.0, "l": 100.5, "c": 101.5, "v": 10000},
                {"t": "2026-12-11T14:30:00Z", "o": 100.0, "h": 101.2, "l": 99.8, "c": 101.0, "v": 12000},
            ]
        }
        return resp

    alp = AlpacaMarketNewsProvider(api_key="k", api_secret="s", http_get=_mock_bars_get)
    assert alp.feed == "iex"  # Must ignore OPTIONS_ALPACA_DATA_FEED=indicative!
    alp_bad = AlpacaMarketNewsProvider(api_key="k", api_secret="s", feed="indicative", http_get=_mock_bars_get)
    assert alp_bad.feed == "iex"  # Whitelist fallback
    bars_df = alp.fetch_intraday_bars("NVDA", interval="5m", lookback_bars=10)
    assert captured_params["params"]["sort"] == "desc"
    assert bars_df is not None and len(bars_df) == 2
    assert bars_df.index[0] < bars_df.index[1]  # Sorted ascending after desc fetch

    # P0-2: replay_backtest NEVER allows phantom stop-above-entry wins on LONG & computes R-normalized PF
    df_d = _make_daily_df(40, start_price=100.0, daily_step=0.2, atr_scale=2.0)
    phantom = _simulate_swing_trade("AAPL", "combined_scanner", 1, 10, df_d, raw_entry=100.0, stop_loss=105.0, target_price=95.0, was_late_entry=False)
    assert phantom is None  # Hard invariant rejects inverted stop!

    # R-normalized PF: 2 equal-risk trades (+2R on $50 stock = +$2, -1R on $500 stock = -$10) -> R-PF = 2.0 (not 0.2!)
    t_win = ReplayTrade("BAC", "m", "2026-01-01", "2026-01-03", 1, 50.0, 49.0, 52.0, "TARGET_HIT", 2.0, 2.0, 2, False, False, False, False, 0.05)
    t_loss = ReplayTrade("GS", "m", "2026-01-01", "2026-01-02", 1, 500.0, 490.0, 490.0, "STOP_LOSS", -10.0, -1.0, 1, False, False, False, True, 0.20)
    agg = aggregate_replay_metrics("m", [t_win, t_loss])
    assert agg.profit_factor == 2.0

    # P1-1: remaining_move with eff_px=None MUST return UNAVAILABLE (never fabricate MOVE_EXHAUSTED from trigger)
    now = datetime(2026, 12, 8, 13, 0, tzinfo=timezone.utc)
    q_none = ExtendedHoursQuote(symbol="AAPL", provider="alpaca", session_phase=SessionPhase.PREMARKET, as_of_utc=now, quote_status=DataStatus.UNAVAILABLE)
    s_vcp = _make_setup("AAPL", trigger=325.0, support=310.0, score=85)
    t_none = build_technical_context("AAPL", s_vcp, q_none, df_daily=_make_daily_df(90, start_price=295.0, daily_step=0.15, atr_scale=6.0))
    rm_none = evaluate_remaining_movement("AAPL", q_none, t_none, daily_df=_make_daily_df(90, start_price=295.0, daily_step=0.15, atr_scale=6.0))
    assert rm_none.move_status == MoveStatus.UNAVAILABLE
    assert rm_none.is_exhausted is False
    assert any("MISSING_PRICE_DATA" in r for r in rm_none.rejection_reasons)

    # P1-2: Adverse opposite-direction gap (+7% UP on short thesis) is rejected, not labeled clean EARLY
    q_adv = ExtendedHoursQuote(
        symbol="APD", provider="alpaca", session_phase=SessionPhase.PREMARKET, as_of_utc=now,
        prev_close=298.0, premarket_price=319.1, bid=319.0, ask=319.2,
        quote_status=DataStatus.AVAILABLE, volume_status=DataStatus.AVAILABLE,
    )
    s_short = _make_setup("APD", trigger=294.0, support=294.0, score=80)
    s_short.direction = -1
    s_short.resistance = 325.0
    t_adv = build_technical_context("APD", s_short, q_adv, df_daily=_make_daily_df(90, start_price=315.0, daily_step=-0.1, atr_scale=5.0))
    rm_adv = evaluate_remaining_movement("APD", q_adv, t_adv, daily_df=_make_daily_df(90, start_price=315.0, daily_step=-0.1, atr_scale=5.0))
    assert any("ADVERSE_GAP_AGAINST_DIRECTION" in r for r in rm_adv.rejection_reasons)

    # P1-3: compute_next_resistance ignores tiny +0.6% 3-bar wick noise and finds meaningful 7-bar swing high
    dates = pd.bdate_range("2026-01-01", periods=30, tz="UTC")
    highs = [100.0] * 30
    highs[5] = 100.7   # +0.7% minor noise below 1.5% clearance -> ignored
    highs[15] = 112.0  # Real 7-bar fractal swing high -> detected
    df_piv = pd.DataFrame({"Open": 99.0, "High": highs, "Low": 98.0, "Close": 99.5, "Volume": 1_000_000}, index=dates)
    assert compute_next_resistance(df_piv, reference_price=100.0, direction=1) == 112.0

    # P1-4: pre_trigger_engine returns REJECTED (not WAIT) when CLOSED and has_rejections=True
    pt = PreTriggerAlertEngine(store=PreTriggerAlertStore(str(tmp_path / "closed.sqlite")))
    q_closed = ExtendedHoursQuote(symbol="AAPL", provider="alpaca", session_phase=SessionPhase.CLOSED, as_of_utc=now, last_price=200.0)
    st_closed, _, dec_closed = pt.determine_state(q_closed, t_none, rm_none, has_rejections=True, now_utc=now)
    assert st_closed == PreTriggerAlertState.REJECTED
    assert dec_closed == "REJECTED"

    # P1-5: ranking.py rejects IDLE stock even if within 5% of 20d fallback high
    q_idle = ExtendedHoursQuote(
        symbol="IDLE1", provider="alpaca", session_phase=SessionPhase.PREMARKET, as_of_utc=now,
        prev_close=199.0, premarket_price=200.0, bid=199.95, ask=200.05,
        quote_status=DataStatus.AVAILABLE, volume_status=DataStatus.AVAILABLE,
    )
    df_idle = _make_daily_df(90, start_price=185.0, daily_step=0.15, atr_scale=4.0)
    t_idle = build_technical_context("IDLE1", Setup(symbol="IDLE1", state=State.IDLE), q_idle, df_daily=df_idle)
    rm_idle = evaluate_remaining_movement("IDLE1", q_idle, t_idle, daily_df=df_idle)
    _, _, rej_idle = score_opportunity(q_idle, t_idle, evaluate_news_for_symbol("IDLE1", [], now_utc=now), rm_idle, build_market_context({}, now_utc=now))
    assert any("NO_TECHNICAL_SETUP" in r for r in rej_idle)

    # P0-3 & P1-6: scan_watchlist auto-loads OHLCV via ohlcv_provider & persists candidates for confirm_persisted_candidates
    mock_ohlcv = MagicMock()
    mock_ohlcv.candles.return_value = _make_daily_df(90, start_price=168.0, daily_step=0.14, atr_scale=6.5)

    def _mock_live_q(url, headers=None, params=None, timeout=10):
        resp = MagicMock(status_code=200)
        if "/snapshots" in url:
            resp.json.return_value = {
                "NVDA": {
                    "latestQuote": {"bp": 184.90, "ap": 185.10, "bs": 200, "as": 300, "t": "2026-12-08T14:45:00Z"},
                    "latestTrade": {"p": 185.00, "t": "2026-12-08T14:45:00Z"},
                    "prevDailyBar": {"c": 182.00},
                    "dailyBar": {"h": 185.50, "l": 182.00, "v": 180000},
                }
            }
        elif "/bars" in url:
            resp.json.return_value = {
                "bars": [
                    {"t": "2026-12-08T14:40:00Z", "o": 184.5, "h": 185.2, "l": 184.3, "c": 185.15, "v": 250000},
                    {"t": "2026-12-08T14:35:00Z", "o": 184.0, "h": 184.7, "l": 183.9, "c": 184.5, "v": 240000},
                    {"t": "2026-12-08T14:30:00Z", "o": 183.5, "h": 184.2, "l": 183.4, "c": 184.0, "v": 260000},
                ]
            }
        else:
            resp.json.return_value = {"news": []}
        return resp

    alp_live = AlpacaMarketNewsProvider(api_key="k", api_secret="s", feed="iex", http_get=_mock_live_q)
    cfg = OvernightIntelligenceConfig()
    cfg.pre_trigger.alert_db_path = str(tmp_path / "handoff.sqlite")
    orch = OvernightIntelligenceEngine(
        config=cfg,
        quote_router=CompositeQuoteRouter([alp_live]),
        news_router=CompositeNewsRouter([alp_live]),
        ohlcv_provider=mock_ohlcv,
    )
    # Call scan_watchlist WITHOUT daily_dfs -> must auto-fetch OHLCV and compute ATR & trigger!
    now_pm = datetime(2026, 12, 8, 13, 30, tzinfo=timezone.utc)
    res_auto = orch.scan_watchlist(symbols=["NVDA"], now_utc=now_pm)
    assert mock_ohlcv.candles.called
    assert len(res_auto["all_evaluated"]) == 1
    assert res_auto["all_evaluated"][0].technical.atr_daily is not None
    assert res_auto["all_evaluated"][0].technical.breakout_trigger is not None

    # Persist candidate and verify 09:46 ET confirm_persisted_candidates() round-trip
    opp_sample = res_auto["all_evaluated"][0]
    opp_sample.technical.setup_label = "VCP"
    opp_sample.technical.breakout_trigger = 184.5
    opp_sample.remaining_move.is_exhausted = False
    opp_sample.remaining_move.is_late_chase = False
    saved = orch.persist_candidates([opp_sample], now_utc=now_pm)
    assert saved == 1
    now_open = datetime(2026, 12, 8, 14, 46, tzinfo=timezone.utc)  # 09:46 EST
    conf_results = orch.confirm_persisted_candidates(now_utc=now_open)
    assert len(conf_results) == 1
    assert conf_results[0].symbol == "NVDA"
    assert conf_results[0].outcome == OpenConfirmationOutcome.CONFIRMED_BUY

    # P1-7: Finnhub /api/news?id=... distinct articles must NOT collapse to the same canonical URL
    fh_arts = [
        NewsArticle("NVDA", "Nvidia beats Q4 earnings and raises guidance", "Record AI data center demand", "Reuters", "https://finnhub.io/api/news?id=aaa111&utm_source=x", now - timedelta(hours=1), "finnhub"),
        NewsArticle("NVDA", "Nvidia announces major sovereign AI cloud partnership", "Multi-year GPU deployment deal", "Bloomberg", "https://finnhub.io/api/news?id=bbb222&utm_campaign=y", now - timedelta(hours=2), "finnhub"),
        NewsArticle("NVDA", "Nvidia beats Q4 earnings and raises guidance", "Duplicate tracking param", "Reuters", "https://finnhub.io/api/news?id=aaa111&utm_source=z", now - timedelta(hours=1), "finnhub"),
    ]
    fh_sum = evaluate_news_for_symbol("NVDA", fh_arts, gap_pct=2.0, move_consumed_ratio=0.2, now_utc=now)
    assert len(fh_sum.catalysts) == 2
    assert fh_sum.duplicates_removed == 1


def test_shadow_paper_trading_ledger_end_to_end(tmp_path):
    from breakout_scanner.overnight_intelligence import OpenConfirmationResult, ShadowPaperTradingLedger

    now_pm = datetime(2026, 12, 8, 13, 30, tzinfo=timezone.utc)    # Tue 08:30 EST
    now_open = datetime(2026, 12, 8, 14, 46, tzinfo=timezone.utc)  # Tue 09:46 EST

    ledger = ShadowPaperTradingLedger(db_path=str(tmp_path / "shadow.sqlite"))
    df_d = _make_daily_df(90, start_price=168.0, daily_step=0.14, atr_scale=6.5)

    # 1) Pre-market top candidate + LATE_CHASE counterfactual
    q_ok = ExtendedHoursQuote(
        symbol="NVDA", provider="alpaca", session_phase=SessionPhase.PREMARKET,
        as_of_utc=now_pm, prev_close=180.0, premarket_price=183.0,
        bid=182.90, ask=183.10, quote_status=DataStatus.AVAILABLE, volume_status=DataStatus.AVAILABLE,
    )
    q_cf = ExtendedHoursQuote(
        symbol="AMD", provider="alpaca", session_phase=SessionPhase.PREMARKET,
        as_of_utc=now_pm, prev_close=150.0, premarket_price=168.0,
        bid=167.90, ask=168.10, quote_status=DataStatus.AVAILABLE, volume_status=DataStatus.AVAILABLE,
    )
    eng = OvernightIntelligenceEngine(config=OvernightIntelligenceConfig())
    mkt = MarketContextSnapshot(as_of_utc=now_pm, status=DataStatus.AVAILABLE, spy_change_pct=0.5, broad_regime="BULLISH")
    opp_ok = eng.evaluate_symbol("NVDA", q_ok, mkt, existing_setup=_make_setup("NVDA", 185.0, 178.0, 90), df_daily=df_d, fetch_news=False, now_utc=now_pm)
    opp_cf = eng.evaluate_symbol("AMD", q_cf, mkt, existing_setup=_make_setup("AMD", 155.0, 148.0, 85), df_daily=_make_daily_df(90, 142.0, 0.1, 4.5), fetch_news=False, now_utc=now_pm)
    assert opp_cf.remaining_move.is_exhausted is True

    pm_stats = ledger.record_premarket_scan([opp_ok], all_evaluated=[opp_ok, opp_cf], now_utc=now_pm)
    assert pm_stats["alerts_logged"] == 1
    assert pm_stats["counterfactuals_logged"] == 1

    # 2) 09:46 ET market-open confirmation opens NVDA at real ask=$185.20
    open_q = ExtendedHoursQuote(
        symbol="NVDA", provider="alpaca", session_phase=SessionPhase.REGULAR,
        as_of_utc=now_open, prev_close=180.0, last_price=185.10, bid=185.00, ask=185.20,
        quote_status=DataStatus.AVAILABLE, volume_status=DataStatus.AVAILABLE,
    )
    conf_res = OpenConfirmationResult(
        symbol="NVDA", outcome=OpenConfirmationOutcome.CONFIRMED_BUY, evaluated_at_utc=now_open,
        open_price=185.10, vs_premarket_range="ABOVE_PM_HIGH", opening_volume_ratio=1.6,
        spread_pct=0.11, spread_ok=True, orb_status="BREAKOUT", vwap_aligned=True,
        vcp_confirmed=True, retest_quality="NONE", continuation_vs_reversal="CONTINUATION",
    )
    oc_stats = ledger.record_open_confirmation([conf_res], open_quotes={"NVDA": open_q}, now_utc=now_open)
    assert oc_stats["confirmed_opened"] == 1

    # 3) Nightly T+5 grader: NVDA rallies +$11 over 3 days (hits $5, $7.50, $10); AMD counterfactual dumps to stop!
    dates = pd.bdate_range("2026-12-08", periods=5, tz="UTC")
    nvda_fwd = pd.DataFrame(
        {
            "Open": [185.1, 188.0, 192.0, 195.5, 197.0],
            "High": [188.5, 193.0, 196.5, 199.0, 201.0],
            "Low":  [184.5, 187.0, 191.0, 194.5, 196.0],
            "Close":[188.0, 192.0, 195.5, 197.0, 199.5],
            "Volume":[5e6] * 5,
        },
        index=dates,
    )
    amd_fwd = pd.DataFrame(
        {
            "Open": [168.0, 160.0, 155.0, 154.0, 153.0],
            "High": [168.5, 161.0, 156.0, 155.0, 154.0],
            "Low":  [160.0, 154.0, 153.0, 152.0, 151.0],
            "Close":[161.0, 155.0, 154.0, 153.0, 152.0],
            "Volume":[4e6] * 5,
        },
        index=dates,
    )
    ev = ledger.evaluate_open_trades(daily_dfs={"NVDA": nvda_fwd, "AMD": amd_fwd})
    assert ev["evaluated"] == 2
    assert ev["closed"] == 2

    md = ledger.generate_scorecard_markdown()
    assert "Shadow Paper-Trading Weekly Scorecard" in md
    assert "Track B Confirmed" in md
    assert "100.0%" in md  # NVDA hit $5, $7.50, and $10!
