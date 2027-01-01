#!/usr/bin/env python3
"""
Phase 0: Fundamentals-Lite Data Coverage Report.

Read-only coverage audit across the full NSE (.NS) and US universes using ONLY
the yfinance statements and earnings-dates / calendar endpoints (zero ticker.info
calls, zero scanner wiring).

Measures per market:
  - Revenue quarterly coverage from `quarterly_income_stmt`
    (Total Revenue vs Operating Revenue, >= 5 quarters, >= 6 quarters, and true
    calendar-aligned YoY + prior-quarter YoY pairability)
  - Diluted EPS coverage from `quarterly_income_stmt` (>= 5Q, >= 6Q)
  - Reported EPS coverage from `earnings_dates` (>= 5Q, >= 6Q, plus YoY &
    prior-quarter YoY pairability) as a diagnostic comparison
  - Usable next-earnings date and last-earnings date (`earnings_dates` and
    `calendar` fallback)
  - % where the base-quarter EPS is <= 0 (YoY % undefined)
  - Fetch latency per symbol, error counts, empty-response counts
  - Full list of symbols with no fundamental data
"""

from __future__ import annotations

import argparse
import concurrent.futures
import datetime as dt
import json
import math
import os
import statistics
import sys
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
import yfinance as yf


REVENUE_ROWS_PRIMARY = ("Total Revenue",)
REVENUE_ROWS_FALLBACK = ("Operating Revenue",)
DILUTED_EPS_ROWS = ("Diluted EPS",)
BASIC_EPS_ROWS = ("Basic EPS",)

# Tolerance window for matching "same quarter one year earlier" (in calendar days)
YOY_MIN_DAYS = 330
YOY_MAX_DAYS = 400


@dataclass
class SymbolCoverage:
    symbol: str
    market: str
    fetch_sec: float = 0.0

    # Statement call outcome
    stmt_error: Optional[str] = None
    stmt_empty: bool = False
    stmt_cols_count: int = 0

    # Revenue from quarterly_income_stmt
    rev_row_used: Optional[str] = None
    rev_quarters_count: int = 0
    rev_has_yoy_pair: bool = False
    rev_has_prior_q_yoy_pair: bool = False

    # Diluted EPS from quarterly_income_stmt
    stmt_eps_row_used: Optional[str] = None
    stmt_eps_quarters_count: int = 0
    stmt_eps_has_yoy_pair: bool = False
    stmt_eps_has_prior_q_yoy_pair: bool = False
    stmt_eps_base_non_positive: Optional[bool] = None

    # earnings_dates endpoint
    ed_error: Optional[str] = None
    ed_empty: bool = False
    ed_reported_eps_count: int = 0
    ed_eps_has_yoy_pair: bool = False
    ed_eps_has_prior_q_yoy_pair: bool = False
    ed_eps_base_non_positive: Optional[bool] = None
    ed_next_earnings_date: Optional[str] = None
    ed_last_earnings_date: Optional[str] = None

    # calendar endpoint (existing confluence.py source)
    cal_error: Optional[str] = None
    cal_empty: bool = False
    cal_next_earnings_date: Optional[str] = None

    # Combined next/last earnings usability
    usable_next_earnings_date: Optional[str] = None
    usable_last_earnings_date: Optional[str] = None

    # Overall no-data flag
    has_any_data: bool = False
    error_messages: List[str] = field(default_factory=list)


def load_watchlist(path: str) -> List[str]:
    symbols: List[str] = []
    seen = set()
    with open(path, "r", encoding="utf-8") as fh:
        for raw in fh:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if line not in seen:
                seen.add(line)
                symbols.append(line)
    return symbols


