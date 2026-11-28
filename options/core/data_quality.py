"""Data quality classification and missing-data rejection rules (Section 5).

Rules:
- VERIFIED: OPRA feed or user cross-checked broker quote.
- INDICATIVE: Alpaca Basic indicative feed (directional evidence only).
- DEGRADED: timestamp or size missing, or quote age between 1x and 5x staleness limit.
- REJECTED: unusable; counted by reason so missing data cannot hide behind results.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Sequence

from options.core.types import (
    ChainSnapshot,
    Contract,
    DataFeed,
    DataQualityStatus,
    EarningsEvent,
    EarningsTiming,
    Quote,
)


class RejectionReason(str, Enum):
    MISSING_IV = "missing_iv"
    MISSING_BID_OR_ASK = "missing_bid_or_ask"
    CROSSED_OR_LOCKED_QUOTE = "crossed_or_locked_quote"
    NON_POSITIVE_BID = "non_positive_bid"
    MISSING_GREEKS = "missing_greeks"
    STALE_QUOTE = "stale_quote"
    MISSING_EARNINGS_DATE_OR_TIMING = "missing_earnings_date_or_timing"
    MISSING_MULTIPLIER = "missing_multiplier"
    INCOMPLETE_OPTION_CHAIN = "incomplete_option_chain"
    MISSING_LEG = "missing_leg"
    INSUFFICIENT_DISPLAYED_SIZE = "insufficient_displayed_size"
    SPREAD_EXCEEDS_COST_GATE = "spread_exceeds_cost_gate"
    UNVERIFIED_COST_SCHEDULE = "unverified_cost_schedule"


_STATUS_SEVERITY: dict[DataQualityStatus, int] = {
    DataQualityStatus.VERIFIED: 0,
    DataQualityStatus.INDICATIVE: 1,
    DataQualityStatus.DEGRADED: 2,
    DataQualityStatus.REJECTED: 3,
}


@dataclass(frozen=True)
class QualityAssessment:
    """Outcome of a data-quality or missing-data rule check."""

    status: DataQualityStatus
    reasons: tuple[RejectionReason, ...] = ()
    notes: tuple[str, ...] = ()

    @property
    def is_usable_for_stats(self) -> bool:
        return self.status in {DataQualityStatus.VERIFIED, DataQualityStatus.INDICATIVE}

    @property
    def is_degraded(self) -> bool:
        return self.status == DataQualityStatus.DEGRADED

    @property
    def is_rejected(self) -> bool:
        return self.status == DataQualityStatus.REJECTED


def base_status_for_feed(feed: DataFeed) -> DataQualityStatus:
    if feed in {DataFeed.OPRA, DataFeed.BROKER_VERIFIED}:
        return DataQualityStatus.VERIFIED
    if feed == DataFeed.INDICATIVE:
        return DataQualityStatus.INDICATIVE
    return DataQualityStatus.DEGRADED


def combine_quality_statuses(
    statuses: Sequence[DataQualityStatus],
) -> DataQualityStatus:
    """Return the strictest (worst) DataQualityStatus across inputs."""
    if not statuses:
        return DataQualityStatus.REJECTED
    return max(statuses, key=lambda s: _STATUS_SEVERITY[s])


def check_contract_multiplier(contract: Contract) -> QualityAssessment:
    """Missing contract multiplier -> Reject trade."""
    if contract.multiplier is None or contract.multiplier <= 0:
        return QualityAssessment(
            status=DataQualityStatus.REJECTED,
            reasons=(RejectionReason.MISSING_MULTIPLIER,),
            notes=(f"Invalid or missing multiplier for {contract.symbol}",),
        )
    return QualityAssessment(status=DataQualityStatus.VERIFIED)


def check_executable_quote(quote: Quote) -> QualityAssessment:
    """Missing bid/ask, bid <= 0, ask <= bid, or missing multiplier -> Reject trade."""
    reasons: list[RejectionReason] = []
    notes: list[str] = []

    if quote.contract.multiplier is None or quote.contract.multiplier <= 0:
        reasons.append(RejectionReason.MISSING_MULTIPLIER)
        notes.append(f"Missing multiplier for {quote.contract.symbol}")

    if quote.bid is None or quote.ask is None:
        reasons.append(RejectionReason.MISSING_BID_OR_ASK)
        notes.append(f"Missing bid or ask for {quote.contract.symbol}")
    else:
        if quote.bid <= 0.0:
            reasons.append(RejectionReason.NON_POSITIVE_BID)
            notes.append(f"Non-positive bid ({quote.bid}) for {quote.contract.symbol}")
        if quote.ask <= quote.bid:
            reasons.append(RejectionReason.CROSSED_OR_LOCKED_QUOTE)
            notes.append(
                f"Crossed/locked quote (bid={quote.bid}, ask={quote.ask}) for {quote.contract.symbol}"
            )

    if reasons:
        return QualityAssessment(
            status=DataQualityStatus.REJECTED,
            reasons=tuple(reasons),
            notes=tuple(notes),
        )
    return QualityAssessment(status=base_status_for_feed(quote.feed))


def check_iv_available(quote: Quote) -> QualityAssessment:
    """Missing IV -> No IV-dependent signal (e.g., H2)."""
    if quote.iv is None or quote.iv <= 0.0:
        return QualityAssessment(
            status=DataQualityStatus.REJECTED,
            reasons=(RejectionReason.MISSING_IV,),
            notes=(f"Missing or non-positive IV for {quote.contract.symbol}",),
        )
    return QualityAssessment(status=base_status_for_feed(quote.feed))


def check_greeks_available(
    quote: Quote,
    *,
    required: tuple[str, ...] = ("delta", "gamma", "theta", "vega"),
) -> QualityAssessment:
    """Missing Greeks -> No Greek-dependent signal."""
    if quote.greeks is None:
        return QualityAssessment(
            status=DataQualityStatus.REJECTED,
            reasons=(RejectionReason.MISSING_GREEKS,),
            notes=(f"Missing Greeks object for {quote.contract.symbol}",),
        )
    missing = [name for name in required if getattr(quote.greeks, name, None) is None]
    if missing:
        return QualityAssessment(
            status=DataQualityStatus.REJECTED,
            reasons=(RejectionReason.MISSING_GREEKS,),
            notes=(
                f"Missing Greek(s) {', '.join(missing)} for {quote.contract.symbol}",
            ),
        )
    return QualityAssessment(status=base_status_for_feed(quote.feed))


def check_snapshot_freshness(
    quote: Quote,
    *,
    as_of: datetime,
    staleness_limit_sec: float = 60.0,
) -> QualityAssessment:
    """Stale quote -> Reject snapshot; missing timestamp -> DEGRADED."""
    if quote.quote_ts is None:
        return QualityAssessment(
            status=DataQualityStatus.DEGRADED,
            notes=(f"Missing quote timestamp for {quote.contract.symbol}",),
        )
    age_sec = (as_of - quote.quote_ts).total_seconds()
    if age_sec < 0.0:
        return QualityAssessment(
            status=DataQualityStatus.REJECTED,
            reasons=(RejectionReason.STALE_QUOTE,),
            notes=(f"Future quote timestamp ({age_sec:.1f}s) for {quote.contract.symbol}",),
        )
    if age_sec > staleness_limit_sec:
        return QualityAssessment(
            status=DataQualityStatus.REJECTED,
            reasons=(RejectionReason.STALE_QUOTE,),
            notes=(
                f"Quote age {age_sec:.1f}s exceeds limit {staleness_limit_sec:.1f}s for {quote.contract.symbol}",
            ),
        )
    return QualityAssessment(status=base_status_for_feed(quote.feed))


def check_earnings_event(event: EarningsEvent | None) -> QualityAssessment:
    """Missing earnings date or unknown BMO/AMC timing -> Reject H1a and H1b."""
    if event is None or event.earnings_date is None or event.timing == EarningsTiming.UNKNOWN:
        return QualityAssessment(
            status=DataQualityStatus.REJECTED,
            reasons=(RejectionReason.MISSING_EARNINGS_DATE_OR_TIMING,),
            notes=("Missing earnings date or unknown BMO/AMC timing",),
        )
    return QualityAssessment(status=DataQualityStatus.VERIFIED)


def check_chain_complete(snapshot: ChainSnapshot) -> QualityAssessment:
    """Incomplete option chain -> Reject contract selection."""
    if not snapshot.is_complete or not snapshot.quotes:
        return QualityAssessment(
            status=DataQualityStatus.REJECTED,
            reasons=(RejectionReason.INCOMPLETE_OPTION_CHAIN,),
            notes=(f"Incomplete option chain for {snapshot.underlying}",),
        )
    return QualityAssessment(status=base_status_for_feed(snapshot.feed))


def classify_quote_quality(
    quote: Quote,
    *,
    as_of: datetime,
    staleness_limit_sec: float = 60.0,
) -> QualityAssessment:
    """Classify a quote snapshot into VERIFIED, INDICATIVE, DEGRADED, or REJECTED.

    Per Section 5:
    - Missing bid/ask, bid <= 0, ask <= bid, missing multiplier, or age > 5x limit -> REJECTED.
    - Missing timestamp, missing size, or age in (limit, 5x limit] -> DEGRADED.
    - Otherwise VERIFIED (OPRA/broker verified) or INDICATIVE (Alpaca indicative).
    """
    exec_check = check_executable_quote(quote)
    if exec_check.is_rejected:
        return exec_check

    degraded_notes: list[str] = []

    if quote.quote_ts is None:
        degraded_notes.append(f"Missing quote timestamp for {quote.contract.symbol}")
    else:
        age_sec = (as_of - quote.quote_ts).total_seconds()
        if age_sec < 0.0:
            return QualityAssessment(
                status=DataQualityStatus.REJECTED,
                reasons=(RejectionReason.STALE_QUOTE,),
                notes=(f"Future quote timestamp ({age_sec:.1f}s) for {quote.contract.symbol}",),
            )
        if age_sec > 5.0 * staleness_limit_sec:
            return QualityAssessment(
                status=DataQualityStatus.REJECTED,
                reasons=(RejectionReason.STALE_QUOTE,),
                notes=(
                    f"Quote age {age_sec:.1f}s exceeds 5x staleness limit ({5.0 * staleness_limit_sec:.1f}s)",
                ),
            )
        if age_sec > staleness_limit_sec:
            degraded_notes.append(
                f"Quote age {age_sec:.1f}s exceeds limit {staleness_limit_sec:.1f}s (within 5x)"
            )

    if quote.bid_size is None or quote.ask_size is None:
        degraded_notes.append(f"Missing displayed size for {quote.contract.symbol}")

    if degraded_notes:
        return QualityAssessment(
            status=DataQualityStatus.DEGRADED,
            notes=tuple(degraded_notes),
        )

    return QualityAssessment(status=base_status_for_feed(quote.feed))


class RejectionTracker:
    """Tracks rejection counts by reason and overall rejection rate."""

    def __init__(self) -> None:
        self._accepted: int = 0
        self._rejected: int = 0
        self._counts: Counter[RejectionReason] = Counter()

    def record_accepted(self) -> None:
        self._accepted += 1

    def record_rejected(self, reasons: Sequence[RejectionReason]) -> None:
        self._rejected += 1
        for reason in reasons:
            self._counts[reason] += 1

    @property
    def accepted_count(self) -> int:
        return self._accepted

    @property
    def rejected_count(self) -> int:
        return self._rejected

    @property
    def total_count(self) -> int:
        return self._accepted + self._rejected

    @property
    def rejection_rate(self) -> float:
        if self.total_count == 0:
            return 0.0
        return self._rejected / self.total_count

    def counts_by_reason(self) -> dict[str, int]:
        return {reason.value: count for reason, count in sorted(self._counts.items(), key=lambda kv: kv[0].value)}
