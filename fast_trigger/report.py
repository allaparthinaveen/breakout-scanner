"""
Workstream B6: Paired Variant Comparison Report & Descriptive Filter Breakdown.

Compares T0 (1H close), T1 (15m close), T2 (5m close), and T3 (5m High >= pivot + 0.1*ATR)
STRICTLY PAIRED on the exact same breakouts (`breakout_key`), computing:
  - Trigger count, fakeout rate (`failure_within_4_bars`), median extension at entry
  - Mean & median R after costs (`0.05%` and `0.10%` scenarios), win rate, profit factor
  - Paired delta mean R vs T0 with bootstrap 95% confidence interval
  - Descriptive pass/fail breakdown per B4 log-only filter (zero threshold recommendations)
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
import json

import numpy as np

VARIANTS = ("T0", "T1", "T2", "T3")


def bootstrap_mean_ci(
    values: Sequence[float],
    n_resamples: int = 2000,
    seed: int = 42,
) -> Tuple[Optional[float], Optional[float]]:
    arr = np.asarray(values, dtype=float)
    if len(arr) < 2:
        return None, None
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(arr), size=(n_resamples, len(arr)))
    means = arr[idx].mean(axis=1)
    lo, hi = np.percentile(means, [2.5, 97.5])
    return round(float(lo), 4), round(float(hi), 4)


def _summarize_r_series(
    rows: Sequence[Tuple[Dict[str, Any], Dict[str, Any]]],
    cost_key: str = "0.10%",
) -> Dict[str, Any]:
    if not rows:
        return {"n": 0}
    r_vals = [
        float(out["scenarios"][cost_key]["r_session_close"])
        for _, out in rows
        if out.get("scenarios", {}).get(cost_key, {}).get("r_session_close") is not None
    ]
    if not r_vals:
        return {"n": 0}
    exts = [float(tr.get("extension_pct", 0.0)) for tr, _ in rows]
    fakeouts = [bool(out.get("failure_within_4_bars", False)) for _, out in rows]
    wins = [r for r in r_vals if r > 0]
    losses = [r for r in r_vals if r <= 0]
    gw = sum(wins)
    gl = abs(sum(losses))
    pf = round(gw / gl, 3) if gl > 0 else (999.0 if gw > 0 else 0.0)
    ci_lo, ci_hi = bootstrap_mean_ci(r_vals)
    return {
        "n": len(r_vals),
        "fakeout_rate_pct": round(sum(fakeouts) / len(fakeouts) * 100.0, 2),
        "median_ext_pct": round(float(np.median(exts)), 3),
        "mean_r": round(float(np.mean(r_vals)), 4),
        "median_r": round(float(np.median(r_vals)), 4),
        "ci_95": (ci_lo, ci_hi),
        "win_rate_pct": round(len(wins) / len(r_vals) * 100.0, 2),
        "profit_factor": pf,
    }


def build_paired_comparison(
    triggers: Sequence[Dict[str, Any]],
    outcomes: Sequence[Dict[str, Any]],
    primary_cost: str = "0.10%",
    secondary_cost: str = "0.05%",
    min_paired_n: int = 60,
) -> Dict[str, Any]:
    out_by_id = {o["trigger_id"]: o for o in outcomes if o.get("trigger_id")}
    by_breakout: Dict[str, Dict[str, Tuple[Dict[str, Any], Dict[str, Any]]]] = {}
    for tr in triggers:
        tid = tr.get("trigger_id")
        if tid in out_by_id:
            by_breakout.setdefault(tr["breakout_key"], {})[tr["variant"]] = (tr, out_by_id[tid])

    # Strictly paired breakouts where ALL 4 variants (T0, T1, T2, T3) were observed
    fully_paired_keys = sorted(
        bk for bk, vmap in by_breakout.items() if all(v in vmap for v in VARIANTS)
    )

    variant_stats: Dict[str, Dict[str, Any]] = {}
    for v in VARIANTS:
        paired_rows = [by_breakout[bk][v] for bk in fully_paired_keys]
        all_rows = [vmap[v] for vmap in by_breakout.values() if v in vmap]
        s_primary = _summarize_r_series(paired_rows, primary_cost)
        s_secondary = _summarize_r_series(paired_rows, secondary_cost)

        delta_vs_t0 = None
        if v != "T0" and fully_paired_keys:
            deltas = []
            for bk in fully_paired_keys:
                r_v = by_breakout[bk][v][1]["scenarios"][primary_cost]["r_session_close"]
                r_0 = by_breakout[bk]["T0"][1]["scenarios"][primary_cost]["r_session_close"]
                if r_v is not None and r_0 is not None:
                    deltas.append(float(r_v) - float(r_0))
            if deltas:
                lo, hi = bootstrap_mean_ci(deltas)
                delta_vs_t0 = {
                    "mean_delta_r": round(float(np.mean(deltas)), 4),
                    "ci_95": (lo, hi),
                    "beats_prereg_gate": bool(
                        len(deltas) >= min_paired_n
                        and float(np.mean(deltas)) >= 0.15
                        and lo is not None
                        and lo > 0.0
                    ),
                }

        variant_stats[v] = {
            "paired_n": len(paired_rows),
            "all_observed_n": len(all_rows),
            "primary_010": s_primary,
            "secondary_005": s_secondary,
            "delta_vs_t0_010": delta_vs_t0,
        }

    # Descriptive pass/fail breakdown per B4 log-only filter (across all observed rows)
    all_pairs = [(tr, out_by_id[tr["trigger_id"]]) for tr in triggers if tr.get("trigger_id") in out_by_id]
    filters = {
        "daily_trend_ok": lambda t: t.get("daily_trend_ok") is True,
        "tod_rvol_gte_1_5": lambda t: (t.get("tod_rvol") or 0.0) >= 1.5,
        "cum_day_rvol_gte_1_2": lambda t: (t.get("cum_day_rvol") or 0.0) >= 1.2,
        "close_location_gte_0_6": lambda t: (t.get("close_location") or 0.0) >= 0.6,
        "above_session_vwap": lambda t: (t.get("vwap_distance_pct") or -999.0) >= 0.0,
        "gap_pct_lte_2_0": lambda t: t.get("gap_pct") is not None and abs(float(t["gap_pct"])) <= 2.0,
    }
    filter_breakdown: Dict[str, Dict[str, Any]] = {}
    for fname, pred in filters.items():
        passed = [(t, o) for t, o in all_pairs if pred(t)]
        failed = [(t, o) for t, o in all_pairs if not pred(t)]
        filter_breakdown[fname] = {
            "pass": _summarize_r_series(passed, primary_cost),
            "fail": _summarize_r_series(failed, primary_cost),
        }

    return {
        "paired_breakout_count": len(fully_paired_keys),
        "min_required_paired_breakouts": min_paired_n,
        "sample_too_small": len(fully_paired_keys) < min_paired_n,
        "variants": variant_stats,
        "filter_breakdown": filter_breakdown,
    }


def format_comparison_markdown(report: Dict[str, Any]) -> str:
    n_paired = report["paired_breakout_count"]
    min_n = report["min_required_paired_breakouts"]
    lines = [
        "# Fast-Trigger Paired Variant Comparison Report (Shadow, Log-Only)",
        "",
        f"- **Fully Paired Breakouts (T0+T1+T2+T3 observed):** `{n_paired}` / `{min_n}` pre-registered minimum",
    ]
    if report["sample_too_small"]:
        lines.append(f"- **⚠️ SAMPLE TOO SMALL:** Fewer than `{min_n}` paired breakouts — descriptive only; DO NOT make keep/drop decisions yet.")
    lines.extend([
        "",
        "## 1. Paired Variant Metrics (Primary: `0.10%` Round-Trip Cost)",
        "",
        "| Variant | Paired N | Fakeout (<=4b) | Med Ext % | Mean R (0.10%) | Med R (0.10%) | Win Rate | PF | Mean R (0.05%) | Delta vs T0 (95% CI) |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---|",
    ])
    for v in VARIANTS:
        vs = report["variants"][v]
        p = vs["primary_010"]
        s = vs["secondary_005"]
        d = vs["delta_vs_t0_010"]
        if p.get("n", 0) == 0:
            lines.append(f"| `{v}` | `0` | N/A | N/A | N/A | N/A | N/A | N/A | N/A | N/A |")
            continue
        d_str = "Baseline" if v == "T0" else (
            f"`{d['mean_delta_r']:+.3f}R` ({d['ci_95'][0]}, {d['ci_95'][1]})" if d else "N/A"
        )
        lines.append(
            f"| `{v}` | `{p['n']}` | `{p['fakeout_rate_pct']}%` | `{p['median_ext_pct']}%` | "
            f"`{p['mean_r']:+.3f}R` | `{p['median_r']:+.3f}R` | `{p['win_rate_pct']}%` | `{p['profit_factor']}` | "
            f"`{s.get('mean_r', 0.0):+.3f}R` | {d_str} |"
        )

    lines.extend([
        "",
        "## 2. Descriptive Pass/Fail Breakdown by B4 Log-Only Filter (`0.10%` Cost)",
        "",
        "| Filter | Pass N | Pass Mean R | Pass WR | Fail N | Fail Mean R | Fail WR |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ])
    for fname, fb in report["filter_breakdown"].items():
        ps, fl = fb["pass"], fb["fail"]
        p_r = f"`{ps['mean_r']:+.3f}R`" if ps.get("n") else "N/A"
        p_w = f"`{ps['win_rate_pct']}%`" if ps.get("n") else "N/A"
        f_r = f"`{fl['mean_r']:+.3f}R`" if fl.get("n") else "N/A"
        f_w = f"`{fl['win_rate_pct']}%`" if fl.get("n") else "N/A"
        lines.append(f"| `{fname}` | `{ps.get('n', 0)}` | {p_r} | {p_w} | `{fl.get('n', 0)}` | {f_r} | {f_w} |")
    return "\n".join(lines) + "\n"
