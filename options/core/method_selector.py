"""Pre-written implied-move method selector (P2.3-PREP).

Pure function implementing the P2.3 selection rule BEFORE seeing live P2.2 results:
- Return ``"A"`` (``iv_event_extraction``) iff IV is present and sane
  (``0 < iv < 3.0``, i.e. positive and under 300%) on BOTH a pre-event and a
  post-event expiry for at least 95% of ATM contracts in the 40-name P2.2 probe.
- Return ``"B"`` (``horizon_matched_price``) otherwise when valid P2.2 probe data exists.
- Return ``"UNDECIDED"`` (NEVER a default) when input is missing, incomplete, or BLOCKED.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

METHOD_A_MIN_SANE_SHARE: float = 0.95
MAX_SANE_IV: float = 3.0  # 300% annualized IV in decimal


@dataclass(frozen=True)
class MethodSelectionResult:
    """Output of the pre-written Method A vs Method B selector."""

    decision: str  # "A", "B", or "UNDECIDED"
    method_name: str | None  # "iv_event_extraction", "horizon_matched_price", or None
    reason: str
    evidence: dict[str, Any]


def _is_sane_iv(val: Any) -> bool:
    if val is None or isinstance(val, bool):
        return False
    try:
        f = float(val)
    except (TypeError, ValueError):
        return False
    return math.isfinite(f) and 0.0 < f < MAX_SANE_IV


def select_implied_move_method(
    feed_quality_summary: Mapping[str, Any] | None,
    *,
    threshold: float = METHOD_A_MIN_SANE_SHARE,
) -> MethodSelectionResult:
    """Apply the pre-written P2.3 selection rule to a P2.2 40-name feed-quality summary."""
    if feed_quality_summary is None or not isinstance(feed_quality_summary, Mapping):
        return MethodSelectionResult(
            decision="UNDECIDED",
            method_name=None,
            reason="Missing P2.2 feed-quality summary; cannot select Method A or B",
            evidence={"status": "MISSING"},
        )

    status = str(feed_quality_summary.get("status", "")).strip().upper()
    if status in {"BLOCKED", "NOT_RUN", "PENDING", ""}:
        return MethodSelectionResult(
            decision="UNDECIDED",
            method_name=None,
            reason=f"P2.2 feed-quality summary status is {status or 'UNSET'}; waiting for live probe",
            evidence={"status": status or "UNSET"},
        )

    total: int | None = None
    sane_both: int | None = None

    atm_pairs = feed_quality_summary.get("atm_pairs")
    if isinstance(atm_pairs, Sequence) and not isinstance(atm_pairs, (str, bytes)):
        total = len(atm_pairs)
        sane_both = sum(
            1
            for row in atm_pairs
            if isinstance(row, Mapping)
            and _is_sane_iv(row.get("iv_pre"))
            and _is_sane_iv(row.get("iv_post"))
        )
    elif (
        "atm_contracts_total" in feed_quality_summary
        and "pre_and_post_sane_iv_count" in feed_quality_summary
    ):
        raw_total = feed_quality_summary.get("atm_contracts_total")
        raw_sane = feed_quality_summary.get("pre_and_post_sane_iv_count")
        if isinstance(raw_total, int) and isinstance(raw_sane, int):
            total = raw_total
            sane_both = raw_sane

    if total is None or sane_both is None or total <= 0 or sane_both < 0 or sane_both > total:
        return MethodSelectionResult(
            decision="UNDECIDED",
            method_name=None,
            reason="Incomplete or invalid ATM pre/post IV counts in P2.2 feed-quality summary",
            evidence={
                "status": status,
                "atm_contracts_total": total,
                "pre_and_post_sane_iv_count": sane_both,
            },
        )

    share = sane_both / total
    evidence = {
        "status": status,
        "atm_contracts_total": total,
        "pre_and_post_sane_iv_count": sane_both,
        "pre_and_post_sane_iv_share": share,
        "threshold_required": threshold,
    }

    if share >= threshold:
        return MethodSelectionResult(
            decision="A",
            method_name="iv_event_extraction",
            reason=(
                f"Pre+post sane IV share {share * 100.0:.2f}% "
                f"({sane_both}/{total}) >= {threshold * 100.0:.1f}%"
            ),
            evidence=evidence,
        )

    return MethodSelectionResult(
        decision="B",
        method_name="horizon_matched_price",
        reason=(
            f"Pre+post sane IV share {share * 100.0:.2f}% "
            f"({sane_both}/{total}) < {threshold * 100.0:.1f}%"
        ),
        evidence=evidence,
    )
