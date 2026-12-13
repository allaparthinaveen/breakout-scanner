"""
Typed domain models for Overnight & Pre-Market Stock Intelligence.
Strictly equity BUY/SELL swing trading (2-5 trading days). Zero options models.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Dict, List, Optional


class DataStatus(str, Enum):
    AVAILABLE = "AVAILABLE"
    PARTIAL = "PARTIAL"
    STALE = "STALE"
    UNAVAILABLE = "UNAVAILABLE"


class SessionPhase(str, Enum):
    OVERNIGHT = "OVERNIGHT"       # 20:00 - 04:00 ET
    PREMARKET = "PREMARKET"       # 04:00 - 09:30 ET
    REGULAR = "REGULAR"           # 09:30 - 16:00 ET
    AFTERHOURS = "AFTERHOURS"     # 16:00 - 20:00 ET
    CLOSED = "CLOSED"             # Weekend / US market holiday


class PreTriggerAlertState(str, Enum):
    OVERNIGHT_DETECTED = "OVERNIGHT_DETECTED"
    PREMARKET_OPPORTUNITY = "PREMARKET_OPPORTUNITY"
    APPROACHING_TRIGGER = "APPROACHING_TRIGGER"
    TRIGGER_REACHED = "TRIGGER_REACHED"
    OPENING_CONFIRMATION_PENDING = "OPENING_CONFIRMATION_PENDING"
    CONFIRMED_ENTRY = "CONFIRMED_ENTRY"
    RETEST_OPPORTUNITY = "RETEST_OPPORTUNITY"
    LATE_CHASE = "LATE_CHASE"
    REJECTED = "REJECTED"
    EXPIRED = "EXPIRED"


class MoveStatus(str, Enum):
    EARLY = "EARLY"
    DEVELOPING = "DEVELOPING"
    LATE = "LATE"
    EXHAUSTED = "EXHAUSTED"
    UNAVAILABLE = "UNAVAILABLE"


class OpenConfirmationOutcome(str, Enum):
    CONFIRMED_BUY = "CONFIRMED BUY"
    CONFIRMED_SELL = "CONFIRMED SELL"
    WAIT_FOR_RETEST = "WAIT FOR RETEST"
    WAIT_FOR_CONFIRMATION = "WAIT FOR CONFIRMATION"
    MOVE_EXHAUSTED = "MOVE EXHAUSTED"
    REJECTED = "REJECTED"


class CatalystCategory(str, Enum):
    EARNINGS_GUIDANCE = "EARNINGS_GUIDANCE"
    ANALYST_RATING = "ANALYST_RATING"
    COMPANY_ANNOUNCEMENT = "COMPANY_ANNOUNCEMENT"
    CONTRACT_PARTNERSHIP = "CONTRACT_PARTNERSHIP"
    PRODUCT_LAUNCH = "PRODUCT_LAUNCH"
    REGULATORY = "REGULATORY"
    INDUSTRY = "INDUSTRY"
    AI_TECHNOLOGY = "AI_TECHNOLOGY"
    SEMICONDUCTOR_INFRA = "SEMICONDUCTOR_INFRA"
    MACROECONOMIC = "MACROECONOMIC"
    OTHER_MATERIAL = "OTHER_MATERIAL"
    NOISE_OR_NONE = "NOISE_OR_NONE"


class EpistemicStatus(str, Enum):
    CONFIRMED = "CONFIRMED"
    SPECULATIVE = "SPECULATIVE"
    UNVERIFIED = "UNVERIFIED"


@dataclass
class ExtendedHoursQuote:
    """
    Actual extended-hours / pre-market / regular quote snapshot.
    Missing fields remain None; never fabricated.
    """
    symbol: str
    provider: str
    session_phase: SessionPhase
    as_of_utc: Optional[datetime] = None
    prev_close: Optional[float] = None
    overnight_price: Optional[float] = None
    premarket_price: Optional[float] = None
    premarket_high: Optional[float] = None
    premarket_low: Optional[float] = None
    last_price: Optional[float] = None
    bid: Optional[float] = None
    ask: Optional[float] = None
    bid_size: Optional[float] = None
    ask_size: Optional[float] = None
    premarket_volume: Optional[float] = None
    regular_volume: Optional[float] = None
    avg_daily_volume: Optional[float] = None
    premarket_rvol: Optional[float] = None
    rvol_baseline_desc: Optional[str] = None
    feed_scope: str = "UNKNOWN"  # e.g., "iex", "sip", "overnight", "longbridge_lv1", "yfinance_ohlcv_only"
    quote_status: DataStatus = DataStatus.UNAVAILABLE
    volume_status: DataStatus = DataStatus.UNAVAILABLE
    notes: List[str] = field(default_factory=list)

    @property
    def effective_price(self) -> Optional[float]:
        for val in (self.premarket_price, self.overnight_price, self.last_price):
            if val is not None and val > 0:
                return float(val)
        return None

    @property
    def gap_pct(self) -> Optional[float]:
        px = self.effective_price
        if px is None or self.prev_close is None or self.prev_close <= 0:
            return None
        return round(((px - self.prev_close) / self.prev_close) * 100.0, 3)

    @property
    def spread_pct(self) -> Optional[float]:
        if self.bid is None or self.ask is None or self.bid <= 0 or self.ask <= 0 or self.bid >= self.ask:
            return None
        return round(((self.ask - self.bid) / self.ask) * 100.0, 4)


@dataclass
class NewsArticle:
    """Raw normalized news item from a verified provider."""
    symbol: str
    headline: str
    summary: str
    source: str
    url: str
    published_at_utc: datetime
    provider: str
    related_symbols: List[str] = field(default_factory=list)


@dataclass
class NewsCatalyst:
    """Evaluated catalyst record answering the 7 required catalyst questions."""
    article: NewsArticle
    category: CatalystCategory
    what_happened: str
    published_at_utc: datetime
    is_material: bool
    market_reaction: str          # "POSITIVE" | "NEGATIVE" | "MIXED" | "NEUTRAL" | "UNAVAILABLE"
    priced_in_assessment: str     # "NOT_PRICED_IN" | "PARTIALLY_PRICED_IN" | "LIKELY_PRICED_IN" | "UNKNOWN"
    further_move_plausible: bool
    epistemic_status: EpistemicStatus
    catalyst_score: float         # 0-100 component score
    reasoning: str


@dataclass
class NewsIntelligenceSummary:
    symbol: str
    status: DataStatus
    catalysts: List[NewsCatalyst] = field(default_factory=list)
    duplicates_removed: int = 0
    stale_removed: int = 0
    top_catalyst: Optional[NewsCatalyst] = None
    aggregate_score: float = 0.0
    dominant_sentiment: str = "NEUTRAL"
    notes: List[str] = field(default_factory=list)


@dataclass
class TechnicalContext:
    """Reuses existing BreakoutEngine outputs plus incremental RSI/VWAP/ORB metrics."""
    symbol: str
    direction: int = 1  # +1 LONG, -1 SHORT, 0 NEUTRAL
    existing_state: str = "IDLE"
    setup_label: str = "NONE"  # e.g., "VCP", "Breakout", "Retest"
    breakout_trigger: Optional[float] = None
    support_level: Optional[float] = None
    resistance_level: Optional[float] = None
    next_resistance_level: Optional[float] = None
    consolidation_range_pct: Optional[float] = None
    atr_1h: Optional[float] = None
    atr_daily: Optional[float] = None
    rsi_14: Optional[float] = None
    sma_20: Optional[float] = None
    sma_50: Optional[float] = None
    intraday_vwap: Optional[float] = None
    vwap_status: DataStatus = DataStatus.UNAVAILABLE
    relative_strength_pct: Optional[float] = None
    rs_trend: Optional[str] = None
    rvol_1h: Optional[float] = None
    retest_history_count: int = 0
    failed_breakouts_in_base: int = 0
    existing_composite_score: int = 0
    existing_composite_grade: str = ""
    distance_to_trigger_pct: Optional[float] = None
    distance_to_resistance_pct: Optional[float] = None
    distance_to_support_pct: Optional[float] = None
    opening_range_high: Optional[float] = None
    opening_range_low: Optional[float] = None


@dataclass
class DollarTargetFeasibility:
    target_usd: float
    available: bool
    required_pct_move: Optional[float]
    atr_multiple_5d: Optional[float]
    blocked_by_resistance: bool
    note: str


@dataclass
class RemainingMoveAssessment:
    """Core $5 / $7.50 / $10 remaining price movement & exhaustion analysis."""
    symbol: str
    direction: int
    realistic_entry: Optional[float]
    stop_loss: Optional[float]
    target_1: Optional[float]
    target_2: Optional[float]
    expected_5d_move_usd: Optional[float]
    already_moved_usd: Optional[float]
    move_consumed_ratio: Optional[float]
    remaining_upside_usd: Optional[float]
    remaining_downside_usd: Optional[float]
    distance_to_next_resistance_usd: Optional[float]
    risk_reward_ratio: Optional[float]
    estimated_friction_usd: Optional[float]
    estimated_friction_r: Optional[float]
    volatility_regime: str
    holding_period_days: str = "2-5 trading days"
    move_status: MoveStatus = MoveStatus.UNAVAILABLE
    dollar_feasibility: Dict[float, DollarTargetFeasibility] = field(default_factory=dict)
    is_late_chase: bool = False
    is_exhausted: bool = False
    rejection_reasons: List[str] = field(default_factory=list)


@dataclass
class MarketContextSnapshot:
    """Broader US market & sector conditions."""
    as_of_utc: datetime
    status: DataStatus
    spy_change_pct: Optional[float] = None
    qqq_change_pct: Optional[float] = None
    iwm_change_pct: Optional[float] = None
    smh_change_pct: Optional[float] = None
    xlk_change_pct: Optional[float] = None
    vix_level: Optional[float] = None
    broad_regime: str = "UNKNOWN"       # BULLISH | NEUTRAL | CAUTIOUS | RISK_OFF | UNKNOWN
    sector_etf_changes: Dict[str, Optional[float]] = field(default_factory=dict)
    macro_events_today: List[str] = field(default_factory=list)
    major_earnings_today: List[str] = field(default_factory=list)
    macro_headlines: List[str] = field(default_factory=list)
    downside_risk_flag: bool = False
    notes: List[str] = field(default_factory=list)


@dataclass
class OpenConfirmationResult:
    """Separate post-9:30 ET regular-session confirmation assessment."""
    symbol: str
    outcome: OpenConfirmationOutcome
    evaluated_at_utc: datetime
    open_price: Optional[float]
    vs_premarket_range: str  # ABOVE_PM_HIGH | INSIDE_PM_RANGE | BELOW_PM_LOW | UNAVAILABLE
    opening_volume_ratio: Optional[float]
    spread_pct: Optional[float]
    spread_ok: Optional[bool]
    orb_status: str          # BREAKOUT | BREAKDOWN | INSIDE | UNAVAILABLE
    vwap_aligned: Optional[bool]
    vcp_confirmed: bool
    retest_quality: str      # STRONG | DEVELOPING | NONE
    continuation_vs_reversal: str  # CONTINUATION | REVERSAL | CHOP | UNAVAILABLE
    reasons: List[str] = field(default_factory=list)


@dataclass
class OpportunityScoreBreakdown:
    total_score: float
    components: Dict[str, float]
    penalties: Dict[str, float]
    confidence_label: str  # HIGH | MEDIUM | LOW (explicitly NOT an OOS probability)
    calibration_disclaimer: str = "Component score is heuristic/uncalibrated; not a validated win probability."


@dataclass
class PreMarketOpportunity:
    symbol: str
    direction: int
    direction_label: str  # "LONG CANDIDATE" | "SHORT CANDIDATE" | "NEUTRAL"
    alert_state: PreTriggerAlertState
    decision: str         # WATCH | APPROACHING | WAIT | CONFIRMED | REJECTED
    quote: ExtendedHoursQuote
    technical: TechnicalContext
    news: NewsIntelligenceSummary
    remaining_move: RemainingMoveAssessment
    market_context: MarketContextSnapshot
    move_attribution: str  # COMPANY_SPECIFIC | SECTOR_DRIVEN | MARKET_DRIVEN | MIXED | UNKNOWN
    liquidity_assessment: str
    score: OpportunityScoreBreakdown
    rejection_reasons: List[str] = field(default_factory=list)
    reasoning: str = ""
    proximity_tier_hit: Optional[float] = None
    open_confirmation: Optional[OpenConfirmationResult] = None
    generated_at_utc: Optional[datetime] = None
