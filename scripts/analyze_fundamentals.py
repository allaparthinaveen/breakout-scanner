#!/usr/bin/env python3
"""
Phase 3: Pre-Registered Forward Fundamentals Analysis Tool (Read-Only)
======================================================================
Reads forward-test ledger (`logs/forward_test_ledger.jsonl`) and/or tripwire
events (`data/fast_trigger/tripwire_events.jsonl`), evaluates CLOSED signals
only (excluding stale and shadow rows unless explicitly requested), and reports
per market SEPARATELY (US and NSE):

  - Group A vs Group B vs Group C:
      * US Group A: status=='OK' AND eps_yoy_pct >= 20 AND growth_accelerating AND revenue_yoy_pct >= 10
      * NSE Group A: status=='OK' AND eps_yoy_pct >= 20 AND growth_accelerating (no revenue condition)
      * Group B: status=='OK' and not Group A
      * Group C: status != 'OK' (or missing fundamentals)
  - Per-group: count, mean R after costs, median R after costs, win rate, profit factor
  - Bootstrap 95% CI on difference in mean R (A minus B)
  - Explicit "SAMPLE TOO SMALL" warning unless closed signals >= 60 AND
    Group A >= 20 AND Group B >= 20.

Follows frozen pre-registration: `docs/fundamentals_lite_preregistration.md`.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from breakout_scanner.fundamentals_lite import (
    classify_fundamentals_group,
    infer_market,
    load_fundamentals_config,
)


def _compute_stats(r_vals: Sequence[float]) -> Dict[str, Any]:
    arr = np.asarray(list(r_vals), dtype=float)
    n = len(arr)
    if n == 0:
        return {
            "count": 0,
            "mean_r": None,
            "median_r": None,
            "win_rate_pct": None,
            "profit_factor": None,
        }
    wins = arr[arr > 0]
    losses = arr[arr < 0]
    gw = float(wins.sum()) if len(wins) else 0.0
    gl = float(abs(losses.sum())) if len(losses) else 0.0
    pf = round(gw / gl, 3) if gl > 0 else (999.0 if gw > 0 else 0.0)
    return {
        "count": n,
        "mean_r": round(float(arr.mean()), 4),
        "median_r": round(float(np.median(arr)), 4),
        "win_rate_pct": round(float((arr > 0).mean() * 100.0), 1),
        "profit_factor": pf,
    }


def _bootstrap_ci(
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
    ai = rng.integers(0, len(a), size=(n_resamples, len(a)))
    bi = rng.integers(0, len(b), size=(n_resamples, len(b)))
    diffs = a[ai].mean(axis=1) - b[bi].mean(axis=1)
    alpha = (1.0 - conf) / 2.0
    lo, hi = np.quantile(diffs, [alpha, 1.0 - alpha])
    return {
        "diff_mean_r": round(float(a.mean() - b.mean()), 4),
        "ci_low": round(float(lo), 4),
        "ci_high": round(float(hi), 4),
        "ci_above_zero": bool(lo > 0.0),
    }


def _load_jsonl(path: Path) -> List[Dict[str, Any]]:
    if not path.is_file():
        return []
    out: List[Dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
            if isinstance(obj, dict):
                out.append(obj)
        except Exception:
            continue
    return out


def extract_closed_1h_rows(
    rows: Sequence[Dict[str, Any]],
    include_shadow: bool = False,
    include_stale: bool = False,
) -> List[Dict[str, Any]]:
    """Extracts closed 1H forward ledger rows with net R after costs."""
    out: List[Dict[str, Any]] = []
    for r in rows:
        sym = str(r.get("symbol") or "")
        if not sym or "-USD" in sym.upper():
            continue
        bucket = str(r.get("bucket") or "MAIN").upper()
        if not include_shadow and bucket == "LATE_CHASE_SHADOW":
            continue
        code = str(r.get("code") or "").upper()
        if not include_stale and ("STALE" in code or r.get("stale") is True):
            continue

        # Closed outcome from execution.realized_r OR evaluated what_if_outcome.hypothetical_r
        r_val: Optional[float] = None
        ex = r.get("execution") or {}
        if ex.get("realized_r") is not None:
            r_val = float(ex["realized_r"])
        else:
            wi = r.get("what_if_outcome") or {}
            if wi.get("evaluated") and wi.get("hypothetical_r") is not None:
                r_val = float(wi["hypothetical_r"])

        if r_val is None:
            continue

        mkt = infer_market(sym)
        out.append(
            {
                "source": "1H_LEDGER",
                "market": mkt,
                "symbol": sym,
                "r_after_costs": r_val,
                "fundamentals": r.get("fundamentals"),
            }
        )
    return out


def extract_closed_tripwire_rows(
    rows: Sequence[Dict[str, Any]],
    include_stale: bool = False,
) -> List[Dict[str, Any]]:
    """Extracts closed tripwire rows (outcome_r_after_costs present, trade_status=='CLOSED')."""
    out: List[Dict[str, Any]] = []
    for r in rows:
        sym = str(r.get("symbol") or "")
        if not sym:
            continue
        if not include_stale and r.get("stale") is True:
            continue
        if str(r.get("trade_status") or "").upper() != "CLOSED":
            continue
        rv = r.get("outcome_r_after_costs")
        if rv is None:
            continue
        mkt = infer_market(sym, r.get("market"))
        out.append(
            {
                "source": f"TRIPWIRE:{r.get('source_timeframe', '1H_VCP')}",
                "market": mkt,
                "symbol": sym,
                "r_after_costs": float(rv),
                "fundamentals": r.get("fundamentals"),
            }
        )
    return out


def analyze_records(
    records: Sequence[Dict[str, Any]],
    cfg: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    eff_cfg = cfg or load_fundamentals_config()
    an = eff_cfg.get("analysis", {})
    min_total = int(an.get("forward_min_total_closed", 60))
    min_per = int(an.get("forward_min_per_group", 20))
    n_boot = int(an.get("bootstrap_resamples", 10000))
    seed = int(an.get("bootstrap_seed", 42))
    conf = float(an.get("confidence_level", 0.95))

    result: Dict[str, Any] = {"markets": {}}
    for mkt in ("US", "NSE"):
        mkt_rows = [r for r in records if r["market"] == mkt]
        groups: Dict[str, List[float]] = {"A": [], "B": [], "C": []}
        for r in mkt_rows:
            g = classify_fundamentals_group(r.get("fundamentals"), mkt, cfg=eff_cfg)
            groups[g].append(float(r["r_after_costs"]))

        total_closed = len(mkt_rows)
        sample_too_small = (
            total_closed < min_total
            or len(groups["A"]) < min_per
            or len(groups["B"]) < min_per
        )
        ci = _bootstrap_ci(groups["A"], groups["B"], n_resamples=n_boot, seed=seed, conf=conf)
        result["markets"][mkt] = {
            "total_closed": total_closed,
            "min_total_required": min_total,
            "min_per_group_required": min_per,
            "sample_too_small": sample_too_small,
            "groups": {g: _compute_stats(vals) for g, vals in groups.items()},
            "a_minus_b": ci,
            "decision": (
                "SAMPLE TOO SMALL"
                if sample_too_small
                else ("CONTINUE (CI > 0)" if ci["ci_above_zero"] else "CLOSE LANE (CI <= 0)")
            ),
        }
    return result


def format_markdown(analysis: Dict[str, Any]) -> str:
    lines = ["# Fundamentals-Lite Pre-Registered Forward Analysis", ""]
    for mkt in ("US", "NSE"):
        m = analysis["markets"].get(mkt)
        if not m:
            continue
        lines.append(f"## Market: {mkt}")
        if m["sample_too_small"]:
            lines.append(
                f"> ⚠️ **SAMPLE TOO SMALL** (closed={m['total_closed']}/{m['min_total_required']}, "
                f"A={m['groups']['A']['count']}/{m['min_per_group_required']}, "
                f"B={m['groups']['B']['count']}/{m['min_per_group_required']})"
            )
        lines.append("")
        lines.append("| Group | N | Mean R | Median R | Win Rate | Profit Factor |")
        lines.append("|---|---:|---:|---:|---:|---:|")
        for g in ("A", "B", "C"):
            st = m["groups"][g]
            lines.append(
                f"| **Group {g}** | {st['count']} | {st['mean_r']} | {st['median_r']} | "
                f"{st['win_rate_pct']}% | {st['profit_factor']} |"
            )
        ci = m["a_minus_b"]
        lines.append("")
        lines.append(
            f"- **A minus B Mean R:** `{ci['diff_mean_r']}` | "
            f"**95% Bootstrap CI:** `[{ci['ci_low']}, {ci['ci_high']}]` | "
            f"**Decision:** `{m['decision']}`"
        )
        lines.append("")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Pre-registered Fundamentals-Lite Forward Analysis")
    parser.add_argument("--ledger", default="logs/forward_test_ledger.jsonl")
    parser.add_argument("--tripwire", default="data/fast_trigger/tripwire_events.jsonl")
    parser.add_argument("--source", choices=["both", "1h", "tripwire"], default="both")
    parser.add_argument("--include-shadow", action="store_true", help="Include LATE_CHASE_SHADOW rows")
    parser.add_argument("--include-stale", action="store_true", help="Include stale-marked rows")
    parser.add_argument("--json", action="store_true", help="Output raw JSON instead of Markdown")
    args = parser.parse_args()

    records: List[Dict[str, Any]] = []
    if args.source in ("both", "1h"):
        records.extend(
            extract_closed_1h_rows(
                _load_jsonl(Path(args.ledger)),
                include_shadow=args.include_shadow,
                include_stale=args.include_stale,
            )
        )
    if args.source in ("both", "tripwire"):
        records.extend(
            extract_closed_tripwire_rows(
                _load_jsonl(Path(args.tripwire)),
                include_stale=args.include_stale,
            )
        )

    analysis = analyze_records(records)
    if args.json:
        print(json.dumps(analysis, indent=2))
    else:
        print(format_markdown(analysis))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
