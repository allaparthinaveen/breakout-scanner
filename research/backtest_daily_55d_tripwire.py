#!/usr/bin/env python3
"""
Phase 3: Reproducible 5-Year Historical Benchmark & Portfolio Simulation for `DAILY_55D`
========================================================================================
Reproduces the exact `build_daily_pivot_armed_candidates()` entry rules and the EXACT
shared `daily_trend.swing_engine.simulate_daily_55d_exit()` exit engine on cached daily
OHLCV history (`data/research_daily/*_1d.pkl` and `data/research_etf/{SPY,^NSEI}_1d.pkl`).

Includes BOTH:
  1. Unconstrained per-trade signal diagnostics (all triggers, 1 open position per symbol).
  2. Realistic Portfolio Simulation matching `daily_trend/config.py`:
       - Max active positions: `cfg.max_active_trades` (6)
       - Risk sizing: `cfg.risk_per_trade_pct` (1.25% of equity per trade)
       - Max single-position cap: `cfg.max_pos_pct` (16.6% of equity)
       - Strict cash constraint (no leverage / no margin)
       - Same-day priority ranking: exact live `DAILY_55D` score (RS60 + pivot proximity)
       - Reports CAGR, Total Return %, Max Drawdown %, and Alpha vs SPY (US) / ^NSEI
         (NSE) Buy-and-Hold, overall 5Y AND per calendar year.

IMPORTANT — IN-SAMPLE & SURVIVORSHIP BIAS DISCLOSURE:
  1. NO TRAIN/TEST SPLIT: This is an IN-SAMPLE historical backtest (NOT out-of-sample).
     Prospective out-of-sample evaluation comes strictly from live forward logs in
     `data/fast_trigger/tripwire_events.jsonl`.
  2. SURVIVORSHIP BIAS: Uses the CURRENT 2026 watchlists (`config/us_watchlist.txt` and
     `config/nse_watchlist.txt`). Historically delisted/dropped stocks are absent, so
     historical PF, Mean R, and CAGR are UPPER-BOUND estimates.
"""
from __future__ import annotations

import glob
import math
from pathlib import Path
from typing import Any, Dict, List, Tuple

import numpy as np
import pandas as pd

from daily_trend.config import MarketDailyConfig, get_market_config
from daily_trend.indicators import compute_daily_indicators
from daily_trend.swing_engine import (
    compute_initial_stop,
    compute_position_shares,
    simulate_daily_55d_exit,
)


def _profit_factor(r_vals: np.ndarray) -> float:
    gross_win = float(np.sum(r_vals[r_vals > 0]))
    gross_loss = float(abs(np.sum(r_vals[r_vals < 0])))
    if gross_loss <= 1e-12:
        return float("inf") if gross_win > 0 else 0.0
    return gross_win / gross_loss


def _max_drawdown_pct(equity_series: pd.Series) -> float:
    if equity_series.empty:
        return 0.0
    vals = equity_series.to_numpy(dtype=float)
    peak = np.maximum.accumulate(vals)
    dd = (vals - peak) / np.where(peak > 0, peak, 1.0) * 100.0
    return float(np.min(dd))


