"""
Workstream B5: Post-Trigger Outcome Filler (Zero Lookahead, Dual Cost Scenarios).

Computes for every TriggerEvent using strictly subsequent bars (> trigger_close_ts_utc):
  - Net R at +3, +6, +12 bars (on 5m grid) and at regular session close (16:00 ET)
  - MAE (R) and MFE (R) through session close
  - failure_within_4_bars: True if any of the next 4 closed bars closes back below pivot
  - Evaluated under BOTH configured round-trip cost scenarios: 0.05% (5 bps) and 0.10% (10 bps)
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo
import json
import os

import pandas as pd

NY_TZ = ZoneInfo("America/New_York")


def evaluate_trigger_outcome(
    trigger: Dict[str, Any],
    bars_5m: pd.DataFrame,
    cost_scenarios_rt: Tuple[float, ...] = (0.0005, 0.0010),
) -> Optional[Dict[str, Any]]:
    """Evaluates a single trigger event on strictly post-trigger 5m bars of the same US session."""
    if bars_5m is None or bars_5m.empty:
        return None
    entry = float(trigger["entry_price"])
    stop = float(trigger["structural_stop"])
    pivot = float(trigger["pivot"])
    risk = entry - stop
    if risk <= 1e-6:
        return None

    trig_close = pd.to_datetime(trigger["trigger_close_ts_utc"], utc=True)
    session_date = str(trigger["session_date"])

    idx = bars_5m.index
    idx_utc = idx.tz_localize("UTC") if idx.tz is None else idx.tz_convert("UTC")
    idx_ny = idx_utc.tz_convert(NY_TZ)

    # Strictly subsequent 5m bars in the same session whose start >= trigger_close_ts_utc
    mask = [
        (str(idx_ny[i].date()) == session_date and idx_utc[i] >= trig_close)
        for i in range(len(bars_5m))
    ]
    fwd = bars_5m.loc[mask].sort_index()
    if fwd.empty:
        return None

    highs = pd.to_numeric(fwd["High"], errors="coerce").to_numpy()
    lows = pd.to_numeric(fwd["Low"], errors="coerce").to_numpy()
    closes = pd.to_numeric(fwd["Close"], errors="coerce").to_numpy()

    mfe_r = round(float(max(0.0, float(highs.max()) - entry) / risk), 4)
    mae_r = round(float(max(0.0, entry - float(lows.min())) / risk), 4)
    failure_within_4 = bool(any(c < pivot for c in closes[:4]))

    def _net_r(exit_px: float, cost_rt: float) -> float:
        cost_usd = entry * cost_rt
        return round(((exit_px - entry) - cost_usd) / risk, 4)

    scenarios: Dict[str, Dict[str, Optional[float]]] = {}
    for c_rt in cost_scenarios_rt:
        label = f"{c_rt * 100.0:.2f}%"
        scenarios[label] = {
            "r_plus_3": _net_r(float(closes[2]), c_rt) if len(closes) >= 3 else None,
            "r_plus_6": _net_r(float(closes[5]), c_rt) if len(closes) >= 6 else None,
            "r_plus_12": _net_r(float(closes[11]), c_rt) if len(closes) >= 12 else None,
            "r_session_close": _net_r(float(closes[-1]), c_rt),
        }

    return {
        "trigger_id": trigger["trigger_id"],
        "breakout_key": trigger["breakout_key"],
        "session_date": session_date,
        "symbol": trigger["symbol"],
        "variant": trigger["variant"],
        "bars_observed": int(len(fwd)),
        "mfe_r": mfe_r,
        "mae_r": mae_r,
        "failure_within_4_bars": failure_within_4,
        "scenarios": scenarios,
    }


def fill_outcomes_store(
    triggers_path: str,
    outcomes_path: str,
    bars_5m_by_symbol: Dict[str, pd.DataFrame],
    cost_scenarios_rt: Tuple[float, ...] = (0.0005, 0.0010),
) -> int:
    """Reads triggers JSONL, computes post-trigger outcomes, and atomically writes outcomes JSONL."""
    t_path = Path(triggers_path)
    if not t_path.is_file():
        return 0
    o_path = Path(outcomes_path)
    o_path.parent.mkdir(parents=True, exist_ok=True)

    existing: Dict[str, Dict[str, Any]] = {}
    if o_path.is_file():
        for ln in o_path.read_text(encoding="utf-8").splitlines():
            if ln.strip():
                try:
                    obj = json.loads(ln)
                    existing[obj["trigger_id"]] = obj
                except Exception:
                    continue

    updated = 0
    for ln in t_path.read_text(encoding="utf-8").splitlines():
        if not ln.strip():
            continue
        trig = json.loads(ln)
        sym = trig["symbol"]
        df_5m = bars_5m_by_symbol.get(sym)
        if df_5m is None or df_5m.empty:
            continue
        out = evaluate_trigger_outcome(trig, df_5m, cost_scenarios_rt=cost_scenarios_rt)
        if out is not None:
            existing[out["trigger_id"]] = out
            updated += 1

    tmp = str(o_path) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        for row in existing.values():
            f.write(json.dumps(row) + "\n")
    os.replace(tmp, o_path)
    return updated