def _extract_non_null_series(
    df: pd.DataFrame, candidate_rows: Tuple[str, ...]
) -> Tuple[Optional[str], List[Tuple[dt.date, float]]]:
    """Return (matched_row_name, sorted_desc [(period_end_date, float_val)])."""
    if df is None or df.empty:
        return None, []

    index_lookup = {str(idx).strip(): idx for idx in df.index}
    for row_name in candidate_rows:
        if row_name not in index_lookup:
            continue
        series = df.loc[index_lookup[row_name]]
        if isinstance(series, pd.DataFrame):
            series = series.iloc[0]
        points: List[Tuple[dt.date, float]] = []
        for col, val in series.items():
            if val is None or (isinstance(val, float) and math.isnan(val)):
                continue
            try:
                fval = float(val)
                if math.isnan(fval) or math.isinf(fval):
                    continue
            except (TypeError, ValueError):
                continue
            col_date = _to_date(col)
            if col_date is not None:
                points.append((col_date, fval))
        points.sort(key=lambda x: x[0], reverse=True)
        # Deduplicate same date keeping first
        deduped: List[Tuple[dt.date, float]] = []
        seen_dates = set()
        for d, v in points:
            if d not in seen_dates:
                seen_dates.add(d)
                deduped.append((d, v))
        if deduped:
            return row_name, deduped
    return None, []


def _to_date(obj: Any) -> Optional[dt.date]:
    if obj is None:
        return None
    if isinstance(obj, pd.Timestamp):
        if pd.isna(obj):
            return None
        return obj.date()
    if isinstance(obj, dt.datetime):
        return obj.date()
    if isinstance(obj, dt.date):
        return obj
    if isinstance(obj, str):
        try:
            return dt.date.fromisoformat(obj[:10])
        except ValueError:
            return None
    return None


def _find_yoy_match(
    points_desc: List[Tuple[dt.date, float]], idx: int
) -> Optional[Tuple[dt.date, float]]:
    """Find the point ~1 year earlier than points_desc[idx]."""
    if idx < 0 or idx >= len(points_desc):
        return None
    target_date = points_desc[idx][0]
    best: Optional[Tuple[int, dt.date, float]] = None
    for d, v in points_desc[idx + 1 :]:
        delta = (target_date - d).days
        if YOY_MIN_DAYS <= delta <= YOY_MAX_DAYS:
            err = abs(delta - 365)
            if best is None or err < best[0]:
                best = (err, d, v)
    if best is None:
        return None
    return best[1], best[2]


def _extract_calendar_next_date(cal: Any, today: dt.date) -> Optional[dt.date]:
    if cal is None:
        return None
    dates = None
    if isinstance(cal, dict):
        dates = cal.get("Earnings Date") or cal.get("Earnings date")
    elif isinstance(cal, pd.DataFrame):
        if "Earnings Date" in cal.columns:
            dates = cal["Earnings Date"].tolist()
        elif "Earnings Date" in cal.index:
            dates = cal.loc["Earnings Date"].tolist()
    elif hasattr(cal, "get"):
        dates = cal.get("Earnings Date")

    if dates is None:
        return None
    if not isinstance(dates, (list, tuple, pd.Series, np.ndarray)):
        dates = [dates]

    parsed: List[dt.date] = []
    for item in dates:
        d = _to_date(item)
        if d is not None:
            parsed.append(d)
    if not parsed:
        return None
    future = sorted(d for d in parsed if d >= today)
    return future[0] if future else None


