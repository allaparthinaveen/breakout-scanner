"""
Fast-Trigger Shadow Module (Workstream B — US Only, Log-Only, Default OFF).
Zero impact on existing scanner, scheduler, signal logic, or Telegram output.
"""

from .armed import ArmedCandidate, ArmedListStore, build_armed_candidates
from .config import FastTriggerConfig
from .outcomes import evaluate_trigger_outcome, fill_outcomes_store
from .poller import FastTriggerPoller, drop_forming_candle, is_in_hourly_scan_blackout
from .report import build_paired_comparison, format_comparison_markdown
from .triggers import TriggerEvent, TriggerLogStore, compute_tod_rvol, evaluate_variants_for_candidate

__all__ = [
    "FastTriggerConfig",
    "ArmedCandidate",
    "ArmedListStore",
    "build_armed_candidates",
    "FastTriggerPoller",
    "drop_forming_candle",
    "is_in_hourly_scan_blackout",
    "TriggerEvent",
    "TriggerLogStore",
    "compute_tod_rvol",
    "evaluate_variants_for_candidate",
    "evaluate_trigger_outcome",
    "fill_outcomes_store",
    "build_paired_comparison",
    "format_comparison_markdown",
]
