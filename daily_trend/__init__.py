"""
Daily Trend & Monthly Momentum Engine (`daily_trend`)
=====================================================
Standalone, zero-BAU-impact package implementing the two strategies proven
across 5Y-10Y US (215) & NSE (192) zero-lookahead benchmarks:
  - Daily Swing Sleeve:
      * US : S1_UNCAPPED_BO20_TRAIL (20d high breakout, Chandelier 3xATR + SMA50 trail)
      * NSE: S2_DONCHIAN55_TURTLE   (55d high breakout, 20d-low monotonic trail)
  - Monthly Core Sleeve:
      * Both US & NSE: S5_DUAL_VOLPARITY (Top-8 vol-adjusted 6M momentum,
        inverse-volatility weighting, Dual-Regime 100%/50%/0% Cash switch).

Default mode is strictly PAPER TRADING (SQLite ledger, zero live broker orders,
zero Telegram alerts unless explicitly enabled).
"""

from .config import MarketDailyConfig, MonthlyMomentumConfig, get_market_config

__all__ = [
    "MarketDailyConfig",
    "MonthlyMomentumConfig",
    "get_market_config",
]
