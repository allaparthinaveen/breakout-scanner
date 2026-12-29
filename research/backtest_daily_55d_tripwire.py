#!/usr/bin/env python3
"""
Phase 3: Reproducible 5-Year Historical Benchmark for `DAILY_55D` Live Pivot Breakouts
======================================================================================
Reproduces the exact `build_daily_pivot_armed_candidates()` + live tripwire trigger
rules on cached daily OHLCV history (`data/research_daily/*_1d.pkl` and
`data/research_etf/{SPY,^NSEI}_1d.pkl`) over the last 5 years (`2021-11-20` to `2026-11-20`).

Rules reproduced 1:1 with `daily_trend/swing_engine.py` & `fast_trigger/tripwire.py`:
  1. Benchmark bull regime (`SPY > SMA50` for US; `^NSEI > SMA200` for NSE) on bar t.
  2. Liquidity floor (`DollarVol20 >= $20M` US / `>= ₹10Cr` NSE).
  3. Stage-2 uptrend: `Close > SMA50 > SMA200` and `SMA200 > SMA200_Prev20`.
  4. Relative strength: `RS60 = (Ret60_stock - Ret60_bench) * 100 >= 0.0%`.
  5. Armed below 55-day High: `Close[t] < High55[t]` and within `<= 5.0%` below pivot.
  6. Next-day (`t+1`) live tripwire cross:
       - Min push `+0.15%` (`trig = pivot * 1.0015`)
       - Gap cap `+1.50%` (skip if `Open[t+1] > pivot * 1.015`)
       - Fill at `Open[t+1]` if `Open[t+1] >= trig`, else `trig` if `High[t+1] >= trig`.
  7. Initial stop: `compute_initial_stop(pivot, ATR14[t], cfg)` (`2.5 * ATR14`, clamped `[4%, 10%]`).
  8. Exit: Uncapped 20-day Low monotonic trailing stop (`Low20_Curr`, max hold 180d,
     conservative gap-through-open and intrabar-stop-first execution).
  9. Costs applied on BOTH entry and exit:
       - US:  0.03% slippage + 0.005% commission each way (0.07% round-trip)
       - NSE: 0.04% slippage + 0.10% commission/STT/GST each way (0.28% round-trip)

IMPORTANT — SURVIVORSHIP BIAS DISCLOSURE:
  The cached stock universe consists of the CURRENT 2026 watchlists (`config/us_watchlist.txt`
  and `config/nse_watchlist.txt`). Historically delisted, merged, or collapsed stocks that
  exited the index/watchlist prior to 2026 are NOT present in the sample. Therefore, the
  reported 5-year Profit Factor and Mean R are UPPER-BOUND historical estimates and MUST
  be validated out-of-sample on live forward logs (`data/fast_trigger/tripwire_events.jsonl`).
"""
from __future__ import annotations

import glob
from pathlib import Path
from typing import Any, Dict, List

import numpy as np
import pandas as pd

from daily_trend.config import MarketDailyConfig, get_market_config
from daily_trend.indicators import compute_daily_indicators
from daily_trend.swing_engine import compute_initial_stop


def _profit_factor(r_vals: np.ndarray) -> float:
    gross_win = float(np.sum(r_vals[r_vals > 0]))
    gross_loss = float(abs(np.sum(r_vals[r_vals < 0])))
    if gross_loss <= 1e-12:
        return float("inf") if gross_win > 0 else 0.0
    return gross_win / gross_loss


def _load_bench(cfg: MarketDailyConfig) -> pd.DataFrame:
    p = Path(f"data/research_etf/{cfg.benchmark_symbol}_1d.pkl")
    df = pd.read_pickle(p).copy()
    if df.index.tz is not None:
        df.index = df.index.tz_localize(None)
    df.index = df.index.normalize()
    return compute_daily_indicators(df)


