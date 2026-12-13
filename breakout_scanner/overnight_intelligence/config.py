"""
Configuration schema and defaults for the Overnight & Pre-Market Intelligence Engine.
All thresholds are externalized (zero hardcoded magic numbers) and backward compatible.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional
import os
import yaml


@dataclass
class DollarTargetConfig:
    """Configurable per-share dollar movement objectives (not guaranteed targets)."""
    targets_usd: List[float] = field(default_factory=lambda: [5.0, 7.5, 10.0])
    holding_days_min: int = 2
    holding_days_max: int = 5
    # Feasibility heuristics (score/label mode by default; never fabricates movement)
    max_atr_multiple_5d: float = 2.5
    max_move_consumed_ratio: float = 0.60   # >60% of 5d expected move already gone -> LATE_CHASE / MOVE_EXHAUSTED
    min_remaining_rr: float = 1.5
    min_remaining_atr_ratio: float = 0.45   # Remaining upside vs 5d ATR envelope
    hard_reject_below_dollar_target: bool = False  # User choice A3: score/label $5/$7.50/$10 without hard-rejecting solely on dollar target
    hard_reject_min_dollar_target: float = 5.0


@dataclass
class PreTriggerConfig:
    """Configurable pre-trigger proximity tiers and session state machine settings."""
    proximity_tiers_pct: List[float] = field(default_factory=lambda: [5.0, 3.0, 1.0, 0.0])
    alert_db_path: str = "data/premarket_alerts.sqlite"
    max_alert_age_minutes: int = 360
    stale_quote_max_age_seconds: int = 300
    premarket_start_et: str = "04:00"
    regular_open_et: str = "09:30"
    regular_close_et: str = "16:00"
    afterhours_end_et: str = "20:00"
    overnight_start_et: str = "20:00"


@dataclass
class LiquidityLimitsConfig:
    """Actual quote & liquidity thresholds (zero fabrication)."""
    max_spread_pct: float = 0.50
    min_avg_daily_volume: float = 500_000.0
    min_premarket_volume: float = 25_000.0
    min_premarket_rvol: float = 1.25
    require_live_quotes_for_confirmed: bool = True


@dataclass
class NewsConfig:
    """News & catalyst ingestion, dedup, and staleness settings."""
    max_article_age_hours: int = 36
    max_articles_per_symbol: int = 8
    headline_similarity_threshold: float = 0.72
    allow_news_only_signals: bool = False  # Non-negotiable: news alone NEVER creates BUY/SELL


@dataclass
class RankingConfig:
    """Explainable component weights (sum to 100) and alert dispatch thresholds."""
    weights: Dict[str, float] = field(default_factory=lambda: {
        "technical_setup": 20.0,
        "remaining_upside": 18.0,
        "news_catalyst": 14.0,
        "premarket_momentum": 10.0,
        "relative_volume": 8.0,
        "resistance_overhead": 8.0,
        "market_sector_alignment": 8.0,
        "liquidity": 6.0,
        "risk_reward": 8.0,
    })
    late_chase_penalty_max: float = 25.0
    missing_data_confidence_penalty: float = 12.0
    min_score_to_alert: float = 65.0
    max_daily_alerts: int = 5  # Focus on 2-5 high-conviction opportunities, never spam


@dataclass
class ProviderConfig:
    """Provider selection & credential env-var mapping."""
    quote_providers: List[str] = field(default_factory=lambda: ["alpaca", "longbridge", "yfinance"])
    news_providers: List[str] = field(default_factory=lambda: ["finnhub", "alpaca", "longbridge"])
    ohlcv_provider: str = "yfinance"
    alpaca_feed: str = "iex"  # iex (free) | sip (paid) | overnight
    longbridge_enable_overnight: bool = True
    request_timeout_sec: float = 10.0


@dataclass
class OvernightIntelligenceConfig:
    enabled: bool = False  # Feature-flagged OFF by default for 100% backward compatibility
    market: str = "US"
    watchlist_file: str = "config/us_watchlist.txt"
    base_scanner_profile: str = "config/profiles/us_production.yaml"
    display_timezone: str = "Asia/Singapore"
    market_timezone: str = "America/New_York"
    dollar_targets: DollarTargetConfig = field(default_factory=DollarTargetConfig)
    pre_trigger: PreTriggerConfig = field(default_factory=PreTriggerConfig)
    liquidity: LiquidityLimitsConfig = field(default_factory=LiquidityLimitsConfig)
    news: NewsConfig = field(default_factory=NewsConfig)
    ranking: RankingConfig = field(default_factory=RankingConfig)
    providers: ProviderConfig = field(default_factory=ProviderConfig)

    @classmethod
    def from_dict(cls, raw: Optional[Dict[str, Any]]) -> "OvernightIntelligenceConfig":
        raw = raw or {}
        sec = raw.get("overnight_intelligence", raw)
        dt_raw = sec.get("dollar_targets", {}) or {}
        pt_raw = sec.get("pre_trigger", {}) or {}
        liq_raw = sec.get("liquidity", {}) or {}
        news_raw = sec.get("news", {}) or {}
        rk_raw = sec.get("ranking", {}) or {}
        prov_raw = sec.get("providers", {}) or {}

        env_enabled = os.getenv("OVERNIGHT_INTELLIGENCE_ENABLED")
        enabled_val = bool(sec.get("enabled", False))
        if env_enabled is not None:
            enabled_val = env_enabled.strip().lower() in ("1", "true", "yes", "on")

        return cls(
            enabled=enabled_val,
            market=str(sec.get("market", "US")).upper(),
            watchlist_file=str(sec.get("watchlist_file", "config/us_watchlist.txt")),
            base_scanner_profile=str(sec.get("base_scanner_profile", "config/profiles/us_production.yaml")),
            display_timezone=str(sec.get("display_timezone", "Asia/Singapore")),
            market_timezone=str(sec.get("market_timezone", "America/New_York")),
            dollar_targets=DollarTargetConfig(**{k: v for k, v in dt_raw.items() if hasattr(DollarTargetConfig, k)}),
            pre_trigger=PreTriggerConfig(**{k: v for k, v in pt_raw.items() if hasattr(PreTriggerConfig, k)}),
            liquidity=LiquidityLimitsConfig(**{k: v for k, v in liq_raw.items() if hasattr(LiquidityLimitsConfig, k)}),
            news=NewsConfig(**{k: v for k, v in news_raw.items() if hasattr(NewsConfig, k)}),
            ranking=RankingConfig(**{k: v for k, v in rk_raw.items() if hasattr(RankingConfig, k)}),
            providers=ProviderConfig(**{k: v for k, v in prov_raw.items() if hasattr(ProviderConfig, k)}),
        )

    @classmethod
    def from_yaml(cls, path: str | Path) -> "OvernightIntelligenceConfig":
        p = Path(path)
        if not p.is_file():
            return cls()
        data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        return cls.from_dict(data)
