"""
Overnight & Pre-Market Swing Intelligence Engine (US Stocks, 2-5 Trading Days).
Independent, reusable package integrated cleanly alongside the existing VCP breakout scanner.
Zero options trading logic; zero fabricated market data.
"""

from .config import OvernightIntelligenceConfig
from .models import (
    CatalystCategory,
    DataStatus,
    DollarTargetFeasibility,
    EpistemicStatus,
    ExtendedHoursQuote,
    MarketContextSnapshot,
    MoveStatus,
    NewsArticle,
    NewsCatalyst,
    NewsIntelligenceSummary,
    OpenConfirmationOutcome,
    OpenConfirmationResult,
    OpportunityScoreBreakdown,
    PreMarketOpportunity,
    PreTriggerAlertState,
    RemainingMoveAssessment,
    SessionPhase,
    TechnicalContext,
)
from .orchestrator import OvernightIntelligenceEngine
from .pre_trigger_engine import PreTriggerAlertEngine, PreTriggerAlertStore
from .remaining_move import evaluate_remaining_movement
from .news_intelligence import evaluate_news_for_symbol
from .open_confirmation import evaluate_market_open_confirmation
from .ranking import rank_opportunities, score_opportunity
from .telegram_alerts import (
    format_approaching_trigger_alert_html,
    format_open_confirmation_html,
    format_premarket_opportunity_report_html,
)
from .replay_backtest import run_point_in_time_replay
from .paper_tracker import ShadowPaperTradingLedger

__all__ = [
    "OvernightIntelligenceConfig",
    "OvernightIntelligenceEngine",
    "PreTriggerAlertEngine",
    "PreTriggerAlertStore",
    "CatalystCategory",
    "DataStatus",
    "DollarTargetFeasibility",
    "EpistemicStatus",
    "ExtendedHoursQuote",
    "MarketContextSnapshot",
    "MoveStatus",
    "NewsArticle",
    "NewsCatalyst",
    "NewsIntelligenceSummary",
    "OpenConfirmationOutcome",
    "OpenConfirmationResult",
    "OpportunityScoreBreakdown",
    "PreMarketOpportunity",
    "PreTriggerAlertState",
    "RemainingMoveAssessment",
    "SessionPhase",
    "TechnicalContext",
    "evaluate_remaining_movement",
    "evaluate_news_for_symbol",
    "evaluate_market_open_confirmation",
    "rank_opportunities",
    "score_opportunity",
    "format_approaching_trigger_alert_html",
    "format_premarket_opportunity_report_html",
    "format_open_confirmation_html",
    "run_point_in_time_replay",
    "ShadowPaperTradingLedger",
]