def run_daily_55d_backtest(
    market: str,
    lookback_years: int = 5,
    pivot_lookback: int = 55,
    max_below_pivot_pct: float = 5.0,
    min_extension_pct: float = 0.15,
    max_extension_pct: float = 1.50,
) -> pd.DataFrame:
    cfg = get_market_config(market)
    bench = _load_bench(cfg)
    max_date = bench.index.max()
    start_date = max_date - pd.DateOffset(years=lookback_years)

    bench_sma_col = "SMA50" if cfg.regime_sma_length <= 50 else "SMA200"
    bench_bull = (bench["Close"] > bench[bench_sma_col]).fillna(False).to_dict()
    bench_ret60 = bench["Ret60"].fillna(0.0).to_dict()

    slip = cfg.slippage_pct / 100.0
    comm = cfg.commission_pct / 100.0
    min_push_mult = 1.0 + min_extension_pct / 100.0
    max_cap_mult = 1.0 + max_extension_pct / 100.0

    trades: List[Dict[str, Any]] = []
    sym_count = 0

    for p in sorted(glob.glob("data/research_daily/*_1d.pkl")):
        sym = Path(p).name.replace("_1d.pkl", "")
        is_nse = sym.endswith(".NS") or sym.endswith(".BO")
        if (market == "NSE") != is_nse:
            continue
        sym_count += 1
        try:
            raw = pd.read_pickle(p)
        except Exception:
            continue
        if len(raw) < 220:
            continue
        if raw.index.tz is not None:
            raw = raw.copy()
            raw.index = raw.index.tz_localize(None)
        raw.index = raw.index.normalize()

        ind = compute_daily_indicators(raw)
        opens = ind["Open"].to_numpy(dtype=float)
        highs = ind["High"].to_numpy(dtype=float)
        lows = ind["Low"].to_numpy(dtype=float)
        closes = ind["Close"].to_numpy(dtype=float)
        atrs = ind["ATR14"].to_numpy(dtype=float)
        s50s = ind["SMA50"].to_numpy(dtype=float)
        s200s = ind["SMA200"].to_numpy(dtype=float)
        s200_p20 = ind["SMA200_Prev20"].to_numpy(dtype=float)
        dvols = ind["DollarVol20"].to_numpy(dtype=float)
        ret60s = ind["Ret60"].to_numpy(dtype=float)
        low20s = ind["Low20_Curr"].to_numpy(dtype=float)
        high55s = ind["High"].rolling(pivot_lookback).max().to_numpy(dtype=float)
        dates = ind.index

        busy_until = -1
        for t in range(205, len(ind) - 2):
            if t <= busy_until:
                continue
            dt_t = dates[t]
            dt_entry = dates[t + 1]
            if dt_entry < start_date:
                continue
            if not bench_bull.get(dt_t, False):
                continue

            c = closes[t]
            atr = atrs[t]
            s50 = s50s[t]
            s200 = s200s[t]
            s200_prev = s200_p20[t]
            dvol = dvols[t]
            r60 = ret60s[t]
            piv = high55s[t]

            if not (np.isfinite(c) and c > 0 and np.isfinite(atr) and atr > 0 and np.isfinite(s50) and np.isfinite(s200) and np.isfinite(s200_prev) and np.isfinite(piv)):
                continue
            if not np.isfinite(dvol) or dvol < cfg.min_dollar_vol:
                continue
            # Exact `build_daily_pivot_armed_candidates` Stage-2 + RS60 + below-pivot checks
            if not (c > s50 and s50 > s200 and s200 > s200_prev):
                continue
            b_r60 = bench_ret60.get(dt_t)
            if b_r60 is None or not np.isfinite(r60) or (r60 - float(b_r60)) < 0.0:
                continue
            if c >= piv:
                continue
            dist_pct = (piv - c) / piv * 100.0
            if dist_pct > max_below_pivot_pct:
                continue

            init_stop = compute_initial_stop(piv, atr, cfg)
            if init_stop <= 0 or init_stop >= piv:
                continue

            # Next-session live tripwire cross on bar t+1
            trig = piv * min_push_mult
            cap = piv * max_cap_mult
            o1, h1, l1 = opens[t + 1], highs[t + 1], lows[t + 1]
            if o1 > cap:
                continue
            if o1 >= trig:
                raw_in = o1
            elif h1 >= trig:
                raw_in = trig
            else:
                continue

            eff_in = raw_in * (1.0 + slip)
            risk_ps = eff_in - init_stop
            if risk_ps <= 0:
                continue

            # Simulate uncapped 20-day Low trailing stop exit (conservative stop-first)
            exit_idx = min(len(ind) - 1, t + 1 + cfg.max_hold_days)
            exit_px = closes[exit_idx]
            exit_reason = "TIME_MAX_HOLD"
            if l1 <= init_stop:
                exit_idx = t + 1
                exit_px = min(o1, init_stop) if o1 < init_stop else init_stop
                exit_reason = "STOP_SAME_DAY"
            else:
                curr_stop = init_stop
                if np.isfinite(low20s[t + 1]):
                    curr_stop = max(curr_stop, float(low20s[t + 1]))
                for k in range(t + 2, exit_idx + 1):
                    if opens[k] <= curr_stop:
                        exit_idx = k
                        exit_px = opens[k]
                        exit_reason = "STOP_GAP_OPEN"
                        break
                    if lows[k] <= curr_stop:
                        exit_idx = k
                        exit_px = curr_stop
                        exit_reason = "STOP_TRAIL_HIT"
                        break
                    if np.isfinite(low20s[k]):
                        curr_stop = max(curr_stop, float(low20s[k]))

            net_pnl_ps = (exit_px * (1.0 - slip) - eff_in) - (raw_in + exit_px) * comm
            net_r = net_pnl_ps / risk_ps
            trades.append({
                "market": market,
                "symbol": sym,
                "entry_date": dt_entry,
                "exit_date": dates[exit_idx],
                "year": int(dt_entry.year),
                "pivot": piv,
                "entry_price": raw_in,
                "initial_stop": init_stop,
                "exit_price": exit_px,
                "days_held": int(exit_idx - (t + 1)),
                "exit_reason": exit_reason,
                "net_r": float(net_r),
                "net_ret_pct": float(net_pnl_ps / raw_in * 100.0),
            })
            busy_until = exit_idx

    df = pd.DataFrame(trades)
    df.attrs["sym_count"] = sym_count
    df.attrs["window"] = (str(start_date.date()), str(max_date.date()))
    return df