def _cagr_pct(start_val: float, end_val: float, n_days: int) -> float:
    if start_val <= 0 or end_val <= 0 or n_days <= 0:
        return 0.0
    years = n_days / 252.0
    return float(((end_val / start_val) ** (1.0 / years) - 1.0) * 100.0)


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
) -> Tuple[pd.DataFrame, pd.DataFrame, Dict[str, pd.DataFrame]]:
    """
    Collects all `DAILY_55D` live-trigger signals over the 5Y window using the EXACT shared
    `simulate_daily_55d_exit()` exit engine. Returns `(trades_df, bench_df, ind_frames)`.
    """
    cfg = get_market_config(market)
    bench = _load_bench(cfg)
    max_date = bench.index.max()
    start_date = max_date - pd.DateOffset(years=lookback_years)

    bench_sma_col = "SMA50" if cfg.regime_sma_length <= 50 else "SMA200"
    bench_bull = (bench["Close"] > bench[bench_sma_col]).fillna(False).to_dict()
    bench_ret60 = bench["Ret60"].fillna(0.0).to_dict()

    min_push_mult = 1.0 + min_extension_pct / 100.0
    max_cap_mult = 1.0 + max_extension_pct / 100.0

    trades: List[Dict[str, Any]] = []
    ind_frames: Dict[str, pd.DataFrame] = {}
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
        ind_frames[sym] = ind
        opens = ind["Open"].to_numpy(dtype=float)
        highs = ind["High"].to_numpy(dtype=float)
        closes = ind["Close"].to_numpy(dtype=float)
        atrs = ind["ATR14"].to_numpy(dtype=float)
        s50s = ind["SMA50"].to_numpy(dtype=float)
        s200s = ind["SMA200"].to_numpy(dtype=float)
        s200_p20 = ind["SMA200_Prev20"].to_numpy(dtype=float)
        dvols = ind["DollarVol20"].to_numpy(dtype=float)
        ret60s = ind["Ret60"].to_numpy(dtype=float)
        high55s = ind["High"].rolling(pivot_lookback).max().to_numpy(dtype=float)
        dates = ind.index

        busy_until_date: pd.Timestamp | None = None
        for t in range(205, len(ind) - 2):
            dt_t = dates[t]
            dt_entry = dates[t + 1]
            if dt_entry < start_date:
                continue
            if busy_until_date is not None and dt_t <= busy_until_date:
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

            if not (
                np.isfinite(c) and c > 0 and np.isfinite(atr) and atr > 0
                and np.isfinite(s50) and np.isfinite(s200) and np.isfinite(s200_prev) and np.isfinite(piv)
            ):
                continue
            if not np.isfinite(dvol) or dvol < cfg.min_dollar_vol:
                continue
            if not (c > s50 and s50 > s200 and s200 > s200_prev):
                continue
            b_r60 = bench_ret60.get(dt_t)
            if b_r60 is None or not np.isfinite(r60):
                continue
            rs60_pct = (r60 - float(b_r60)) * 100.0
            if rs60_pct < 0.0:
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
            o1, h1 = opens[t + 1], highs[t + 1]
            if o1 > cap:
                continue
            if o1 >= trig:
                raw_in = o1
            elif h1 >= trig:
                raw_in = trig
            else:
                continue

            # Exact live DAILY_55D rank score (known strictly at EOD t)
            rank_score = round(min(100.0, 75.0 + min(15.0, max(0.0, rs60_pct * 0.75)) + max(0.0, (5.0 - dist_pct) * 2.0)), 2)

            # EXACT shared exit simulator (100% identical to forward backfill!)
            sim = simulate_daily_55d_exit(
                df_daily=ind,
                entry_date=str(dt_entry.date()),
                entry_price=raw_in,
                initial_stop=init_stop,
                slippage_pct=cfg.slippage_pct,
                commission_pct=cfg.commission_pct,
                max_hold_days=cfg.max_hold_days,
            )
            if sim["trade_status"] == "CLOSED":
                exit_dt = pd.Timestamp(sim["exit_date"])
                exit_px = float(sim["exit_price"])
                net_r = float(sim["outcome_r_after_costs"])
                exit_reason = str(sim["exit_reason"])
            else:
                # End-of-backtest mark-to-market close on final bar of dataset
                exit_dt = dates[-1]
                exit_px = float(closes[-1])
                net_r = float(sim["unrealized_r_after_costs"] or 0.0)
                exit_reason = "END_OF_DATA_MTM"

            trades.append({
                "market": market,
                "symbol": sym,
                "entry_date": dt_entry,
                "exit_date": exit_dt,
                "year": int(dt_entry.year),
                "pivot": piv,
                "entry_price": raw_in,
                "initial_stop": init_stop,
                "exit_price": exit_px,
                "days_held": int(sim["days_held"]),
                "exit_reason": exit_reason,
                "rank_score": rank_score,
                "net_r": net_r,
            })
            busy_until_date = exit_dt

    df = pd.DataFrame(trades)
    df.attrs["sym_count"] = sym_count
    df.attrs["window"] = (str(start_date.date()), str(max_date.date()))
    return df, bench, ind_frames


