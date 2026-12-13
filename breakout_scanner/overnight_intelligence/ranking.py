"""
Explainable Opportunity Scoring & Ranking Model (Section 12).
Evaluates 10 transparent components, shows exact per-component scores & penalties,
never claims uncalibrated statistical probability, and supports 0-opportunity days cleanly.
"""

from __future__ import annotations

from typing import Dict, List, Optional, Tuple

from .config import LiquidityLimitsConfig, RankingConfig
from .models import (
    DataStatus,
    ExtendedHoursQuote,
    MarketContextSnapshot,
    MoveStatus,
    NewsIntelligenceSummary,
    OpportunityScoreBreakdown,
    PreMarketOpportunity,
    RemainingMoveAssessment,
    TechnicalContext,
)


def score_opportunity(
    quote: ExtendedHoursQuote,
    technical: TechnicalContext,
    news: NewsIntelligenceSummary,
    remaining_move: RemainingMoveAssessment,
    market_context: MarketContextSnapshot,
    ranking_cfg: Optional[RankingConfig] = None,
    liquidity_cfg: Optional[LiquidityLimitsConfig] = None,
) -> Tuple[OpportunityScoreBreakdown, str, List[str]]:
    """
    Computes an explainable 0-100 opportunity score, liquidity assessment label,
    and list of hard rejection reasons.
    """
    rcfg = ranking_cfg or RankingConfig()
    lcfg = liquidity_cfg or LiquidityLimitsConfig()
    w = rcfg.weights
    direction = technical.direction if technical.direction in (1, -1) else 1

    components: Dict[str, float] = {}
    penalties: Dict[str, float] = {}
    rejections: List[str] = list(remaining_move.rejection_reasons)

    # 1. Existing technical setup quality (0..weight)
    w_tech = w.get("technical_setup", 20.0)
    tech_norm = 0.0
    if technical.existing_composite_score > 0:
        tech_norm = min(1.0, technical.existing_composite_score / 100.0)
    elif technical.setup_label in ("Breakout", "Retest"):
        tech_norm = 0.70
    elif technical.setup_label == "VCP":
        tech_norm = 0.60
    else:
        tech_norm = 0.15
    if technical.rsi_14 is not None:
        # Reward healthy swing momentum (50-72 for long, 28-50 for short); penalize extreme exhaustion
        if direction == 1 and 50.0 <= technical.rsi_14 <= 72.0:
            tech_norm = min(1.0, tech_norm + 0.10)
        elif direction == 1 and technical.rsi_14 > 78.0:
            tech_norm = max(0.0, tech_norm - 0.15)
    components["technical_setup"] = round(w_tech * tech_norm, 2)

    # 2. Remaining upside & $5/$7.50/$10 feasibility (0..weight)
    w_rem = w.get("remaining_upside", 18.0)
    rem_norm = 0.0
    if remaining_move.move_status == MoveStatus.EARLY:
        rem_norm = 0.65
    elif remaining_move.move_status == MoveStatus.DEVELOPING:
        rem_norm = 0.50
    elif remaining_move.move_status == MoveStatus.LATE:
        rem_norm = 0.20
    elif remaining_move.move_status == MoveStatus.EXHAUSTED:
        rem_norm = 0.0

    # Bonus for realistic $5 / $7.50 / $10 availability (score/label per A3)
    feas = remaining_move.dollar_feasibility
    if feas.get(10.0) and feas[10.0].available:
        rem_norm = min(1.0, rem_norm + 0.35)
    elif feas.get(7.5) and feas[7.5].available:
        rem_norm = min(1.0, rem_norm + 0.28)
    elif feas.get(5.0) and feas[5.0].available:
        rem_norm = min(1.0, rem_norm + 0.20)
    components["remaining_upside"] = round(w_rem * rem_norm, 2)

    # 3. News catalyst strength (0..weight)
    w_news = w.get("news_catalyst", 14.0)
    news_norm = 0.0
    if news.top_catalyst is not None:
        aligned = (
            (direction == 1 and news.top_catalyst.market_reaction in ("POSITIVE", "NEUTRAL"))
            or (direction == -1 and news.top_catalyst.market_reaction in ("NEGATIVE", "NEUTRAL"))
        )
        if aligned:
            news_norm = min(1.0, news.aggregate_score / 100.0)
        else:
            # Opposing material catalyst penalizes setup
            news_norm = 0.0
            if news.top_catalyst.is_material:
                penalties["opposing_catalyst"] = -12.0
    components["news_catalyst"] = round(w_news * news_norm, 2)

    # 4. Pre-market momentum (0..weight)
    w_pm = w.get("premarket_momentum", 10.0)
    gap = quote.gap_pct
    pm_norm = 0.0
    if gap is not None:
        dir_gap = gap * direction
        if 0.5 <= dir_gap <= 3.5:
            pm_norm = 1.0   # Sweet spot: clear pre-market interest without exhaustion
        elif 3.5 < dir_gap <= 5.5:
            pm_norm = 0.65
        elif 0.1 <= dir_gap < 0.5:
            pm_norm = 0.45
        elif dir_gap > 5.5:
            pm_norm = 0.20  # Overextended gap risk
    components["premarket_momentum"] = round(w_pm * pm_norm, 2)

    # 5. Relative volume (0..weight)
    w_rvol = w.get("relative_volume", 8.0)
    rvol = quote.premarket_rvol if quote.premarket_rvol is not None else technical.rvol_1h
    if rvol is not None:
        rvol_norm = 1.0 if rvol >= 2.0 else (0.75 if rvol >= 1.5 else (0.50 if rvol >= 1.2 else 0.20))
    else:
        rvol_norm = 0.0
    components["relative_volume"] = round(w_rvol * rvol_norm, 2)

    # 6. Overhead resistance headroom (0..weight)
    w_res = w.get("resistance_overhead", 8.0)
    if remaining_move.distance_to_next_resistance_usd is None:
        res_norm = 0.75  # Clear sky / no nearby overhead swing resistance
    elif remaining_move.remaining_upside_usd and remaining_move.remaining_upside_usd > 0:
        ratio = remaining_move.distance_to_next_resistance_usd / remaining_move.remaining_upside_usd
        res_norm = 1.0 if ratio >= 1.1 else (0.65 if ratio >= 0.75 else 0.25)
    else:
        res_norm = 0.30
    components["resistance_overhead"] = round(w_res * res_norm, 2)

    # 7. Market & sector alignment (0..weight)
    w_mkt = w.get("market_sector_alignment", 8.0)
    mkt_norm = 0.50
    if market_context.broad_regime == "BULLISH":
        mkt_norm = 1.0 if direction == 1 else 0.20
    elif market_context.broad_regime == "RISK_OFF":
        mkt_norm = 0.0 if direction == 1 else 1.0
        if direction == 1 and market_context.downside_risk_flag:
            penalties["broad_market_downside_risk"] = -15.0
    elif market_context.broad_regime == "CAUTIOUS":
        mkt_norm = 0.35 if direction == 1 else 0.75
    components["market_sector_alignment"] = round(w_mkt * mkt_norm, 2)

    # 8. Liquidity & actual spread quality (0..weight)
    w_liq = w.get("liquidity", 6.0)
    spread = quote.spread_pct
    if quote.quote_status == DataStatus.STALE:
        liq_norm = 0.0
        liq_label = "STALE_QUOTE"
        rejections.append("STALE_QUOTE: Quote timestamp exceeded freshness limit")
    elif spread is None:
        liq_norm = 0.25
        liq_label = "UNAVAILABLE_L1_BOOK (reduced confidence)"
        penalties["missing_l1_quotes"] = -round(rcfg.missing_data_confidence_penalty * 0.5, 2)
    elif spread > lcfg.max_spread_pct:
        liq_norm = 0.0
        liq_label = f"WIDE_SPREAD ({spread:.2f}% > {lcfg.max_spread_pct:.2f}%)"
        rejections.append(f"WIDE_SPREAD: Actual spread {spread:.2f}% exceeds max {lcfg.max_spread_pct:.2f}%")
    elif spread <= 0.15:
        liq_norm = 1.0
        liq_label = f"LIQUID (spread {spread:.2f}%, feed={quote.feed_scope})"
    else:
        liq_norm = 0.65
        liq_label = f"ACCEPTABLE (spread {spread:.2f}%, feed={quote.feed_scope})"

    if quote.avg_daily_volume is not None and quote.avg_daily_volume < lcfg.min_avg_daily_volume:
        rejections.append(
            f"LOW_AVG_VOLUME: ADV {quote.avg_daily_volume:,.0f} below minimum {lcfg.min_avg_daily_volume:,.0f}"
        )
    components["liquidity"] = round(w_liq * liq_norm, 2)

    # 9. Risk/Reward ratio (0..weight)
    w_rr = w.get("risk_reward", 8.0)
    rr = remaining_move.risk_reward_ratio
    if rr is None:
        rr_norm = 0.0
    elif rr >= 2.5:
        rr_norm = 1.0
    elif rr >= 1.8:
        rr_norm = 0.80
    elif rr >= 1.5:
        rr_norm = 0.60
    else:
        rr_norm = 0.15
    components["risk_reward"] = round(w_rr * rr_norm, 2)

    # 10. Late-chase penalty + missing-data penalty + non-negotiable news-only rule
    if remaining_move.is_exhausted:
        penalties["late_chase_exhausted"] = -rcfg.late_chase_penalty_max
    elif remaining_move.is_late_chase:
        penalties["late_chase_extended"] = -round(rcfg.late_chase_penalty_max * 0.6, 2)

    if quote.volume_status == DataStatus.UNAVAILABLE:
        penalties["missing_premarket_volume"] = -round(rcfg.missing_data_confidence_penalty * 0.4, 2)

    # Non-negotiable: News/momentum alone can NEVER create a BUY/SELL opportunity without real VCP/Breakout/Retest structure
    has_tech_structure = (
        technical.setup_label in ("VCP", "Breakout", "Retest")
        or technical.existing_state in ("BUY", "SELL", "CONTRACTION")
    )
    if not has_tech_structure:
        rejections.append("NO_TECHNICAL_SETUP: News/momentum alone cannot generate a BUY/SELL candidate")

    raw_total = sum(components.values()) + sum(penalties.values())
    total = round(max(0.0, min(100.0, raw_total)), 1)

    if total >= 75.0 and not penalties.get("missing_l1_quotes") and not rejections:
        conf = "HIGH"
    elif total >= 55.0 and not rejections:
        conf = "MEDIUM"
    else:
        conf = "LOW"

    breakdown = OpportunityScoreBreakdown(
        total_score=total,
        components=components,
        penalties=penalties,
        confidence_label=conf,
    )
    return breakdown, liq_label, rejections


def rank_opportunities(
    opportunities: List[PreMarketOpportunity],
    ranking_cfg: Optional[RankingConfig] = None,
) -> List[PreMarketOpportunity]:
    """
    Filters out rejected/exhausted items and ranks top opportunities across the
    watchlist. Explicitly permits returning an empty list (0 opportunities).
    """
    rcfg = ranking_cfg or RankingConfig()
    eligible = [
        o for o in opportunities
        if not o.rejection_reasons
        and o.score.total_score >= rcfg.min_score_to_alert
        and o.decision != "REJECTED"
    ]
    eligible.sort(
        key=lambda o: (
            o.score.total_score,
            o.remaining_move.remaining_upside_usd or 0.0,
            o.remaining_move.risk_reward_ratio or 0.0,
        ),
        reverse=True,
    )
    return eligible[: rcfg.max_daily_alerts]