def probe_symbol(symbol: str, market: str, today: dt.date) -> SymbolCoverage:
    rec = SymbolCoverage(symbol=symbol, market=market)
    t0 = time.perf_counter()

    try:
        ticker = yf.Ticker(symbol)
    except Exception as exc:
        rec.stmt_error = f"{type(exc).__name__}: {exc}"
        rec.ed_error = rec.stmt_error
        rec.cal_error = rec.stmt_error
        rec.error_messages.append(rec.stmt_error)
        rec.fetch_sec = time.perf_counter() - t0
        return rec

    # 1) Quarterly income statement
    try:
        stmt = ticker.quarterly_income_stmt
        if stmt is None or stmt.empty:
            rec.stmt_empty = True
        else:
            rec.stmt_cols_count = len(stmt.columns)
            # Revenue: check Total Revenue first, then Operating Revenue
            rev_row, rev_pts = _extract_non_null_series(stmt, REVENUE_ROWS_PRIMARY)
            if not rev_pts:
                rev_row, rev_pts = _extract_non_null_series(stmt, REVENUE_ROWS_FALLBACK)
            rec.rev_row_used = rev_row
            rec.rev_quarters_count = len(rev_pts)
            if rev_pts:
                yoy_latest = _find_yoy_match(rev_pts, 0)
                rec.rev_has_yoy_pair = yoy_latest is not None
                if len(rev_pts) >= 2:
                    yoy_prior = _find_yoy_match(rev_pts, 1)
                    rec.rev_has_prior_q_yoy_pair = yoy_prior is not None

            # Diluted EPS from statement
            eps_row, eps_pts = _extract_non_null_series(stmt, DILUTED_EPS_ROWS)
            rec.stmt_eps_row_used = eps_row
            rec.stmt_eps_quarters_count = len(eps_pts)
            if eps_pts:
                yoy_latest = _find_yoy_match(eps_pts, 0)
                rec.stmt_eps_has_yoy_pair = yoy_latest is not None
                if yoy_latest is not None:
                    rec.stmt_eps_base_non_positive = yoy_latest[1] <= 0.0
                if len(eps_pts) >= 2:
                    yoy_prior = _find_yoy_match(eps_pts, 1)
                    rec.stmt_eps_has_prior_q_yoy_pair = yoy_prior is not None
    except Exception as exc:
        msg = f"stmt:{type(exc).__name__}: {exc}"
        rec.stmt_error = msg
        rec.error_messages.append(msg)

    # 2) earnings_dates (gives next/last earnings dates + Reported EPS history)
    try:
        ed = ticker.earnings_dates
        if ed is None or ed.empty:
            rec.ed_empty = True
        else:
            future_dates: List[dt.date] = []
            past_dates: List[dt.date] = []
            reported_pts: List[Tuple[dt.date, float]] = []

            has_rep_col = "Reported EPS" in ed.columns
            for idx_ts, row in ed.iterrows():
                d = _to_date(idx_ts)
                if d is None:
                    continue
                rep_val: Optional[float] = None
                if has_rep_col:
                    raw_rep = row.get("Reported EPS")
                    if raw_rep is not None and not pd.isna(raw_rep):
                        try:
                            fv = float(raw_rep)
                            if not math.isnan(fv) and not math.isinf(fv):
                                rep_val = fv
                        except (TypeError, ValueError):
                            rep_val = None

                if d >= today and rep_val is None:
                    future_dates.append(d)
                else:
                    if d < today or rep_val is not None:
                        past_dates.append(d)
                    if rep_val is not None:
                        reported_pts.append((d, rep_val))

            if future_dates:
                rec.ed_next_earnings_date = min(future_dates).isoformat()
            if past_dates:
                rec.ed_last_earnings_date = max(past_dates).isoformat()

            # Deduplicate reported EPS by date descending
            reported_pts.sort(key=lambda x: x[0], reverse=True)
            dedup_rep: List[Tuple[dt.date, float]] = []
            seen_d = set()
            for d, v in reported_pts:
                if d not in seen_d:
                    seen_d.add(d)
                    dedup_rep.append((d, v))

            rec.ed_reported_eps_count = len(dedup_rep)
            if dedup_rep:
                yoy_latest = _find_yoy_match(dedup_rep, 0)
                rec.ed_eps_has_yoy_pair = yoy_latest is not None
                if yoy_latest is not None:
                    rec.ed_eps_base_non_positive = yoy_latest[1] <= 0.0
                if len(dedup_rep) >= 2:
                    yoy_prior = _find_yoy_match(dedup_rep, 1)
                    rec.ed_eps_has_prior_q_yoy_pair = yoy_prior is not None
    except Exception as exc:
        msg = f"earnings_dates:{type(exc).__name__}: {exc}"
        rec.ed_error = msg
        rec.error_messages.append(msg)

    # 3) calendar (existing confluence.py source for next_earnings_date)
    try:
        cal = ticker.calendar
        if not cal:
            rec.cal_empty = True
        else:
            cal_next = _extract_calendar_next_date(cal, today)
            if cal_next is not None:
                rec.cal_next_earnings_date = cal_next.isoformat()
    except Exception as exc:
        msg = f"calendar:{type(exc).__name__}: {exc}"
        rec.cal_error = msg
        rec.error_messages.append(msg)

    rec.usable_next_earnings_date = rec.ed_next_earnings_date or rec.cal_next_earnings_date
    rec.usable_last_earnings_date = rec.ed_last_earnings_date

    rec.has_any_data = any(
        [
            rec.rev_quarters_count > 0,
            rec.stmt_eps_quarters_count > 0,
            rec.ed_reported_eps_count > 0,
            rec.usable_next_earnings_date is not None,
            rec.usable_last_earnings_date is not None,
        ]
    )

    rec.fetch_sec = time.perf_counter() - t0
    return rec


