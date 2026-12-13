#!/usr/bin/env python3
"""
Workstream C: Read-Only Forward-Ledger Statistical Analysis Tool (`analyze_ledger.py`).

Reads `logs/forward_test_ledger.jsonl` + `logs/forward_test_outcomes.jsonl` and produces
strictly DESCRIPTIVE performance reports (ZERO threshold recommendations):
  - C1: Closed main signals (excluding stale/hindsight/legacy/LATE_CHASE_SHADOW rows):
        count, mean & median R after costs, win rate, R-weighted profit factor,
        bootstrap 95% confidence interval for mean R, explicit "< 60 sample too small" warning,
        and breakdowns by grade, score bucket, extension at alert, volume multiple,
        market, sector, and fill_basis.
  - C2: Separate identical report for the `LATE_CHASE_SHADOW` bucket:
        (a) signal-close fill vs. (b) pullback-to-pivot fill (including pullback fill rate).

Usage:
  ./venv/bin/python analyze_ledger.py
  ./venv/bin/python analyze_ledger.py --ledger logs/forward_test_ledger.jsonl --outcomes logs/forward_test_outcomes.jsonl
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
import json

import numpy as np


MIN_SAMPLE_WARNING = 60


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


def _read_jsonl(path: str) -> List[Dict[str, Any]]:
    p = Path(path)
    if not p.is_file():
        return []
    rows = []
    for ln in p.read_text(encoding="utf-8").splitlines():
        ln = ln.strip()
        if ln:
            try:
                rows.append(json.loads(ln))
            except Exception:
                continue
    return rows


def _infer_market(rec: Dict[str, Any]) -> str:
    mkt = str(rec.get("market") or "").upper()
    if mkt in ("US", "NSE", "CRYPTO"):
        return mkt
    prof = str(rec.get("profile_name") or "").upper()
    if "NSE" in prof:
        return "NSE"
    if "US" in prof:
        return "US"
    sym = str(rec.get("symbol") or "").upper()
    if sym.endswith(".NS") or sym.endswith(".BO"):
        return "NSE"
    if "-USD" in sym:
        return "CRYPTO"
    return "US" if sym else "UNKNOWN"


def _score_bucket(score: Any) -> str:
    if score is None:
        return "UNKNOWN"
    try:
        v = float(score)
    except Exception:
        return "UNKNOWN"
    if v >= 90:
        return "90+"
    if v >= 80:
        return "80-89"
    if v >= 70:
        return "70-79"
    return "<70"


def _ext_bucket(ext: Any) -> str:
    if ext is None:
        return "UNKNOWN"
    try:
        v = float(ext)
    except Exception:
        return "UNKNOWN"
    if v < 0.25:
        return "<0.25%"
    if v < 0.50:
        return "0.25-0.50%"
    if v <= 1.00:
        return "0.50-1.00%"
    return ">1.00%"


def _vol_bucket(rvol: Any) -> str:
    if rvol is None:
        return "UNKNOWN"
    try:
        v = float(rvol)
    except Exception:
        return "UNKNOWN"
    if v < 1.2:
        return "<1.2x"
    if v < 1.8:
        return "1.2-1.8x"
    if v < 2.5:
        return "1.8-2.5x"
    return ">=2.5x"


def _summarize_r(r_values: Sequence[float]) -> Dict[str, Any]:
    n = len(r_values)
    if n == 0:
        return {
            "count": 0,
            "mean_r": None,
            "median_r": None,
            "ci_95": (None, None),
            "win_rate_pct": None,
            "profit_factor": None,
            "sample_too_small": True,
        }
    arr = np.asarray(r_values, dtype=float)
    wins = arr[arr > 0]
    losses = arr[arr <= 0]
    gw = float(wins.sum())
    gl = abs(float(losses.sum()))
    pf = round(gw / gl, 3) if gl > 0 else (999.0 if gw > 0 else 0.0)
    ci_lo, ci_hi = bootstrap_mean_ci(arr)
    return {
        "count": n,
        "mean_r": round(float(arr.mean()), 4),
        "median_r": round(float(np.median(arr)), 4),
        "ci_95": (ci_lo, ci_hi),
        "win_rate_pct": round(len(wins) / n * 100.0, 2),
        "profit_factor": pf,
        "sample_too_small": n < MIN_SAMPLE_WARNING,
    }


def _is_excluded_stale_or_legacy(rec: Dict[str, Any], out: Dict[str, Any]) -> bool:
    dh = rec.get("data_health") or {}
    return bool(
        rec.get("legacy") is True
        or out.get("legacy") is True
        or rec.get("stale") is True
        or rec.get("hindsight") is True
        or dh.get("stale_data") is True
        or out.get("stale_or_hindsight") is True
        or out.get("status") == "EXCLUDED_STALE_HINDSIGHT"
    )


def analyze_forward_ledger(
    ledger_path: str = "logs/forward_test_ledger.jsonl",
    outcomes_path: str = "logs/forward_test_outcomes.jsonl",
) -> Dict[str, Any]:
    """
    Pure read-only analysis of closed main signals (C1) and LATE_CHASE_SHADOW (C2).
    """
    ledger_rows = _read_jsonl(ledger_path)
    outcomes_rows = _read_jsonl(outcomes_path)
    out_by_id = {o["signal_id"]: o for o in outcomes_rows if o.get("signal_id")}

    main_closed: List[Tuple[Dict[str, Any], Dict[str, Any], float]] = []
    shadow_signal_close: List[Tuple[Dict[str, Any], Dict[str, Any], float]] = []
    shadow_pullback: List[Tuple[Dict[str, Any], Dict[str, Any], float]] = []
    shadow_total_closed = 0
    excluded_count = 0

    for rec in ledger_rows:
        sig_id = rec.get("signal_id")
        out = out_by_id.get(sig_id)
        if not out:
            continue
        if _is_excluded_stale_or_legacy(rec, out):
            excluded_count += 1
            continue
        if out.get("evaluated") is not True or out.get("status") not in ("EVALUATED", "SUCCESS"):
            continue

        bucket = rec.get("bucket")
        r_val = out.get("hypothetical_r")
        if bucket == "LATE_CHASE_SHADOW":
            shadow_total_closed += 1
            sc_r = (out.get("signal_close_fill") or {}).get("hypothetical_r", r_val)
            if sc_r is not None:
                shadow_signal_close.append((rec, out, float(sc_r)))
            pb = out.get("pullback_to_pivot_fill") or {}
            if pb.get("filled") is True and pb.get("hypothetical_r") is not None:
                shadow_pullback.append((rec, out, float(pb["hypothetical_r"])))
        else:
            if r_val is not None:
                main_closed.append((rec, out, float(r_val)))

    def _build_breakdowns(rows: Sequence[Tuple[Dict[str, Any], Dict[str, Any], float]]) -> Dict[str, Dict[str, Dict[str, Any]]]:
        extractors = {
            "grade": lambda r, o: str(r.get("grade") or r.get("quant_grade") or "UNKNOWN"),
            "score_bucket": lambda r, o: _score_bucket(r.get("score") if r.get("score") is not None else r.get("quant_score")),
            "extension_at_alert": lambda r, o: _ext_bucket(
                r.get("extension_pct") if r.get("extension_pct") is not None else (r.get("price") or {}).get("extension_pct")
            ),
            "volume_multiple": lambda r, o: _vol_bucket(
                r.get("rvol") if r.get("rvol") is not None else (r.get("shadow_features") or {}).get("rvol")
            ),
            "market": lambda r, o: _infer_market(r),
            "sector": lambda r, o: str(r.get("sector") or (r.get("metadata") or {}).get("sector") or "UNKNOWN"),
            "fill_basis": lambda r, o: str(o.get("fill_basis") or r.get("fill_basis") or "UNKNOWN"),
        }
        result: Dict[str, Dict[str, Dict[str, Any]]] = {}
        for dim, fn in extractors.items():
            grouped: Dict[str, List[float]] = {}
            for rec, out, rv in rows:
                key = fn(rec, out)
                grouped.setdefault(key, []).append(rv)
            result[dim] = {k: _summarize_r(v) for k, v in sorted(grouped.items())}
        return result

    return {
        "total_ledger_rows": len(ledger_rows),
        "excluded_stale_hindsight_legacy": excluded_count,
        "main_closed": {
            "overall": _summarize_r([rv for _, _, rv in main_closed]),
            "breakdowns": _build_breakdowns(main_closed),
        },
        "late_chase_shadow": {
            "total_closed_shadow_rows": shadow_total_closed,
            "pullback_fill_rate_pct": round(len(shadow_pullback) / shadow_total_closed * 100.0, 2) if shadow_total_closed else 0.0,
            "signal_close_fill": {
                "overall": _summarize_r([rv for _, _, rv in shadow_signal_close]),
                "breakdowns": _build_breakdowns(shadow_signal_close),
            },
            "pullback_to_pivot_fill": {
                "overall": _summarize_r([rv for _, _, rv in shadow_pullback]),
                "breakdowns": _build_breakdowns(shadow_pullback),
            },
        },
    }


def _fmt_summary_line(label: str, s: Dict[str, Any]) -> str:
    if s["count"] == 0:
        return f"| `{label}` | `0` | N/A | N/A | N/A | N/A | N/A |"
    lo, hi = s["ci_95"]
    ci_s = f"[{lo:+.3f}, {hi:+.3f}]" if (lo is not None and hi is not None) else "N/A"
    return (
        f"| `{label}` | `{s['count']}` | `{s['mean_r']:+.3f}R` | `{s['median_r']:+.3f}R` | "
        f"`{ci_s}` | `{s['win_rate_pct']}%` | `{s['profit_factor']}` |"
    )


def format_analysis_markdown(report: Dict[str, Any]) -> str:
    lines = [
        "# Forward-Test Ledger Descriptive Analysis (`analyze_ledger.py`)",
        "",
        "> **Descriptive Only:** Reports observed closed-signal outcomes with bootstrap 95% confidence intervals. No threshold changes or parameter recommendations are emitted.",
        "",
        f"- **Total Ledger Rows Scanned:** `{report['total_ledger_rows']}`",
        f"- **Excluded (Stale / Hindsight / Legacy):** `{report['excluded_stale_hindsight_legacy']}`",
        "",
        "---",
        "",
        "## C1. Closed Main Signals (Excluding Stale, Hindsight, Legacy & Shadow)",
        "",
    ]

    m_ov = report["main_closed"]["overall"]
    if m_ov["sample_too_small"]:
        lines.append(f"> ⚠️ **SAMPLE TOO SMALL:** Only `{m_ov['count']}` closed main signals (minimum `{MIN_SAMPLE_WARNING}` required for stable inference).\n")

    lines.extend([
        "| Cohort | N | Mean R | Median R | Bootstrap 95% CI | Win Rate | Profit Factor |",
        "|---|---:|---:|---:|---|---:|---:|",
        _fmt_summary_line("ALL_MAIN_CLOSED", m_ov),
        "",
    ])

    for dim, groups in report["main_closed"]["breakdowns"].items():
        if not groups:
            continue
        lines.append(f"### Breakdown by `{dim}`")
        lines.append("")
        lines.append("| Bucket | N | Mean R | Median R | Bootstrap 95% CI | Win Rate | Profit Factor |")
        lines.append("|---|---:|---:|---:|---|---:|---:|")
        for b_key, stats in groups.items():
            lines.append(_fmt_summary_line(b_key, stats))
        lines.append("")

    sh = report["late_chase_shadow"]
    sc_ov = sh["signal_close_fill"]["overall"]
    pb_ov = sh["pullback_to_pivot_fill"]["overall"]
    lines.extend([
        "---",
        "",
        "## C2. `LATE_CHASE_SHADOW` Bucket (Signal-Close Fill vs. Pullback-to-Pivot Fill)",
        "",
        f"- **Closed Shadow Signals:** `{sh['total_closed_shadow_rows']}` | **Pullback-to-Pivot Fill Rate:** `{sh['pullback_fill_rate_pct']}%`",
    ])
    if sc_ov["sample_too_small"]:
        lines.append(f"\n> ⚠️ **SAMPLE TOO SMALL:** Only `{sc_ov['count']}` closed shadow signals (minimum `{MIN_SAMPLE_WARNING}`).\n")
    lines.extend([
        "",
        "| Shadow Fill Model | N | Mean R | Median R | Bootstrap 95% CI | Win Rate | Profit Factor |",
        "|---|---:|---:|---:|---|---:|---:|",
        _fmt_summary_line("signal_close_fill", sc_ov),
        _fmt_summary_line("pullback_to_pivot_fill", pb_ov),
        "",
    ])
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Read-only descriptive analysis of forward_test_ledger.jsonl")
    parser.add_argument("--ledger", default="logs/forward_test_ledger.jsonl")
    parser.add_argument("--outcomes", default="logs/forward_test_outcomes.jsonl")
    parser.add_argument("--json", action="store_true", help="Emit JSON instead of Markdown")
    parser.add_argument("--out", default=None, help="Optional output file path")
    args = parser.parse_args(argv)

    rep = analyze_forward_ledger(args.ledger, args.outcomes)
    text = json.dumps(rep, indent=2) if args.json else format_analysis_markdown(rep)
    if args.out:
        out_p = Path(args.out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