def simulate_portfolio(
    trades_df: pd.DataFrame,
    bench_df: pd.DataFrame,
    ind_frames: Dict[str, pd.DataFrame],
    cfg: MarketDailyConfig,
    lookback_years: int = 5,
) -> Dict[str, Any]:
    """
    Day-by-day realistic portfolio simulation enforcing `cfg.max_active_trades` (6),
    `cfg.risk_per_trade_pct` (1.25%), `cfg.max_pos_pct` (16.6%), and strict `free_cash`.
    Compares Strategy daily equity curve against Buy-and-Hold benchmark (`SPY` / `^NSEI`).
    """
    max_date = bench_df.index.max()
    start_date = max_date - pd.DateOffset(years=lookback_years)
    cal_dates = bench_df.loc[bench_df.index >= start_date].index

    slip = cfg.slippage_pct / 100.0
    comm = cfg.commission_pct / 100.0

    # Group candidate triggers by entry_date, sorted by rank_score DESC (known prior EOD)
    entries_by_date: Dict[pd.Timestamp, List[Dict[str, Any]]] = {}
    if not trades_df.empty:
        for dt, grp in trades_df.sort_values(["entry_date", "rank_score"], ascending=[True, False]).groupby("entry_date"):
            entries_by_date[pd.Timestamp(dt)] = grp.to_dict("records")

    # Fast close lookup per symbol
    close_maps: Dict[str, Dict[pd.Timestamp, float]] = {
        sym: df["Close"].to_dict() for sym, df in ind_frames.items()
    }

    cash = float(cfg.starting_equity)
    open_positions: Dict[str, Dict[str, Any]] = {}
    taken_trades: List[Dict[str, Any]] = []
    skipped_capacity = 0
    skipped_cash_or_dup = 0
    eq_points: List[Tuple[pd.Timestamp, float]] = []

    for dt in cal_dates:
        # 1. Close positions exiting on `dt` BEFORE opening new entries on `dt`
        exiting_syms = [s for s, pos in open_positions.items() if pos["exit_date"] <= dt]
        for sym in exiting_syms:
            pos = open_positions.pop(sym)
            ex_px = float(pos["exit_price"])
            sh = int(pos["shares"])
            proceeds = sh * ex_px * (1.0 - slip) - sh * ex_px * comm
            cash += proceeds
            pos["pnl_dollars"] = proceeds - pos["cost_basis"]
            taken_trades.append(pos)

        # Compute current mark-to-market equity for position sizing
        mtm_open = 0.0
        for sym, pos in open_positions.items():
            px = close_maps.get(sym, {}).get(dt, pos["last_px"])
            pos["last_px"] = float(px)
            mtm_open += pos["shares"] * pos["last_px"]
        curr_equity = cash + mtm_open

        # 2. Evaluate new triggers on `dt` in rank_score order, respecting max 6 positions & free cash
        for cand in entries_by_date.get(dt, []):
            sym = cand["symbol"]
            if sym in open_positions:
                skipped_cash_or_dup += 1
                continue
            if len(open_positions) >= cfg.max_active_trades:
                skipped_capacity += 1
                continue

            raw_in = float(cand["entry_price"])
            init_stop = float(cand["initial_stop"])
            eff_in = raw_in * (1.0 + slip)
            shares = compute_position_shares(
                entry_price=eff_in,
                stop_price=init_stop,
                equity=curr_equity,
                free_cash=cash / (1.0 + comm),
                cfg=cfg,
            )
            if shares <= 0:
                skipped_cash_or_dup += 1
                continue
            cost_basis = shares * eff_in + shares * raw_in * comm
            if cost_basis > cash:
                shares = int(math.floor(cash / (eff_in + raw_in * comm)))
                cost_basis = shares * eff_in + shares * raw_in * comm
            if shares <= 0:
                skipped_cash_or_dup += 1
                continue

            cash -= cost_basis
            pos_rec = dict(cand)
            pos_rec["shares"] = shares
            pos_rec["cost_basis"] = cost_basis
            pos_rec["last_px"] = raw_in

            # Handle same-day stop-out cleanly
            if cand["exit_date"] <= dt:
                ex_px = float(cand["exit_price"])
                proceeds = shares * ex_px * (1.0 - slip) - shares * ex_px * comm
                cash += proceeds
                pos_rec["pnl_dollars"] = proceeds - cost_basis
                taken_trades.append(pos_rec)
            else:
                open_positions[sym] = pos_rec

        # 3. End-of-day mark-to-market equity snapshot
        eod_open = 0.0
        for sym, pos in open_positions.items():
            px = close_maps.get(sym, {}).get(dt, pos["last_px"])
            pos["last_px"] = float(px)
            eod_open += pos["shares"] * pos["last_px"]
        eq_points.append((dt, cash + eod_open))

    eq_series = pd.Series(
        [v for _, v in eq_points],
        index=pd.DatetimeIndex([d for d, _ in eq_points]),
        name="Strategy",
    )
    bench_series = bench_df.loc[eq_series.index, "Close"].astype(float)
    bench_eq = bench_series / float(bench_series.iloc[0]) * float(cfg.starting_equity)

    # Yearly breakdown
    yearly_rows: List[Dict[str, Any]] = []
    years = sorted(eq_series.index.year.unique())
    prev_strat_end = float(cfg.starting_equity)
    prev_bench_end = float(cfg.starting_equity)
    for yr in years:
        s_yr = eq_series[eq_series.index.year == yr]
        b_yr = bench_eq[bench_eq.index.year == yr]
        if s_yr.empty:
            continue
        # Anchor start of calendar year to prior year's ending equity for true annual return
        s_anchor = pd.concat([pd.Series([prev_strat_end]), s_yr.reset_index(drop=True)], ignore_index=True)
        b_anchor = pd.concat([pd.Series([prev_bench_end]), b_yr.reset_index(drop=True)], ignore_index=True)
        s_ret = (float(s_yr.iloc[-1]) / prev_strat_end - 1.0) * 100.0
        b_ret = (float(b_yr.iloc[-1]) / prev_bench_end - 1.0) * 100.0
        s_dd = _max_drawdown_pct(s_anchor)
        b_dd = _max_drawdown_pct(b_anchor)
        n_yr_trades = sum(1 for tr in taken_trades if int(tr["year"]) == int(yr))
        yearly_rows.append({
            "year": int(yr),
            "n_days": len(s_yr),
            "trades": n_yr_trades,
            "strat_ret_pct": s_ret,
            "strat_mdd_pct": s_dd,
            "bench_ret_pct": b_ret,
            "bench_mdd_pct": b_dd,
            "alpha_pct": s_ret - b_ret,
        })
        prev_strat_end = float(s_yr.iloc[-1])
        prev_bench_end = float(b_yr.iloc[-1])

    taken_r = np.array([t["net_r"] for t in taken_trades], dtype=float) if taken_trades else np.array([], dtype=float)
    return {
        "n_days": len(eq_series),
        "start_date": str(eq_series.index[0].date()),
        "end_date": str(eq_series.index[-1].date()),
        "start_equity": float(cfg.starting_equity),
        "end_equity": float(eq_series.iloc[-1]),
        "strat_total_ret_pct": (float(eq_series.iloc[-1]) / float(cfg.starting_equity) - 1.0) * 100.0,
        "strat_cagr_pct": _cagr_pct(float(cfg.starting_equity), float(eq_series.iloc[-1]), len(eq_series)),
        "strat_mdd_pct": _max_drawdown_pct(eq_series),
        "bench_total_ret_pct": (float(bench_eq.iloc[-1]) / float(cfg.starting_equity) - 1.0) * 100.0,
        "bench_cagr_pct": _cagr_pct(float(cfg.starting_equity), float(bench_eq.iloc[-1]), len(bench_eq)),
        "bench_mdd_pct": _max_drawdown_pct(bench_eq),
        "trades_taken": len(taken_trades),
        "open_at_end": len(open_positions),
        "skipped_capacity": skipped_capacity,
        "skipped_cash_or_dup": skipped_cash_or_dup,
        "taken_wr_pct": float((taken_r > 0).mean() * 100.0) if len(taken_r) else 0.0,
        "taken_pf": _profit_factor(taken_r) if len(taken_r) else 0.0,
        "taken_mean_r": float(np.mean(taken_r)) if len(taken_r) else 0.0,
        "yearly": yearly_rows,
    }