def summarize_market(market: str, rows: List[SymbolCoverage], wall_sec: float) -> Dict[str, Any]:
    n = len(rows)
    if n == 0:
        return {"market": market, "total_symbols": 0}

    def pct(count: int, denom: int = n) -> float:
        return round((count / denom) * 100.0, 1) if denom > 0 else 0.0

    rev_ge5 = sum(1 for r in rows if r.rev_quarters_count >= 5)
    rev_ge6 = sum(1 for r in rows if r.rev_quarters_count >= 6)
    rev_yoy = sum(1 for r in rows if r.rev_has_yoy_pair)
    rev_prior_yoy = sum(1 for r in rows if r.rev_has_prior_q_yoy_pair)
    rev_total_row = sum(1 for r in rows if r.rev_row_used == "Total Revenue")
    rev_oper_row = sum(1 for r in rows if r.rev_row_used == "Operating Revenue")

    stmt_eps_ge5 = sum(1 for r in rows if r.stmt_eps_quarters_count >= 5)
    stmt_eps_ge6 = sum(1 for r in rows if r.stmt_eps_quarters_count >= 6)
    stmt_eps_yoy = sum(1 for r in rows if r.stmt_eps_has_yoy_pair)
    stmt_eps_nonpos = sum(1 for r in rows if r.stmt_eps_base_non_positive is True)

    ed_eps_ge5 = sum(1 for r in rows if r.ed_reported_eps_count >= 5)
    ed_eps_ge6 = sum(1 for r in rows if r.ed_reported_eps_count >= 6)
    ed_eps_yoy = sum(1 for r in rows if r.ed_eps_has_yoy_pair)
    ed_eps_prior_yoy = sum(1 for r in rows if r.ed_eps_has_prior_q_yoy_pair)
    ed_eps_nonpos = sum(1 for r in rows if r.ed_eps_base_non_positive is True)

    both_ge5_stmt = sum(
        1 for r in rows if r.rev_quarters_count >= 5 and r.stmt_eps_quarters_count >= 5
    )
    both_ge5_ed = sum(
        1 for r in rows if r.rev_quarters_count >= 5 and r.ed_reported_eps_count >= 5
    )
    both_yoy_ed = sum(
        1 for r in rows if r.rev_has_yoy_pair and r.ed_eps_has_yoy_pair
    )
    both_accel_ed = sum(
        1
        for r in rows
        if r.rev_has_yoy_pair
        and r.rev_has_prior_q_yoy_pair
        and r.ed_eps_has_yoy_pair
        and r.ed_eps_has_prior_q_yoy_pair
    )

    next_earn_any = sum(1 for r in rows if r.usable_next_earnings_date is not None)
    next_earn_ed = sum(1 for r in rows if r.ed_next_earnings_date is not None)
    next_earn_cal = sum(1 for r in rows if r.cal_next_earnings_date is not None)
    last_earn = sum(1 for r in rows if r.usable_last_earnings_date is not None)
    both_earn_dates = sum(
        1
        for r in rows
        if r.usable_next_earnings_date is not None and r.usable_last_earnings_date is not None
    )

    latencies = [r.fetch_sec for r in rows]
    stmt_errors = sum(1 for r in rows if r.stmt_error is not None)
    stmt_empties = sum(1 for r in rows if r.stmt_empty)
    ed_errors = sum(1 for r in rows if r.ed_error is not None)
    ed_empties = sum(1 for r in rows if r.ed_empty)
    cal_errors = sum(1 for r in rows if r.cal_error is not None)
    cal_empties = sum(1 for r in rows if r.cal_empty)

    no_data_symbols = [r.symbol for r in rows if not r.has_any_data]
    no_rev_symbols = [r.symbol for r in rows if r.rev_quarters_count == 0]
    no_eps_ed_symbols = [r.symbol for r in rows if r.ed_reported_eps_count == 0]

    # Distribution of stmt_cols_count
    col_dist: Dict[str, int] = {}
    for r in rows:
        k = str(r.stmt_cols_count)
        col_dist[k] = col_dist.get(k, 0) + 1

    return {
        "market": market,
        "total_symbols": n,
        "wall_time_sec": round(wall_sec, 1),
        "fetch_sec_avg": round(statistics.mean(latencies), 2),
        "fetch_sec_p50": round(statistics.median(latencies), 2),
        "fetch_sec_p95": round(float(np.percentile(latencies, 95)), 2),
        "fetch_sec_max": round(max(latencies), 2),
        "stmt_cols_distribution": dict(sorted(col_dist.items(), key=lambda kv: int(kv[0]))),
        "revenue": {
            "row_total_revenue": rev_total_row,
            "row_operating_revenue": rev_oper_row,
            "ge_5_quarters_count": rev_ge5,
            "ge_5_quarters_pct": pct(rev_ge5),
            "ge_6_quarters_count": rev_ge6,
            "ge_6_quarters_pct": pct(rev_ge6),
            "has_yoy_pair_count": rev_yoy,
            "has_yoy_pair_pct": pct(rev_yoy),
            "has_prior_q_yoy_pair_count": rev_prior_yoy,
            "has_prior_q_yoy_pair_pct": pct(rev_prior_yoy),
        },
        "stmt_diluted_eps": {
            "ge_5_quarters_count": stmt_eps_ge5,
            "ge_5_quarters_pct": pct(stmt_eps_ge5),
            "ge_6_quarters_count": stmt_eps_ge6,
            "ge_6_quarters_pct": pct(stmt_eps_ge6),
            "has_yoy_pair_count": stmt_eps_yoy,
            "has_yoy_pair_pct": pct(stmt_eps_yoy),
            "base_non_positive_count": stmt_eps_nonpos,
            "base_non_positive_pct_of_yoy": pct(stmt_eps_nonpos, stmt_eps_yoy),
        },
        "earnings_dates_reported_eps": {
            "ge_5_quarters_count": ed_eps_ge5,
            "ge_5_quarters_pct": pct(ed_eps_ge5),
            "ge_6_quarters_count": ed_eps_ge6,
            "ge_6_quarters_pct": pct(ed_eps_ge6),
            "has_yoy_pair_count": ed_eps_yoy,
            "has_yoy_pair_pct": pct(ed_eps_yoy),
            "has_prior_q_yoy_pair_count": ed_eps_prior_yoy,
            "has_prior_q_yoy_pair_pct": pct(ed_eps_prior_yoy),
            "base_non_positive_count": ed_eps_nonpos,
            "base_non_positive_pct_of_yoy": pct(ed_eps_nonpos, ed_eps_yoy),
            "base_non_positive_pct_of_all": pct(ed_eps_nonpos),
        },
        "combined": {
            "rev_and_stmt_diluted_eps_ge5_count": both_ge5_stmt,
            "rev_and_stmt_diluted_eps_ge5_pct": pct(both_ge5_stmt),
            "rev_and_ed_reported_eps_ge5_count": both_ge5_ed,
            "rev_and_ed_reported_eps_ge5_pct": pct(both_ge5_ed),
            "rev_and_ed_eps_yoy_pair_count": both_yoy_ed,
            "rev_and_ed_eps_yoy_pair_pct": pct(both_yoy_ed),
            "rev_and_ed_eps_full_accel_count": both_accel_ed,
            "rev_and_ed_eps_full_accel_pct": pct(both_accel_ed),
        },
        "earnings_calendar": {
            "next_date_combined_count": next_earn_any,
            "next_date_combined_pct": pct(next_earn_any),
            "next_date_earnings_dates_count": next_earn_ed,
            "next_date_earnings_dates_pct": pct(next_earn_ed),
            "next_date_calendar_count": next_earn_cal,
            "next_date_calendar_pct": pct(next_earn_cal),
            "last_date_count": last_earn,
            "last_date_pct": pct(last_earn),
            "both_next_and_last_count": both_earn_dates,
            "both_next_and_last_pct": pct(both_earn_dates),
        },
        "errors_and_empties": {
            "stmt_errors": stmt_errors,
            "stmt_empties": stmt_empties,
            "earnings_dates_errors": ed_errors,
            "earnings_dates_empties": ed_empties,
            "calendar_errors": cal_errors,
            "calendar_empties": cal_empties,
        },
        "no_data_count": len(no_data_symbols),
        "no_data_symbols": no_data_symbols,
        "no_revenue_count": len(no_rev_symbols),
        "no_revenue_symbols": no_rev_symbols,
        "no_ed_reported_eps_count": len(no_eps_ed_symbols),
        "no_ed_reported_eps_symbols": no_eps_ed_symbols,
    }


