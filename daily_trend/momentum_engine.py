"""
Monthly Core Sleeve: Dual-Regime Inverse-Volatility Momentum (`S5_DUAL_VOLPARITY`)
==================================================================================
Selects Top-8 stocks by 6-month risk-adjusted momentum (`Ret126_Skip5 / Vol63`),
weights them by inverse 63-day volatility (`1 / Vol63`), and scales total portfolio
exposure automatically by benchmark regime:
  - Index > SMA200 AND Index > SMA50 -> 100% Invested (FULL)
  - Index > SMA200 ONLY              ->  50% Invested / 50% Cash (HALF)
  - Index <= SMA200                  ->   0% Invested / 100% Cash (CASH)
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional
import math

import numpy as np
import pandas as pd

from .config import MarketDailyConfig
from .indicators import compute_daily_indicators
from .swing_engine import evaluate_market_regime


@dataclass
class MomentumPick:
    symbol: str
    rank: int
    close: float
    ret_6m_pct: float
    vol_63_pct: float
    mom_score: float              # Ret126_Skip5 / Vol63
    target_weight_pct: float
    target_notional: float
    target_shares: int


@dataclass
class MonthlyBasketPlan:
    market: str
    as_of_date: str
    regime_label: str             # "FULL_100%", "HALF_50%", "CASH_0%"
    target_exposure: float        # 1.0, 0.5, or 0.0
    benchmark_close: Optional[float]
    benchmark_sma50: Optional[float]
    benchmark_sma200: Optional[float]
    equity: float
    picks: List[MomentumPick] = field(default_factory=list)
    buys: List[str] = field(default_factory=list)
    sells: List[str] = field(default_factory=list)
    holds: List[str] = field(default_factory=list)


def compute_monthly_basket(
    frames: Dict[str, pd.DataFrame],
    cfg: MarketDailyConfig,
    equity: float,
    current_symbols: Optional[List[str]] = None,
) -> MonthlyBasketPlan:
    bench_df = frames.get(cfg.benchmark_symbol)
    regime = evaluate_market_regime(bench_df, cfg)
    mc = cfg.monthly

    above200 = bool(regime["above_sma200"])
    above50 = bool(regime["above_sma50"])
    if above200 and above50:
        exposure = mc.full_exposure
        label = "FULL_100%"
    elif above200:
        exposure = mc.half_exposure
        label = "HALF_50%"
    else:
        exposure = mc.cash_exposure
        label = "CASH_0%"

    as_of = regime["as_of_date"] or "UNKNOWN"
    curr_set = {s.upper() for s in (current_symbols or [])}

    if exposure <= 0.0:
        return MonthlyBasketPlan(
            market=cfg.market,
            as_of_date=as_of,
            regime_label=label,
            target_exposure=0.0,
            benchmark_close=regime["close"],
            benchmark_sma50=regime["sma50"],
            benchmark_sma200=regime["sma200"],
            equity=round(equity, 2),
            picks=[],
            buys=[],
            sells=sorted(curr_set),
            holds=[],
        )

    scored = []
    for sym, raw_df in frames.items():
        if sym == cfg.benchmark_symbol:
            continue
        ind = compute_daily_indicators(raw_df)
        if len(ind) < 205:
            continue
        row = ind.iloc[-1]
        sym_date = str(pd.Timestamp(ind.index[-1]).date())
        if regime["as_of_date"] is not None:
            if (pd.Timestamp(regime["as_of_date"]) - pd.Timestamp(sym_date)).days > 4:
                continue

        c = float(row["Close"])
        s200 = float(row["SMA200"])
        r6m = float(row["Ret126_Skip5"])
        v63 = float(row["Vol63"])
        dvol = float(row["DollarVol20"])

        if not (np.isfinite(c) and c > 0 and np.isfinite(s200) and np.isfinite(r6m) and np.isfinite(v63) and np.isfinite(dvol)):
            continue
        if c <= s200 or r6m < mc.min_ret_6m or v63 <= mc.min_vol_63 or dvol < cfg.min_dollar_vol:
            continue

        scored.append((r6m / v63, sym, c, r6m, v63))

    scored.sort(key=lambda x: x[0], reverse=True)
    top = scored[: mc.top_n]

    picks: List[MomentumPick] = []
    if top:
        inv_vols = [1.0 / item[4] for item in top]
        inv_sum = sum(inv_vols)
        for rank_idx, ((mscore, sym, c, r6m, v63), iv) in enumerate(zip(top, inv_vols), start=1):
            w = exposure * (iv / inv_sum)
            notional = equity * w
            shares = int(math.floor(notional / c)) if c > 0 else 0
            picks.append(
                MomentumPick(
                    symbol=sym,
                    rank=rank_idx,
                    close=round(c, 4),
                    ret_6m_pct=round(r6m * 100.0, 2),
                    vol_63_pct=round(v63 * 100.0, 2),
                    mom_score=round(mscore, 3),
                    target_weight_pct=round(w * 100.0, 2),
                    target_notional=round(notional, 2),
                    target_shares=shares,
                )
            )

    target_set = {p.symbol.upper() for p in picks}
    buys = sorted(target_set - curr_set)
    sells = sorted(curr_set - target_set)
    holds = sorted(target_set & curr_set)

    return MonthlyBasketPlan(
        market=cfg.market,
        as_of_date=as_of,
        regime_label=label,
        target_exposure=exposure,
        benchmark_close=regime["close"],
        benchmark_sma50=regime["sma50"],
        benchmark_sma200=regime["sma200"],
        equity=round(equity, 2),
        picks=picks,
        buys=buys,
        sells=sells,
        holds=holds,
    )