def print_report(market: str, df: pd.DataFrame) -> None:
    cfg = get_market_config(market)
    rt_cost_pct = 2.0 * (cfg.slippage_pct + cfg.commission_pct)
    w_start, w_end = df.attrs.get("window", ("?", "?"))
    sym_count = df.attrs.get("sym_count", 0)

    print("\n" + "=" * 86)
    print(f" {market} DAILY_55D LIVE PIVOT BREAKOUT — 5Y REPRODUCIBLE BENCHMARK ({w_start} .. {w_end})")
    print(f" Universe: {sym_count} current 2026 watchlist symbols | Costs: {rt_cost_pct:.3f}% RT | Trail: LOW20 Uncapped")
    print("=" * 86)
    if df.empty:
        print("  No trades generated.")
        return

    def _fmt_row(lbl: str, sub: pd.DataFrame) -> str:
        r = sub["net_r"].to_numpy(dtype=float)
        wr = float((r > 0).mean() * 100.0)
        pf = _profit_factor(r)
        mean_r = float(np.mean(r))
        med_r = float(np.median(r))
        p90_r = float(np.percentile(r, 90))
        avg_d = float(sub["days_held"].mean())
        return (
            f"  {lbl:8s} | N={len(sub):4d} | WR={wr:5.1f}% | PF={pf:5.2f} | "
            f"Mean={mean_r:+6.3f}R | Med={med_r:+6.3f}R | P90={p90_r:+6.2f}R | AvgHold={avg_d:4.1f}d"
        )

    print(_fmt_row("ALL 5Y", df))
    print("  " + "-" * 82)
    for yr in sorted(df["year"].unique()):
        print(_fmt_row(str(yr), df[df["year"] == yr]))


def main() -> None:
    print("!" * 86)
    print(" SURVIVORSHIP BIAS DISCLOSURE:")
    print("   Uses CURRENT 2026 US/NSE watchlists (data/research_daily/*_1d.pkl).")
    print("   Historically delisted/dropped stocks are absent -> PF & Mean R are UPPER BOUNDS.")
    print("   Forward out-of-sample verification is logged in data/fast_trigger/tripwire_events.jsonl.")
    print("!" * 86)
    for m in ("US", "NSE"):
        df = run_daily_55d_backtest(m, lookback_years=5)
        print_report(m, df)


if __name__ == "__main__":
    main()