def print_report(market: str, df: pd.DataFrame, port: Dict[str, Any]) -> None:
    cfg = get_market_config(market)
    rt_cost_pct = 2.0 * (cfg.slippage_pct + cfg.commission_pct)
    w_start, w_end = df.attrs.get("window", ("?", "?"))
    sym_count = df.attrs.get("sym_count", 0)
    bench_lbl = "SPY" if market == "US" else "NIFTY50 (^NSEI)"

    print("\n" + "=" * 94)
    print(f" {market} DAILY_55D IN-SAMPLE 5Y HISTORICAL BACKTEST & PORTFOLIO SIM ({w_start} .. {w_end})")
    print(
        f" Universe: {sym_count} current 2026 watchlist symbols | Costs: {rt_cost_pct:.3f}% RT | "
        f"MaxPos={cfg.max_active_trades} | Risk={cfg.risk_per_trade_pct}% | MaxPosPct={cfg.max_pos_pct}%"
    )
    print("=" * 94)

    # 1. Portfolio vs Buy-and-Hold Baseline
    print(f"\n  [1. PORTFOLIO SIMULATION (Max {cfg.max_active_trades} Pos, Risk Sizing) vs {bench_lbl} BUY-AND-HOLD]")
    print(
        f"    Taken={port['trades_taken']} (+{port['open_at_end']} open at end) | "
        f"Skipped(6-pos cap)={port['skipped_capacity']} | Skipped(cash/dup)={port['skipped_cash_or_dup']}"
    )
    print(
        f"    Taken Trade Stats: WR={port['taken_wr_pct']:.1f}% | PF={port['taken_pf']:.2f} | Mean={port['taken_mean_r']:+.3f}R"
    )
    print(
        f"    {'Period':8s} | {'Trades':6s} | {'Strat Ret/CAGR':15s} {'Strat MaxDD':11s} | "
        f"{bench_lbl + ' Ret/CAGR':18s} {'Bench MaxDD':11s} | {'Alpha':8s}"
    )
    print("    " + "-" * 88)
    print(
        f"    {'5Y CAGR':8s} | {port['trades_taken']:6d} | "
        f"{port['strat_cagr_pct']:+14.2f}% {port['strat_mdd_pct']:10.2f}% | "
        f"{port['bench_cagr_pct']:+17.2f}% {port['bench_mdd_pct']:10.2f}% | "
        f"{port['strat_cagr_pct'] - port['bench_cagr_pct']:+7.2f}%"
    )
    print(
        f"    {'5Y CUM':8s} | {port['trades_taken']:6d} | "
        f"{port['strat_total_ret_pct']:+14.2f}% {port['strat_mdd_pct']:10.2f}% | "
        f"{port['bench_total_ret_pct']:+17.2f}% {port['bench_mdd_pct']:10.2f}% | "
        f"{port['strat_total_ret_pct'] - port['bench_total_ret_pct']:+7.2f}%"
    )
    print("    " + "-" * 88)
    for row in port["yearly"]:
        print(
            f"    {str(row['year']):8s} | {row['trades']:6d} | "
            f"{row['strat_ret_pct']:+14.2f}% {row['strat_mdd_pct']:10.2f}% | "
            f"{row['bench_ret_pct']:+17.2f}% {row['bench_mdd_pct']:10.2f}% | "
            f"{row['alpha_pct']:+7.2f}%"
        )

    # 2. Unconstrained All-Signals Summary
    if not df.empty:
        print("\n  [2. UNCONSTRAINED ALL-SIGNAL DIAGNOSTICS (No Portfolio Cap)]")
        r = df["net_r"].to_numpy(dtype=float)
        print(
            f"    ALL 5Y   | N={len(df):4d} | WR={(r > 0).mean() * 100.0:5.1f}% | PF={_profit_factor(r):5.2f} | "
            f"Mean={float(np.mean(r)):+6.3f}R | Med={float(np.median(r)):+6.3f}R | P90={float(np.percentile(r, 90)):+6.2f}R"
        )


def main() -> None:
    print("!" * 94)
    print(" IN-SAMPLE & SURVIVORSHIP BIAS DISCLOSURE:")
    print("   1. NO TRAIN/TEST SPLIT: This is an IN-SAMPLE 5Y historical backtest (NOT OOS).")
    print("   2. SURVIVORSHIP BIAS: Uses CURRENT 2026 watchlists (delistings excluded -> upper bound).")
    print("   3. Prospective live verification is logged in data/fast_trigger/tripwire_events.jsonl.")
    print("!" * 94)
    for m in ("US", "NSE"):
        cfg = get_market_config(m)
        df, bench, ind_frames = run_daily_55d_backtest(m, lookback_years=5)
        port = simulate_portfolio(df, bench, ind_frames, cfg, lookback_years=5)
        print_report(m, df, port)


if __name__ == "__main__":
    main()
