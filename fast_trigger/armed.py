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
from typing import Any, Dict, List, Optional, Sequence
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
        # Preserve exact structural stop from scanner (support * (1 - 0.0025) if stop unset on CONTRACTION)
        stop = getattr(s, "stop", None)
        if (stop is None or stop <= 0) and getattr(s, "support", None):
            sup = float(getattr(s, "support"))
            if sup > 0:
                stop = round(sup * 0.9975, 4)

        if not pivot or pivot <= 0 or not stop or stop <= 0 or stop >= pivot:
            continue

        # Fallback ATR estimate if upstream setup omitted atr on CONTRACTION
        if atr is None or float(atr) <= 0:
            atr = max((pivot - float(stop)) * 0.5, pivot * 0.005)
        else:
            atr = float(atr)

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
