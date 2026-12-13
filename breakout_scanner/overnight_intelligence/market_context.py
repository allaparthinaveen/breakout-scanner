"""
Broad Market & Sector Context Analyzer (Section 9).
Evaluates SPY, QQQ, IWM, SMH, XLK, sector ETFs, volatility, macro news/events,
and attributes each stock's movement as company-specific vs. market/sector-driven.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Dict, List, Optional, Sequence

from breakout_scanner.sectors import get_sector_benchmark
from .models import (
    DataStatus,
    ExtendedHoursQuote,
    MarketContextSnapshot,
    NewsArticle,
)

CORE_BENCHMARKS = ("SPY", "QQQ", "IWM", "SMH", "XLK", "XLF", "XLE", "XLV", "XLI", "XLC")
MACRO_EVENT_KEYWORDS = ("fomc", "fed ", "cpi", "pce", "payroll", "jobs report", "gdp", "powell", "treasury")


def build_market_context(
    benchmark_quotes: Dict[str, ExtendedHoursQuote],
    vix_level: Optional[float] = None,
    macro_news: Optional[Sequence[NewsArticle]] = None,
    major_earnings_today: Optional[Sequence[str]] = None,
    now_utc: Optional[datetime] = None,
) -> MarketContextSnapshot:
    now = now_utc or datetime.now(timezone.utc)

    def _chg(sym: str) -> Optional[float]:
        q = benchmark_quotes.get(sym)
        return q.gap_pct if q is not None else None

    spy = _chg("SPY")
    qqq = _chg("QQQ")
    iwm = _chg("IWM")
    smh = _chg("SMH")
    xlk = _chg("XLK")

    sector_changes: Dict[str, Optional[float]] = {
        sym: _chg(sym) for sym in CORE_BENCHMARKS if sym in benchmark_quotes
    }
    have_any = any(v is not None for v in (spy, qqq, iwm))
    status = DataStatus.AVAILABLE if (spy is not None and qqq is not None) else (
        DataStatus.PARTIAL if have_any else DataStatus.UNAVAILABLE
    )

    macro_headlines: List[str] = []
    macro_events: List[str] = []
    for art in (macro_news or [])[:10]:
        hl = art.headline.strip()
        if not hl:
            continue
        macro_headlines.append(f"{hl} ({art.source})")
        low = hl.lower()
        for kw in MACRO_EVENT_KEYWORDS:
            if kw in low and kw.strip().upper() not in macro_events:
                macro_events.append(kw.strip().upper())

    # Broad regime & downside risk detection
    downside_risk = False
    regime = "UNKNOWN"
    notes: List[str] = []

    if spy is not None or qqq is not None:
        avg_idx = sum(v for v in (spy, qqq) if v is not None) / len([v for v in (spy, qqq) if v is not None])
        if avg_idx <= -1.0 or (vix_level is not None and vix_level >= 25.0):
            regime = "RISK_OFF"
            downside_risk = True
            notes.append(f"Broad downside risk active (SPY={spy}%, QQQ={qqq}%, VIX={vix_level})")
        elif avg_idx <= -0.45 or (vix_level is not None and vix_level >= 20.0):
            regime = "CAUTIOUS"
            downside_risk = (avg_idx <= -0.75)
        elif avg_idx >= 0.45 and (vix_level is None or vix_level < 20.0):
            regime = "BULLISH"
        else:
            regime = "NEUTRAL"
    else:
        notes.append("Benchmark pre-market quotes (SPY/QQQ) unavailable")

    return MarketContextSnapshot(
        as_of_utc=now,
        status=status,
        spy_change_pct=spy,
        qqq_change_pct=qqq,
        iwm_change_pct=iwm,
        smh_change_pct=smh,
        xlk_change_pct=xlk,
        vix_level=vix_level,
        broad_regime=regime,
        sector_etf_changes=sector_changes,
        macro_events_today=macro_events,
        major_earnings_today=list(major_earnings_today or []),
        macro_headlines=macro_headlines[:5],
        downside_risk_flag=downside_risk,
        notes=notes,
    )


def classify_move_attribution(
    symbol: str,
    stock_gap_pct: Optional[float],
    market_ctx: MarketContextSnapshot,
    has_material_company_news: bool,
) -> str:
    """
    Distinguishes company-specific movement from sector-driven or broad-market beta moves.
    """
    if stock_gap_pct is None:
        return "UNKNOWN"
    _, sec_etf = get_sector_benchmark(symbol)
    sec_chg = market_ctx.sector_etf_changes.get(sec_etf)
    mkt_chg = market_ctx.spy_change_pct

    abs_stock = abs(stock_gap_pct)
    if abs_stock < 0.25:
        return "UNKNOWN"

    # Idiosyncratic excess over sector/market
    ref_sec = sec_chg if sec_chg is not None else (mkt_chg if mkt_chg is not None else 0.0)
    excess = abs(stock_gap_pct - ref_sec)

    if has_material_company_news and excess >= 1.25:
        return "COMPANY_SPECIFIC"
    if sec_chg is not None and abs(sec_chg) >= 0.8 and (stock_gap_pct * sec_chg > 0) and excess < 1.25:
        return "SECTOR_DRIVEN"
    if mkt_chg is not None and abs(mkt_chg) >= 0.75 and (stock_gap_pct * mkt_chg > 0) and excess < 1.0:
        return "MARKET_DRIVEN"
    if excess >= 1.5:
        return "COMPANY_SPECIFIC"
    return "MIXED"
