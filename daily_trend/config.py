"""Frozen, evidence-backed configurations for US & NSE Daily Swing + Monthly Core."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class MonthlyMomentumConfig:
    strategy_name: str = "S5_DUAL_VOLPARITY"
    top_n: int = 8
    min_ret_6m: float = 0.05          # Require >= +5% 6-month (skip-5d) return
    min_vol_63: float = 0.05          # Guard against dead/zero-vol symbols
    rebalance_trading_days: int = 21  # Monthly rebalance cadence
    full_exposure: float = 1.0        # Index > SMA200 AND Index > SMA50
    half_exposure: float = 0.5        # Index > SMA200 ONLY
    cash_exposure: float = 0.0        # Index <= SMA200 -> 100% Cash


@dataclass(frozen=True)
class MarketDailyConfig:
    market: str                        # "US" or "NSE"
    currency: str                      # "$" or "₹"
    timezone: str                      # "America/New_York" or "Asia/Kolkata"
    benchmark_symbol: str              # "SPY" or "^NSEI"
    watchlist_path: str
    swing_strategy: str                # "S1_UNCAPPED_BO20_TRAIL" or "S2_DONCHIAN55_TURTLE"
    breakout_lookback: int             # 20 (US S1) or 55 (NSE S2)
    require_sma200_rising: bool        # True (S1) or False (S2)
    require_above_sma50: bool          # True (S1) or False (S2 checks SMA50 > SMA200)
    regime_sma_length: int             # 50 (US S1) or 200 (NSE S2)
    breakout_vol_mult: Optional[float] # 1.20 (US S1) or None (NSE S2)
    trail_mode: str                    # "CHANDELIER_SMA50" or "LOW20"
    atr_stop_mult: float = 2.5
    chandelier_atr_mult: float = 3.0
    sma_exit_min_days: int = 5
    min_stop_pct: float = 4.0
    max_stop_pct: float = 10.0
    max_gap_cap_pct: float = 2.5       # Skip next-day open if gap > +2.5% above signal close
    max_hold_days: int = 180
    starting_equity: float = 100_000.0
    risk_per_trade_pct: float = 1.25
    max_pos_pct: float = 16.6
    max_active_trades: int = 6
    min_dollar_vol: float = 20_000_000.0
    slippage_pct: float = 0.03
    commission_pct: float = 0.005
    monthly: MonthlyMomentumConfig = MonthlyMomentumConfig()


US_DAILY_CONFIG = MarketDailyConfig(
    market="US",
    currency="$",
    timezone="America/New_York",
    benchmark_symbol="SPY",
    watchlist_path="config/us_watchlist.txt",
    swing_strategy="S1_UNCAPPED_BO20_TRAIL",
    breakout_lookback=20,
    require_sma200_rising=True,
    require_above_sma50=True,
    regime_sma_length=50,
    breakout_vol_mult=1.20,
    trail_mode="CHANDELIER_SMA50",
    starting_equity=100_000.0,
    min_dollar_vol=20_000_000.0,       # $20M/day institutional liquidity floor
    slippage_pct=0.03,
    commission_pct=0.005,              # 0.07% round-trip
)

NSE_DAILY_CONFIG = MarketDailyConfig(
    market="NSE",
    currency="₹",
    timezone="Asia/Kolkata",
    benchmark_symbol="^NSEI",
    watchlist_path="config/nse_watchlist.txt",
    swing_strategy="S2_DONCHIAN55_TURTLE",
    breakout_lookback=55,
    require_sma200_rising=False,
    require_above_sma50=False,
    regime_sma_length=200,
    breakout_vol_mult=None,
    trail_mode="LOW20",
    starting_equity=1_000_000.0,       # ₹10,00,000 paper capital
    min_dollar_vol=100_000_000.0,      # ₹10 Cr/day liquidity floor
    slippage_pct=0.04,
    commission_pct=0.10,               # 0.28% round-trip incl. STT + GST + stamp + brokerage
)


def get_market_config(market: str) -> MarketDailyConfig:
    m = market.strip().upper()
    if m == "US":
        return US_DAILY_CONFIG
    if m == "NSE":
        return NSE_DAILY_CONFIG
    raise ValueError(f"Unsupported market '{market}'. Expected 'US' or 'NSE'.")
