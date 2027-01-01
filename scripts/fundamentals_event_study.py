#!/usr/bin/env python3
"""
Phase 1b: Point-in-Time Historical Event Study (Read-Only, US Universe)
=======================================================================
Evaluates historical US DAILY_55D breakout events generated using the repo's
existing `daily_trend/swing_engine.py` breakout rules & `simulate_daily_55d_exit()`
simulator over local daily OHLCV bars (`data/research_daily/*_1d.pkl`).

For each historical breakout event at `event_date`, reconstructs fundamentals
strictly point-in-time via `breakout_scanner.fundamentals_lite.build_fundamentals_snapshot`
using ONLY quarters with announcement timestamp strictly <= event_date close UTC.

NSE is excluded per Amendment 8 because the Amendment 6 8-name spot-check failed
(3/8 flagship NSE tickers showed standalone-vs-consolidated mismatches on Yahoo).

MANDATORY CAVEATS (from docs/fundamentals_lite_preregistration.md):
  1. Limited ~2-4 year window (2023-2026) -> primarily one US bull-market regime.
  2. Survivorship bias -> today's static US watchlist (215 tickers); delistings absent.
  3. Yahoo history may be split-adjusted or retroactively restated.
  4. Yahoo quarterly_income_stmt caps non-null revenue at 5 quarters -> strict PIT
     revenue YoY only exists for ~1 recent quarter; full 2023-2026 screen uses PIT
     Reported EPS from earnings_dates(limit=24).
  5. Treat as a screen to reject weak ideas early — NEVER as proof of live edge.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import datetime as dt
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd
import yfinance as yf

# Ensure project root is importable
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from breakout_scanner.fundamentals_lite import (
    build_fundamentals_snapshot,
    classify_fundamentals_group,
    load_fundamentals_config,
)
from daily_trend.config import get_market_config
from daily_trend.indicators import compute_daily_indicators
from daily_trend.swing_engine import compute_initial_stop, simulate_daily_55d_exit


COST_SCENARIOS = {
    "base_20bps_rt": {"slippage_pct": 0.05, "commission_pct": 0.05, "label": "Base (0.05% slip + 0.05% comm/side = 20bps RT)"},
    "stress_50bps_rt": {"slippage_pct": 0.15, "commission_pct": 0.10, "label": "Stress (0.15% slip + 0.10% comm/side = 50bps RT)"},
}


def load_watchlist(path: str) -> List[str]:
    out: List[str] = []
    seen = set()
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            s = line.strip()
            if not s or s.startswith("#") or s in seen:
                continue
            seen.add(s)
            out.append(s)
    return out


def fetch_historical_fundamentals_raw(
    symbols: Sequence[str],
    cache_path: Path,
    workers: int = 6,
    ed_limit: int = 24,
) -> Dict[str, Dict[str, Any]]:
    """
    Fetches earnings_dates(limit=24) + quarterly_income_stmt once per symbol
    and caches raw serializable records to JSON for deterministic re-runs.
    """
    if cache_path.is_file():
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            if isinstance(cached, dict) and len(cached) >= len(symbols) * 0.9:
                return cached
        except Exception:
            pass

    try:
        tz_dir = str((ROOT / "data" / "cache" / "py-yfinance").resolve())
        os.makedirs(tz_dir, exist_ok=True)
        yf.set_tz_cache_location(tz_dir)
    except Exception:
        pass

    def _one(sym: str) -> Tuple[str, Dict[str, Any]]:
        rec: Dict[str, Any] = {"earnings_dates": [], "income_stmt_rev": []}
        try:
            t = yf.Ticker(sym)
            try:
                ed = t.get_earnings_dates(limit=ed_limit)
                if ed is not None and not ed.empty:
                    for idx_ts, row in ed.iterrows():
                        rec["earnings_dates"].append(
                            {
                                "ts": str(idx_ts),
                                "eps_estimate": None if pd.isna(row.get("EPS Estimate")) else float(row.get("EPS Estimate")),
                                "reported_eps": None if pd.isna(row.get("Reported EPS")) else float(row.get("Reported EPS")),
                                "surprise_pct": None if pd.isna(row.get("Surprise(%)")) else float(row.get("Surprise(%)")),
                            }
                        )
            except Exception:
                pass
            try:
                stmt = t.quarterly_income_stmt
                if stmt is not None and not stmt.empty:
                    for rname in ("Total Revenue", "Operating Revenue"):
                        if rname in stmt.index:
                            ser = stmt.loc[rname]
                            if isinstance(ser, pd.DataFrame):
                                ser = ser.iloc[0]
                            for col, val in ser.items():
                                if val is not None and not pd.isna(val):
                                    rec["income_stmt_rev"].append({"date": str(pd.Timestamp(col).date()), "val": float(val)})
                            if rec["income_stmt_rev"]:
                                break
            except Exception:
                pass
        except Exception:
            pass
        return sym, rec

    out: Dict[str, Dict[str, Any]] = {}
    t0 = time.perf_counter()
    done = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        futs = [pool.submit(_one, s) for s in symbols]
        for f in concurrent.futures.as_completed(futs):
            sym, rec = f.result()
            out[sym] = rec
            done += 1
            if done % 50 == 0 or done == len(symbols):
                print(f"[phase1b] fetched raw fundamentals {done}/{len(symbols)} ({time.perf_counter()-t0:.1f}s)", file=sys.stderr, flush=True)

    non_empty = sum(1 for v in out.values() if v.get("earnings_dates"))
    if non_empty == 0:
        raise RuntimeError("Zero symbols returned earnings_dates (check network/DNS connectivity)")

    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(json.dumps(out), encoding="utf-8")
    return out


def _reconstruct_dfs(raw_rec: Dict[str, Any]) -> Tuple[Optional[pd.DataFrame], Optional[pd.DataFrame]]:
    ed_rows = raw_rec.get("earnings_dates") or []
    ed_df = None
    if ed_rows:
        idx = [pd.Timestamp(r["ts"]) for r in ed_rows]
        ed_df = pd.DataFrame(
            {
                "EPS Estimate": [r["eps_estimate"] for r in ed_rows],
                "Reported EPS": [r["reported_eps"] for r in ed_rows],
                "Surprise(%)": [r["surprise_pct"] for r in ed_rows],
            },
            index=idx,
        )
    rev_rows = raw_rec.get("income_stmt_rev") or []
    stmt_df = None
    if rev_rows:
        cols = [pd.Timestamp(r["date"]) for r in rev_rows]
        vals = [r["val"] for r in rev_rows]
        stmt_df = pd.DataFrame([vals], index=["Operating Revenue"], columns=cols)
    return stmt_df, ed_df


def generate_us_daily_55d_events(
    symbols: Sequence[str],
    daily_dir: Path,
    start_date: str,
    end_date: str,
) -> List[Dict[str, Any]]:
    """
    Replays the repo's exact US DAILY_55D breakout entry logic on local daily bars:
      - Market regime: SPY Close > SPY SMA200
      - Symbol structure: Close > SMA50 > SMA200, DollarVol20 >= $20M, RS60 > 0
      - Fresh breakout cross: Close[t] > High55_Prev[t] and Close[t-1] <= High55_Prev[t-1]
      - Non-overlapping per symbol (ignores new signals while prior trade in same symbol is still open)
      - Exit: shared `simulate_daily_55d_exit()` under BOTH cost scenarios
    """
    spy_path = daily_dir / "SPY_1d.pkl"
    if not spy_path.is_file():
        raise FileNotFoundError(f"Missing SPY daily cache at {spy_path}")

    spy_ind = compute_daily_indicators(pd.read_pickle(spy_path))
    spy_idx = spy_ind.index
    if getattr(spy_idx, "tz", None) is not None:
        spy_ind.index = spy_idx.tz_localize(None)
    spy_ind.index = pd.DatetimeIndex(spy_ind.index).normalize()
    spy_bull_map = (spy_ind["Close"] > spy_ind["SMA200"]).to_dict()
    spy_ret60_map = spy_ind["Ret60"].to_dict()

    us_cfg = get_market_config("US")
    start_ts = pd.Timestamp(start_date).normalize()
    end_ts = pd.Timestamp(end_date).normalize()

    events: List[Dict[str, Any]] = []
    for sym in symbols:
        p = daily_dir / f"{sym}_1d.pkl"
        if not p.is_file():
            continue
        raw_df = pd.read_pickle(p)
        if raw_df is None or len(raw_df) < 220:
            continue
        ind = compute_daily_indicators(raw_df)
        if getattr(ind.index, "tz", None) is not None:
            ind.index = ind.index.tz_localize(None)
        ind.index = pd.DatetimeIndex(ind.index).normalize()

        blocked_until: Optional[pd.Timestamp] = None
        for i in range(205, len(ind)):
            dt_ts = ind.index[i]
            if dt_ts < start_ts or dt_ts > end_ts:
                continue
            if blocked_until is not None and dt_ts <= blocked_until:
                continue
            if not spy_bull_map.get(dt_ts, False):
                continue

            row = ind.iloc[i]
            prev = ind.iloc[i - 1]
            c = float(row["Close"])
            c_prev = float(prev["Close"])
            h55 = float(row["High55_Prev"])
            h55_prev = float(prev["High55_Prev"])
            s50 = float(row["SMA50"])
            s200 = float(row["SMA200"])
            atr = float(row["ATR14"])
            dvol = float(row["DollarVol20"])
            ret60 = float(row["Ret60"]) if np.isfinite(row["Ret60"]) else float("nan")
            bench_r60 = float(spy_ret60_map.get(dt_ts, float("nan")))

            if not all(np.isfinite(x) for x in (c, c_prev, h55, h55_prev, s50, s200, atr, dvol, ret60, bench_r60)):
                continue
            if c <= 0 or atr <= 0 or dvol < us_cfg.min_dollar_vol:
                continue
            if not (c > s50 and s50 > s200):
                continue
            if (ret60 - bench_r60) <= 0.0:
                continue
            # Fresh 55-day breakout cross
            if not (c > h55 and c_prev <= h55_prev):
                continue

            init_stop = compute_initial_stop(c, atr, us_cfg)
            if init_stop >= c:
                continue

            # Simulate outcomes under both cost scenarios
            outcomes: Dict[str, Any] = {}
            for sc_key, sc_cfg in COST_SCENARIOS.items():
                outcomes[sc_key] = simulate_daily_55d_exit(
                    df_daily=ind,
                    entry_date=str(dt_ts.date()),
                    entry_price=c,
                    initial_stop=init_stop,
                    slippage_pct=sc_cfg["slippage_pct"],
                    commission_pct=sc_cfg["commission_pct"],
                    max_hold_days=90,
                )

            base_out = outcomes["base_20bps_rt"]
            if base_out["trade_status"] != "CLOSED" or base_out["outcome_r_after_costs"] is None:
                continue

            if base_out.get("exit_date"):
                blocked_until = pd.Timestamp(base_out["exit_date"]).normalize()

            events.append(
                {
                    "symbol": sym,
                    "event_date": str(dt_ts.date()),
                    "year": int(dt_ts.year),
                    "entry_price": round(c, 4),
                    "pivot": round(h55, 4),
                    "initial_stop": init_stop,
                    "days_held": base_out["days_held"],
                    "exit_date": base_out["exit_date"],
                    "exit_reason": base_out["exit_reason"],
                    "r_base": float(outcomes["base_20bps_rt"]["outcome_r_after_costs"]),
                    "r_stress": float(outcomes["stress_50bps_rt"]["outcome_r_after_costs"]),
                }
            )
    return events


def compute_group_stats(r_vals: Sequence[float]) -> Dict[str, Any]:
    arr = np.asarray(list(r_vals), dtype=float)
    n = len(arr)
    if n == 0:
        return {"count": 0, "mean_r": None, "median_r": None, "win_rate_pct": None, "profit_factor": None}
    wins = arr[arr > 0]
    losses = arr[arr < 0]
    gross_win = float(wins.sum()) if len(wins) else 0.0
    gross_loss = float(abs(losses.sum())) if len(losses) else 0.0
    pf = round(gross_win / gross_loss, 3) if gross_loss > 0 else (999.0 if gross_win > 0 else 0.0)
    return {
        "count": n,
        "mean_r": round(float(arr.mean()), 4),
        "median_r": round(float(np.median(arr)), 4),
        "win_rate_pct": round(float((arr > 0).mean() * 100.0), 1),
        "profit_factor": pf,
    }


def bootstrap_diff_ci(
    a_vals: Sequence[float],
    b_vals: Sequence[float],
    n_resamples: int = 10000,
    seed: int = 42,
    conf: float = 0.95,
) -> Dict[str, Any]:
    a = np.asarray(list(a_vals), dtype=float)
    b = np.asarray(list(b_vals), dtype=float)
    if len(a) == 0 or len(b) == 0:
        return {"diff_mean_r": None, "ci_low": None, "ci_high": None, "ci_above_zero": False}
    rng = np.random.default_rng(seed)
    a_idx = rng.integers(0, len(a), size=(n_resamples, len(a)))
    b_idx = rng.integers(0, len(b), size=(n_resamples, len(b)))
    diffs = a[a_idx].mean(axis=1) - b[b_idx].mean(axis=1)
    alpha = (1.0 - conf) / 2.0
    lo, hi = np.quantile(diffs, [alpha, 1.0 - alpha])
    obs_diff = float(a.mean() - b.mean())
    return {
        "diff_mean_r": round(obs_diff, 4),
        "ci_low": round(float(lo), 4),
        "ci_high": round(float(hi), 4),
        "ci_above_zero": bool(lo > 0.0),
    }


def evaluate_grouping(
    enriched_events: List[Dict[str, Any]],
    group_key: str,
    r_field: str,
    min_per_group: int,
    n_resamples: int,
    seed: int,
) -> Dict[str, Any]:
    groups = {"A": [], "B": [], "C": []}
    by_year: Dict[int, Dict[str, List[float]]] = {}
    for ev in enriched_events:
        g = ev[group_key]
        rv = ev[r_field]
        groups[g].append(rv)
        yr = ev["year"]
        by_year.setdefault(yr, {"A": [], "B": [], "C": []})[g].append(rv)

    stats = {g: compute_group_stats(vals) for g, vals in groups.items()}
    ci = bootstrap_diff_ci(groups["A"], groups["B"], n_resamples=n_resamples, seed=seed)
    sample_too_small = (len(groups["A"]) < min_per_group) or (len(groups["B"]) < min_per_group)

    year_breakdown = {}
    for yr in sorted(by_year):
        ya, yb, yc = by_year[yr]["A"], by_year[yr]["B"], by_year[yr]["C"]
        year_breakdown[str(yr)] = {
            "A": compute_group_stats(ya),
            "B": compute_group_stats(yb),
            "C": compute_group_stats(yc),
            "diff_mean_r": round(float(np.mean(ya) - np.mean(yb)), 4) if (ya and yb) else None,
        }

    return {
        "groups": stats,
        "a_minus_b": ci,
        "sample_too_small": sample_too_small,
        "min_per_group": min_per_group,
        "by_year": year_breakdown,
    }


def format_report_md(report: Dict[str, Any]) -> str:
    lines = [
        "# Phase 1b: Point-in-Time Historical Event Study (US Universe)",
        "",
        f"- **Generated (UTC):** `{report['generated_utc']}`",
        f"- **Breakout Machinery Used:** `{report['breakout_machinery']}`",
        f"- **Event Window:** `{report['window']['start']}` to `{report['window']['end']}` (`{report['total_closed_events']}` closed US events)",
        "- **NSE Status:** Excluded per Amendment 8 (Amendment 6 8-name spot-check failed: 3/8 standalone vs consolidated mismatches).",
        "",
        "## Mandatory Caveats (Screen Only — NOT Proof)",
        "1. **Single Market Regime:** 2023–2026 covers primarily a US bull-market regime.",
        "2. **Survivorship Bias:** Events use today's static `config/us_watchlist.txt` (215 tickers); historical delistings are absent.",
        "3. **Yahoo History Adjustments:** Historical `Reported EPS` may be split-adjusted or retroactively restated.",
        "4. **Revenue Horizon Cap:** Yahoo `quarterly_income_stmt` returns at most 5 quarters of `Operating Revenue`, so strict PIT `revenue_yoy_pct` is only available after the most recent quarter's announcement (~1–2 months). Both Strict US Group A (EPS + Accel + Rev) and the full 4-Year PIT EPS-Only Screen (EPS + Accel) are reported below with zero lookahead.",
        "",
    ]

    for study_key, title in [
        ("strict_us_fl_v1", "1. Strict Pre-Registered US Groups (`FL-US-v1`: EPS >= 20% + Accel + Rev >= 10%)"),
        ("pit_eps_only_screen", "2. 4-Year PIT EPS-Only Screen (US: EPS >= 20% + EPS Accel vs Rest with Valid EPS)"),
        ("diagnostic_eps_surprise", "3. Diagnostic Only (Non-Pre-Registered): Positive EPS Surprise (> 0%) vs <= 0%"),
    ]:
        lines.append(f"## {title}")
        for sc_key in ("base_20bps_rt", "stress_50bps_rt"):
            res = report["studies"][study_key][sc_key]
            sc_label = COST_SCENARIOS[sc_key]["label"]
            lines.append(f"### Cost Scenario: {sc_label}")
            if res["sample_too_small"]:
                lines.append(
                    f"> ⚠️ **SAMPLE TOO SMALL** (requires >= {res['min_per_group']} events in EACH of Group A and Group B; "
                    f"got A={res['groups']['A']['count']}, B={res['groups']['B']['count']})"
                )
            lines.append("")
            lines.append("| Group | N | Mean R | Median R | Win Rate | Profit Factor |")
            lines.append("|---|---:|---:|---:|---:|---:|")
            for g in ("A", "B", "C"):
                st = res["groups"][g]
                lines.append(
                    f"| **Group {g}** | {st['count']} | {st['mean_r']} | {st['median_r']} | "
                    f"{st['win_rate_pct']}% | {st['profit_factor']} |"
                )
            ci = res["a_minus_b"]
            lines.append("")
            lines.append(
                f"- **A minus B Mean R:** `{ci['diff_mean_r']}` | "
                f"**95% Bootstrap CI:** `[{ci['ci_low']}, {ci['ci_high']}]` | "
                f"**CI Strictly > 0:** `{ci['ci_above_zero']}`"
            )
            lines.append("")
            lines.append("| Year | N(A) | Mean R(A) | N(B) | Mean R(B) | A - B Mean R | N(C) |")
            lines.append("|---|---:|---:|---:|---:|---:|---:|")
            for yr, ydata in res["by_year"].items():
                lines.append(
                    f"| `{yr}` | {ydata['A']['count']} | {ydata['A']['mean_r']} | "
                    f"{ydata['B']['count']} | {ydata['B']['mean_r']} | {ydata['diff_mean_r']} | {ydata['C']['count']} |"
                )
            lines.append("")

    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Phase 1b PIT Historical Fundamentals Event Study")
    parser.add_argument("--us-watchlist", default="config/us_watchlist.txt")
    parser.add_argument("--daily-dir", default="data/research_daily")
    parser.add_argument("--start-date", default="2023-01-01")
    parser.add_argument("--end-date", default="2026-11-20")
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--raw-cache", default="reports/phase1b_us_fundamentals_raw.json")
    parser.add_argument("--out-json", default="reports/phase1b_event_study.json")
    parser.add_argument("--out-md", default="reports/phase1b_event_study.md")
    args = parser.parse_args()

    cfg = load_fundamentals_config()
    an_cfg = cfg.get("analysis", {})
    min_per_group = int(an_cfg.get("historical_min_per_group", 30))
    n_resamples = int(an_cfg.get("bootstrap_resamples", 10000))
    seed = int(an_cfg.get("bootstrap_seed", 42))

    us_syms = load_watchlist(args.us_watchlist)
    events = generate_us_daily_55d_events(us_syms, Path(args.daily_dir), args.start_date, args.end_date)
    print(f"[phase1b] generated {len(events)} closed US DAILY_55D breakout events", file=sys.stderr, flush=True)

    active_syms = sorted({e["symbol"] for e in events})
    raw_map = fetch_historical_fundamentals_raw(active_syms, Path(args.raw_cache), workers=args.workers, ed_limit=24)

    # Pre-construct DataFrames per symbol once
    df_map = {sym: _reconstruct_dfs(raw_map.get(sym, {})) for sym in active_syms}

    # Build strictly PIT snapshots for every historical breakout event
    us_eps_only_cfg = json.loads(json.dumps(cfg))
    us_eps_only_cfg["markets"]["US"]["fetch_revenue"] = False
    us_eps_only_cfg["markets"]["US"]["group_a"]["min_revenue_yoy_pct"] = None

    enriched: List[Dict[str, Any]] = []
    for ev in events:
        sym = ev["symbol"]
        stmt_df, ed_df = df_map.get(sym, (None, None))
        # Event occurs at US regular session close (~21:00 UTC); only quarters announced <= 21:00 UTC allowed
        d = dt.date.fromisoformat(ev["event_date"])
        as_of_utc = dt.datetime(d.year, d.month, d.day, 21, 0, 0, tzinfo=dt.timezone.utc)

        snap_strict = build_fundamentals_snapshot(
            symbol=sym, market="US", income_stmt_df=stmt_df, earnings_dates_df=ed_df, as_of_utc=as_of_utc, cfg=cfg
        )
        snap_eps = build_fundamentals_snapshot(
            symbol=sym, market="US", income_stmt_df=None, earnings_dates_df=ed_df, as_of_utc=as_of_utc, cfg=us_eps_only_cfg
        )

        g_strict = classify_fundamentals_group(snap_strict, "US", cfg=cfg)
        g_eps = classify_fundamentals_group(snap_eps, "US", cfg=us_eps_only_cfg)

        surp = snap_eps.get("eps_surprise_pct")
        if surp is None:
            g_surp = "C"
        elif surp > 0.0:
            g_surp = "A"
        else:
            g_surp = "B"

        enriched.append(
            {
                **ev,
                "group_strict": g_strict,
                "group_eps_only": g_eps,
                "group_surprise": g_surp,
                "eps_yoy_pct": snap_eps.get("eps_yoy_pct"),
                "prior_q_eps_yoy_pct": snap_eps.get("prior_q_eps_yoy_pct"),
                "growth_accelerating": snap_eps.get("growth_accelerating"),
                "revenue_yoy_pct": snap_strict.get("revenue_yoy_pct"),
                "eps_surprise_pct": surp,
                "announcement_date_known": snap_eps.get("announcement_date_known"),
            }
        )

    studies = {}
    for s_key, g_col in [
        ("strict_us_fl_v1", "group_strict"),
        ("pit_eps_only_screen", "group_eps_only"),
        ("diagnostic_eps_surprise", "group_surprise"),
    ]:
        studies[s_key] = {}
        for sc_key, r_col in [("base_20bps_rt", "r_base"), ("stress_50bps_rt", "r_stress")]:
            studies[s_key][sc_key] = evaluate_grouping(
                enriched, g_col, r_col, min_per_group=min_per_group, n_resamples=n_resamples, seed=seed
            )

    report = {
        "generated_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "breakout_machinery": "daily_trend/swing_engine.py (DAILY_55D fresh 55d breakout + SPY>SMA200 + SMA50>SMA200 + RS60>0 + simulate_daily_55d_exit 20d-low trail)",
        "window": {"start": args.start_date, "end": args.end_date},
        "total_closed_events": len(enriched),
        "unique_symbols_with_events": len(active_syms),
        "studies": studies,
    }

    md = format_report_md(report)
    print(md)

    Path(args.out_md).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out_md).write_text(md, encoding="utf-8")
    Path(args.out_json).write_text(json.dumps(report, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
