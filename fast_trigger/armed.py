"""
Workstream B1: Armed Watchlist Store (Session-Scoped, US Equities Only).

After each existing 1H scan, arms setups already in CONTRACTION or within 1.0 ATR
below the pivot, storing pivot, structural stop (identical to existing scanner so R
is 1:1 comparable), ATR, composite score, and time armed. Clears cleanly at session end.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
import json
import os


@dataclass
class ArmedCandidate:
    symbol: str
    session_date: str
    pivot: float
    structural_stop: float
    atr: float
    score: float
    time_armed_utc: str
    direction: int = 1
    state_at_arm: str = "CONTRACTION"
    distance_atr: Optional[float] = None
    context_summary: str = ""
    source_timeframe: str = "1H_VCP"   # "1H_VCP" or "DAILY_55D"
    # Raw 5 factor values preserved for Phase 4 forward audit logging
    factor_htf_confirmed: Optional[bool] = None
    factor_sector_rs_pct: Optional[float] = None
    factor_rs_trend: Optional[str] = None
    factor_risk_pct: Optional[float] = None
    factor_vdu_ratio: Optional[float] = None
    factor_pierced_count: Optional[int] = None


from breakout_scanner.confluence import (
    compute_live_htf_trend,
    compute_live_rs_20bar,
)


def extract_tripwire_factors(setup: Any, pivot: float, stop: float) -> Dict[str, Any]:
    """Extracts the exact 5 raw factor inputs used by `compute_calibrated_tripwire_score`."""
    htf_ok = bool(getattr(setup, "htf_confirmed", False)) or getattr(setup, "htf_trend", 0) == 1
    sec_rs_raw = getattr(setup, "sector_rs_pct", None)
    sec_rs = round(float(sec_rs_raw), 2) if sec_rs_raw is not None else None
    rs_trend = getattr(setup, "rs_trend", None)
    risk_pct = round(((pivot - stop) / pivot * 100.0), 2) if (pivot > 0 and stop > 0 and stop < pivot) else 0.0
    vdu_raw = getattr(setup, "vdu_ratio", None)
    vdu = round(float(vdu_raw), 3) if vdu_raw is not None else None
    pierced = int(getattr(setup, "failed_breakouts_in_base", 0) or 0)
    return {
        "factor_htf_confirmed": htf_ok,
        "factor_sector_rs_pct": sec_rs,
        "factor_rs_trend": str(rs_trend) if rs_trend else None,
        "factor_risk_pct": risk_pct,
        "factor_vdu_ratio": vdu,
        "factor_pierced_count": pierced,
    }


def compute_calibrated_tripwire_score(setup: Any, pivot: float, stop: float) -> float:
    """
    Frozen 0-100 1H_VCP Tripwire Score (weights and thresholds frozen per review protocol).
    Evaluated end-to-end by `research/calibrate_tripwire_score.py`:
      1. Daily Macro Trend (htf_confirmed / 1D > 50 SMA rising):  25 pts (or 10 pts if 4H only)
      2. Relative Strength (sector_rs_pct > 0 / rs_trend == '↗'): 20 pts
      3. Stop Room (risk_pct >= 2.0% -> 20, 1.2-2.0% -> 12):      20 pts
      4. Base Volume Ratio (Tight5/Base20 vdu_ratio > 0.85 -> 15,
         > 0.70 -> 8, <= 0.70 -> 0; higher ratio = non-collapsing
         base volume rather than deep dry-up):                    15 pts
      5. Tested Resistance (failed_breakouts_in_base >=2 -> 20,
         1 -> 12):                                                20 pts
    """
    pts = 0.0

    # 1. Daily Macro Trend (25 pts)
    if bool(getattr(setup, "htf_confirmed", False)) or getattr(setup, "htf_trend", 0) == 1:
        pts += 25.0
    elif bool(getattr(setup, "htf_4h_confirmed", False)):
        pts += 10.0

    # 2. Relative Strength (20 pts)
    sec_rs = getattr(setup, "sector_rs_pct", None)
    rs_trend = getattr(setup, "rs_trend", None)
    if (sec_rs is not None and float(sec_rs) > 0.0) or rs_trend == "↗":
        pts += 20.0
    elif sec_rs is not None and float(sec_rs) >= -1.0:
        pts += 8.0

    # 3. Stop Room — penalizes hair-trigger <=1.2% stops (20 pts)
    risk_pct = ((pivot - stop) / pivot * 100.0) if (pivot > 0 and stop > 0 and stop < pivot) else 0.0
    if risk_pct >= 2.0:
        pts += 20.0
    elif risk_pct >= 1.2:
        pts += 12.0

    # 4. Base Volume Ratio (Tight5/Base20 vdu_ratio; non-collapsing base volume, 15 pts)
    vdu = getattr(setup, "vdu_ratio", None)
    if vdu is not None and float(vdu) > 0.85:
        pts += 15.0
    elif vdu is not None and float(vdu) > 0.70:
        pts += 8.0
    elif vdu is None:
        pts += 8.0

    # 5. Tested Resistance — absorbed overhead supply (20 pts)
    pierced = int(getattr(setup, "failed_breakouts_in_base", 0) or 0)
    if pierced >= 2:
        pts += 20.0
    elif pierced == 1:
        pts += 12.0

    return round(min(100.0, max(0.0, pts)), 1)


def build_armed_candidates(
    setups: Sequence[Any],
    session_date: str,
    max_atr_below_pivot: float = 1.0,
    now_utc: Optional[datetime] = None,
    market: str = "US",
) -> List[ArmedCandidate]:
    """
    Extracts armable long setups from existing 1H scan output for US or NSE:
      - state == CONTRACTION, OR
      - current_price within `max_atr_below_pivot` * ATR below `pivot`.
    Requires positive pivot, positive structural stop (< pivot), and positive ATR.
    """
    now_iso = (now_utc or datetime.now(timezone.utc)).isoformat()
    mkt = str(market or "US").strip().upper()
    armed: List[ArmedCandidate] = []
    seen = set()

    for s in setups:
        sym = str(getattr(s, "symbol", "") or "").strip().upper()
        if not sym or sym in seen:
            continue
        is_nse = sym.endswith(".NS") or sym.endswith(".BO")
        is_crypto = "-USD" in sym
        if mkt == "US" and (is_nse or is_crypto):
            continue
        if mkt == "NSE" and not is_nse:
            continue

        state_obj = getattr(s, "state", None)
        state_val = state_obj.value if hasattr(state_obj, "value") else str(state_obj or "")
        if state_val in ("BUY", "SELL", "FAILED"):
            continue

        raw_bo = getattr(s, "breakout_level", None)
        raw_res = getattr(s, "resistance", None)
        if raw_bo and float(raw_bo) > 0:
            pivot = float(raw_bo)
        elif raw_res and float(raw_res) > 0:
            # Match engine.py breakout buffer (+0.10%) when using raw CONTRACTION resistance
            pivot = round(float(raw_res) * 1.001, 4)
        else:
            pivot = None

        atr = getattr(s, "atr", None)
        curr_px = getattr(s, "current_price", None) or getattr(s, "entry", None)

        if not pivot or pivot <= 0:
            continue

        # Fallback ATR estimate if upstream setup omitted atr on CONTRACTION
        sup_raw = getattr(s, "support", None)
        sup_val = float(sup_raw) if (sup_raw is not None and float(sup_raw) > 0) else None
        if atr is None or float(atr) <= 0:
            if sup_val is not None and sup_val < pivot:
                atr = max((pivot - sup_val) * 0.5, pivot * 0.005)
            else:
                atr = pivot * 0.01
        else:
            atr = float(atr)

        # Match engine.py lines 532-544 stop geometry 1:1:
        # raw_stop = max(structure_stop, pivot - 1.5 * ATR), clamped by min_stop_pct (0.75%) & max_stop_pct
        stop = getattr(s, "stop", None)
        if stop is None or float(stop) <= 0:
            if sup_val is not None:
                structure_stop = sup_val * (1.0 - 0.0025)
                atr_stop = pivot - (1.50 * atr)
                raw_stop = max(structure_stop, atr_stop)
                min_risk_stop = pivot * (1.0 - 0.0075)
                stop = round(min(raw_stop, min_risk_stop), 4)
        else:
            stop = float(stop)

        if not stop or stop <= 0 or stop >= pivot:
            continue

        # Enforce profile max_stop_pct cap (NSE 4.5% / US 5.0%) so deep bases never emit absurd stops
        max_stop_pct = 4.5 if mkt == "NSE" else 5.0
        risk_pct = (pivot - stop) / pivot * 100.0
        if risk_pct > max_stop_pct:
            # Tighten to ATR stop if within cap, else skip overly wide base
            atr_tight = round(min(pivot - 1.50 * atr, pivot * (1.0 - 0.0075)), 4)
            if atr_tight > 0 and ((pivot - atr_tight) / pivot * 100.0) <= max_stop_pct:
                stop = atr_tight
            else:
                continue

        # Only arm setups whose current price is still BELOW pivot (not already broken out)
        if curr_px is not None and float(curr_px) >= pivot:
            continue

        dist_atr = None
        if curr_px is not None and float(curr_px) > 0:
            dist_atr = round((pivot - float(curr_px)) / atr, 4)

        is_contraction = (state_val == "CONTRACTION")
        is_near_pivot = (dist_atr is not None and 0.0 < dist_atr <= max_atr_below_pivot)
        if not (is_contraction or is_near_pivot):
            continue

        # Build compact Multi-TF + Sector context string for Telegram card
        ctx_parts: List[str] = []
        htf_1d = bool(getattr(s, "htf_confirmed", False))
        htf_4h = bool(getattr(s, "htf_4h_confirmed", False))
        if htf_1d and htf_4h:
            ctx_parts.append("⭐⭐ Multi-TF (1D+4H)")
        elif htf_1d:
            ctx_parts.append("⭐ 1D Aligned")
        elif htf_4h:
            ctx_parts.append("⭐ 4H Aligned")
        sec_name = getattr(s, "sector_name", None)
        sec_rs = getattr(s, "sector_rs_pct", None)
        if sec_name:
            if sec_rs is not None:
                arrow = "↗" if float(sec_rs) >= 0 else "↘"
                ctx_parts.append(f"{sec_name} ({float(sec_rs):+.1f}% {arrow})")
            else:
                ctx_parts.append(str(sec_name))
        context_summary = " · ".join(ctx_parts)

        # Compute OOS-calibrated monotonic Tripwire score (fallback to composite_score only if setup is minimal mock)
        has_rich_attrs = any(
            getattr(s, attr, None) is not None
            for attr in ("htf_confirmed", "vdu_ratio", "failed_breakouts_in_base", "sector_rs_pct")
        )
        factors = extract_tripwire_factors(s, pivot=float(pivot), stop=float(stop))
        if has_rich_attrs:
            score = compute_calibrated_tripwire_score(s, pivot=float(pivot), stop=float(stop))
        else:
            score = float(getattr(s, "composite_score", 0) or 0.0)
        armed.append(
            ArmedCandidate(
                symbol=sym,
                session_date=session_date,
                pivot=round(float(pivot), 4),
                structural_stop=round(float(stop), 4),
                atr=round(float(atr), 4),
                score=score,
                time_armed_utc=now_iso,
                direction=1,
                state_at_arm=state_val or "CONTRACTION",
                distance_atr=dist_atr,
                context_summary=context_summary,
                **factors,
            )
        )
        seen.add(sym)

    return armed


class ArmedListStore:
    """Atomic session-scoped JSON store for armed US symbols."""

    def __init__(self, path: str = "data/fast_trigger/armed_list.json") -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def save(self, session_date: str, candidates: Sequence[ArmedCandidate], replace_existing: bool = False) -> None:
        existing = self.load(session_date=session_date)
        prev_by_sym: Dict[str, ArmedCandidate] = {c.symbol: c for c in existing}
        by_sym: Dict[str, ArmedCandidate] = {} if replace_existing else dict(prev_by_sym)
        for c in candidates:
            # Preserve earliest time_armed_utc when symbol remains armed across hourly scans
            if c.symbol in prev_by_sym:
                c.time_armed_utc = prev_by_sym[c.symbol].time_armed_utc
            by_sym[c.symbol] = c

        payload = {
            "session_date": session_date,
            "updated_at_utc": datetime.now(timezone.utc).isoformat(),
            "candidates": [asdict(c) for c in by_sym.values()],
        }
        tmp = str(self.path) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)
        os.replace(tmp, self.path)

    def load(self, session_date: Optional[str] = None) -> List[ArmedCandidate]:
        if not self.path.is_file():
            return []
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return []
        if session_date and data.get("session_date") != session_date:
            return []
        out: List[ArmedCandidate] = []
        for item in data.get("candidates", []):
            try:
                out.append(ArmedCandidate(**item))
            except Exception:
                continue
        return out

    def clear_session(self) -> None:
        """Clears the armed list cleanly at US session end."""
        payload = {
            "session_date": None,
            "updated_at_utc": datetime.now(timezone.utc).isoformat(),
            "candidates": [],
        }
        tmp = str(self.path) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)
        os.replace(tmp, self.path)