def run_market(
    market: str,
    symbols: List[str],
    workers: int,
    today: dt.date,
) -> Tuple[List[SymbolCoverage], float]:
    t0 = time.perf_counter()
    results: List[Optional[SymbolCoverage]] = [None] * len(symbols)
    done = 0

    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        fut_to_idx = {
            pool.submit(probe_symbol, sym, market, today): i
            for i, sym in enumerate(symbols)
        }
        for fut in concurrent.futures.as_completed(fut_to_idx):
            idx = fut_to_idx[fut]
            sym = symbols[idx]
            try:
                results[idx] = fut.result()
            except Exception as exc:
                rec = SymbolCoverage(
                    symbol=sym,
                    market=market,
                    stmt_error=f"worker:{type(exc).__name__}: {exc}",
                    error_messages=[f"worker:{type(exc).__name__}: {exc}"],
                )
                results[idx] = rec
            done += 1
            if done % 40 == 0 or done == len(symbols):
                elapsed = time.perf_counter() - t0
                print(
                    f"[{market}] {done}/{len(symbols)} symbols probed ({elapsed:.1f}s)",
                    file=sys.stderr,
                    flush=True,
                )

    wall = time.perf_counter() - t0
    return [r for r in results if r is not None], wall


def format_markdown_report(summaries: Dict[str, Dict[str, Any]]) -> str:
    nse = summaries.get("NSE", {})
    us = summaries.get("US", {})

    def g(d: Dict[str, Any], *keys: str, default: Any = "N/A") -> Any:
        cur: Any = d
        for k in keys:
            if isinstance(cur, dict) and k in cur:
                cur = cur[k]
            else:
                return default
        return cur

    def fmt_cp(d: Dict[str, Any], section: str, base_key: str) -> str:
        c = g(d, section, f"{base_key}_count", default=None)
        p = g(d, section, f"{base_key}_pct", default=None)
        if c is None or p is None:
            return "N/A"
        return f"{p:.1f}% ({c})"

    lines = [
        "# Phase 0: Fundamentals-Lite Data Coverage Report",
        "",
        f"- **Generated (UTC):** `{dt.datetime.now(dt.timezone.utc).isoformat()}`",
        f"- **yfinance version:** `{yf.__version__}`",
        "- **Endpoints probed:** `quarterly_income_stmt`, `earnings_dates`, `calendar` (ZERO `ticker.info` calls)",
        "",
        "## Coverage Summary Table",
        "",
        "| Metric | NSE (.NS) | US |",
        "|---|---:|---:|",
        f"| **Universe size** | {g(nse, 'total_symbols')} | {g(us, 'total_symbols')} |",
        f"| **Revenue >= 5 quarters (`quarterly_income_stmt`)** | {fmt_cp(nse, 'revenue', 'ge_5_quarters')} | {fmt_cp(us, 'revenue', 'ge_5_quarters')} |",
        f"| **Revenue >= 6 quarters (needed for prior-Q YoY)** | {fmt_cp(nse, 'revenue', 'ge_6_quarters')} | {fmt_cp(us, 'revenue', 'ge_6_quarters')} |",
        f"| **Revenue YoY pairable (latest Q vs Q-4)** | {fmt_cp(nse, 'revenue', 'has_yoy_pair')} | {fmt_cp(us, 'revenue', 'has_yoy_pair')} |",
        f"| **Revenue prior-Q YoY pairable (Q-1 vs Q-5)** | {fmt_cp(nse, 'revenue', 'has_prior_q_yoy_pair')} | {fmt_cp(us, 'revenue', 'has_prior_q_yoy_pair')} |",
        f"| **Revenue row matched: Total / Operating** | {g(nse, 'revenue', 'row_total_revenue')} / {g(nse, 'revenue', 'row_operating_revenue')} | {g(us, 'revenue', 'row_total_revenue')} / {g(us, 'revenue', 'row_operating_revenue')} |",
        f"| **Diluted EPS >= 5Q (`quarterly_income_stmt`)** | {fmt_cp(nse, 'stmt_diluted_eps', 'ge_5_quarters')} | {fmt_cp(us, 'stmt_diluted_eps', 'ge_5_quarters')} |",
        f"| **Reported EPS >= 5Q (`earnings_dates`)** | {fmt_cp(nse, 'earnings_dates_reported_eps', 'ge_5_quarters')} | {fmt_cp(us, 'earnings_dates_reported_eps', 'ge_5_quarters')} |",
        f"| **Reported EPS >= 6Q (`earnings_dates`)** | {fmt_cp(nse, 'earnings_dates_reported_eps', 'ge_6_quarters')} | {fmt_cp(us, 'earnings_dates_reported_eps', 'ge_6_quarters')} |",
        f"| **Reported EPS YoY pairable (latest Q vs Q-4)** | {fmt_cp(nse, 'earnings_dates_reported_eps', 'has_yoy_pair')} | {fmt_cp(us, 'earnings_dates_reported_eps', 'has_yoy_pair')} |",
        f"| **Reported EPS prior-Q YoY pairable (Q-1 vs Q-5)** | {fmt_cp(nse, 'earnings_dates_reported_eps', 'has_prior_q_yoy_pair')} | {fmt_cp(us, 'earnings_dates_reported_eps', 'has_prior_q_yoy_pair')} |",
        f"| **Rev >= 5Q AND Stmt Diluted EPS >= 5Q** | {fmt_cp(nse, 'combined', 'rev_and_stmt_diluted_eps_ge5')} | {fmt_cp(us, 'combined', 'rev_and_stmt_diluted_eps_ge5')} |",
        f"| **Rev >= 5Q AND Reported EPS >= 5Q** | {fmt_cp(nse, 'combined', 'rev_and_ed_reported_eps_ge5')} | {fmt_cp(us, 'combined', 'rev_and_ed_reported_eps_ge5')} |",
        f"| **Rev YoY AND Reported EPS YoY pairable** | {fmt_cp(nse, 'combined', 'rev_and_ed_eps_yoy_pair')} | {fmt_cp(us, 'combined', 'rev_and_ed_eps_yoy_pair')} |",
        f"| **Full Acceleration (Rev + EPS latest & prior-Q YoY)** | {fmt_cp(nse, 'combined', 'rev_and_ed_eps_full_accel')} | {fmt_cp(us, 'combined', 'rev_and_ed_eps_full_accel')} |",
        f"| **Base-Q EPS <= 0 (Reported EPS, % of YoY-pairable)** | {g(nse, 'earnings_dates_reported_eps', 'base_non_positive_pct_of_yoy')}% ({g(nse, 'earnings_dates_reported_eps', 'base_non_positive_count')}) | {g(us, 'earnings_dates_reported_eps', 'base_non_positive_pct_of_yoy')}% ({g(us, 'earnings_dates_reported_eps', 'base_non_positive_count')}) |",
        f"| **Usable next-earnings date (combined)** | {fmt_cp(nse, 'earnings_calendar', 'next_date_combined')} | {fmt_cp(us, 'earnings_calendar', 'next_date_combined')} |",
        f"| **  └─ via `earnings_dates` / via `calendar`** | {g(nse, 'earnings_calendar', 'next_date_earnings_dates_pct')}% / {g(nse, 'earnings_calendar', 'next_date_calendar_pct')}% | {g(us, 'earnings_calendar', 'next_date_earnings_dates_pct')}% / {g(us, 'earnings_calendar', 'next_date_calendar_pct')}% |",
        f"| **Usable last-earnings date** | {fmt_cp(nse, 'earnings_calendar', 'last_date')} | {fmt_cp(us, 'earnings_calendar', 'last_date')} |",
        f"| **Both next & last earnings dates** | {fmt_cp(nse, 'earnings_calendar', 'both_next_and_last')} | {fmt_cp(us, 'earnings_calendar', 'both_next_and_last')} |",
        f"| **Fetch time/symbol (avg / p50 / p95 / max)** | {g(nse, 'fetch_sec_avg')}s / {g(nse, 'fetch_sec_p50')}s / {g(nse, 'fetch_sec_p95')}s / {g(nse, 'fetch_sec_max')}s | {g(us, 'fetch_sec_avg')}s / {g(us, 'fetch_sec_p50')}s / {g(us, 'fetch_sec_p95')}s / {g(us, 'fetch_sec_max')}s |",
        f"| **Errors (stmt / earn_dates / cal)** | {g(nse, 'errors_and_empties', 'stmt_errors')} / {g(nse, 'errors_and_empties', 'earnings_dates_errors')} / {g(nse, 'errors_and_empties', 'calendar_errors')} | {g(us, 'errors_and_empties', 'stmt_errors')} / {g(us, 'errors_and_empties', 'earnings_dates_errors')} / {g(us, 'errors_and_empties', 'calendar_errors')} |",
        f"| **Empty responses (stmt / earn_dates / cal)** | {g(nse, 'errors_and_empties', 'stmt_empties')} / {g(nse, 'errors_and_empties', 'earnings_dates_empties')} / {g(nse, 'errors_and_empties', 'calendar_empties')} | {g(us, 'errors_and_empties', 'stmt_empties')} / {g(us, 'errors_and_empties', 'earnings_dates_empties')} / {g(us, 'errors_and_empties', 'calendar_empties')} |",
        f"| **Statement quarter-column distribution** | `{g(nse, 'stmt_cols_distribution')}` | `{g(us, 'stmt_cols_distribution')}` |",
        "",
    ]

    for mkt in ("NSE", "US"):
        s = summaries.get(mkt)
        if not s:
            continue
        no_data = s.get("no_data_symbols", [])
        no_rev = s.get("no_revenue_symbols", [])
        no_eps = s.get("no_ed_reported_eps_symbols", [])
        lines.append(f"## {mkt} — Symbols With Missing Data")
        lines.append(f"- **No data at all ({len(no_data)}):** {', '.join(no_data) if no_data else '(None)'}")
        lines.append(f"- **No quarterly revenue ({len(no_rev)}):** {', '.join(no_rev) if no_rev else '(None)'}")
        lines.append(f"- **No Reported EPS in `earnings_dates` ({len(no_eps)}):** {', '.join(no_eps) if no_eps else '(None)'}")
        lines.append("")

    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Phase 0 Fundamentals-Lite Coverage Audit")
    parser.add_argument("--nse-watchlist", default="config/nse_watchlist.txt")
    parser.add_argument("--us-watchlist", default="config/us_watchlist.txt")
    parser.add_argument("--workers", type=int, default=4, help="Bounded concurrency (default: 4)")
    parser.add_argument("--limit", type=int, default=0, help="Optional per-market symbol limit for smoke tests")
    parser.add_argument("--out-json", default="", help="Optional path to save full JSON report")
    parser.add_argument("--out-md", default="", help="Optional path to save markdown report")
    args = parser.parse_args()

    # Keep yfinance cache inside project dir (matches YFinanceProvider)
    try:
        cache_dir = os.path.abspath("data/cache/py-yfinance")
        os.makedirs(cache_dir, exist_ok=True)
        yf.set_tz_cache_location(cache_dir)
    except Exception:
        pass

    today = dt.datetime.now(dt.timezone.utc).date()

    nse_syms = load_watchlist(args.nse_watchlist)
    us_syms = load_watchlist(args.us_watchlist)
    if args.limit > 0:
        nse_syms = nse_syms[: args.limit]
        us_syms = us_syms[: args.limit]

    print(
        f"Starting Phase 0 coverage audit: NSE={len(nse_syms)} symbols, US={len(us_syms)} symbols, workers={args.workers}",
        file=sys.stderr,
        flush=True,
    )

    nse_rows, nse_wall = run_market("NSE", nse_syms, args.workers, today)
    us_rows, us_wall = run_market("US", us_syms, args.workers, today)

    summaries = {
        "NSE": summarize_market("NSE", nse_rows, nse_wall),
        "US": summarize_market("US", us_rows, us_wall),
    }

    md = format_markdown_report(summaries)
    print(md)

    if args.out_md:
        os.makedirs(os.path.dirname(os.path.abspath(args.out_md)), exist_ok=True)
        with open(args.out_md, "w", encoding="utf-8") as fh:
            fh.write(md)

    if args.out_json:
        os.makedirs(os.path.dirname(os.path.abspath(args.out_json)), exist_ok=True)
        payload = {
            "generated_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
            "yfinance_version": yf.__version__,
            "summaries": summaries,
            "symbols": {
                "NSE": [asdict(r) for r in nse_rows],
                "US": [asdict(r) for r in us_rows],
            },
        }
        with open(args.out_json, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
