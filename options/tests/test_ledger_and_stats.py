"""Fixture tests for ledger.py and stats.py (Section 6)."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from options.core.data_quality import RejectionReason
from options.core.ledger import (
    DuplicateSignalError,
    LedgerIntegrityError,
    LedgerRow,
    MixedVersionReportError,
    OptionsLedger,
    RegistryIntegrityError,
    compute_registry_sha256,
    load_frozen_registry,
)
from options.core.stats import (
    INDICATIVE_LIMITATION_NOTE,
    TradeObservation,
    bootstrap_mean_ci,
    compare_matched_control,
    evaluate_qualification,
)
from options.core.types import DataQualityStatus, FillScenario, QualificationLevel

UTC = timezone.utc


def _sample_ledger_row(
    signal_id: str = "sig-001",
    *,
    experiment_id: str = "H1a-US-v1",
    strategy_version: str = "1.0",
    config_hash: str = "abc123",
) -> LedgerRow:
    return LedgerRow(
        signal_id=signal_id,
        experiment_id=experiment_id,
        strategy_id="H1a",
        strategy_version=strategy_version,
        config_hash=config_hash,
        market="US",
        underlying="XYZ",
        contracts=[
            {"symbol": "XYZ260515C00140000", "right": "C", "strike": 140.0},
            {"symbol": "XYZ260515P00140000", "right": "P", "strike": 140.0},
        ],
        data_feed="indicative",
        data_quality_status="INDICATIVE",
        quote_timestamps=["2026-05-05T19:54:40+00:00", "2026-05-05T19:54:45+00:00"],
        entry_assumption="T-0 15:55 ET AMC",
        exit_assumption="T+1 09:45 ET",
        scenario_fills={"FULL": {"r_return": 0.45}},
        simulated_costs={"total_cost": 2.84, "currency": "USD"},
        rejection_reason=None,
        created_ts="2026-05-05T19:55:00+00:00",
    )


def test_ledger_write_once_db_triggers_and_idempotency(tmp_path: Path) -> None:
    db_path = tmp_path / "ledger_us.sqlite"
    row = _sample_ledger_row("sig-001")

    with OptionsLedger(db_path) as ledger:
        ledger.record(row)
        fetched = ledger.fetch_by_signal_id("sig-001")
        assert fetched == row

        # Duplicate insert rejected
        with pytest.raises(DuplicateSignalError):
            ledger.record(row)

        # Idempotent replay returns False without duplicating
        assert ledger.record_idempotent(row) is False
        assert ledger.record_idempotent(_sample_ledger_row("sig-002")) is True

        # Idempotent conflict on config_hash raises RegistryIntegrityError
        with pytest.raises(RegistryIntegrityError):
            ledger.record_idempotent(_sample_ledger_row("sig-003", config_hash="tampered"))

        # Conflicting signal_id under different experiment_id raises LedgerIntegrityError
        with pytest.raises(LedgerIntegrityError):
            ledger.record_idempotent(
                _sample_ledger_row("sig-001", experiment_id="H1a-US-v2", config_hash="other")
            )

    # Raw SQL UPDATE and DELETE blocked by SQLite write-once triggers
    conn = sqlite3.connect(str(db_path))
    try:
        with pytest.raises(sqlite3.IntegrityError, match="write-once"):
            conn.execute("UPDATE ledger_rows SET underlying = 'HACK' WHERE signal_id = 'sig-001'")
        with pytest.raises(sqlite3.IntegrityError, match="write-once"):
            conn.execute("DELETE FROM ledger_rows WHERE signal_id = 'sig-001'")
    finally:
        conn.close()


def test_frozen_registry_sha256_validation_and_ledger_hash_guard(tmp_path: Path) -> None:
    payload = {
        "experiment_id": "H1a-US-v1",
        "strategy_id": "H1a",
        "strategy_version": "1.0",
        "parameters": {"implied_to_realized_max": 0.8, "min_days_after_event": 5},
    }
    payload["sha256"] = compute_registry_sha256(payload)
    reg_file = tmp_path / "H1a-US-v1.json"
    reg_file.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    loaded = load_frozen_registry(reg_file)
    assert loaded.experiment_id == "H1a-US-v1"
    assert loaded.sha256 == payload["sha256"]

    # Tampering any parameter invalidates hash
    tampered = dict(payload)
    tampered["parameters"] = {"implied_to_realized_max": 0.9, "min_days_after_event": 5}
    bad_file = tmp_path / "tampered.json"
    bad_file.write_text(json.dumps(tampered), encoding="utf-8")
    with pytest.raises(RegistryIntegrityError, match="hash mismatch"):
        load_frozen_registry(bad_file)

    # Ledger refuses startup if runner hash mismatches existing rows
    with OptionsLedger(tmp_path / "ledger_us.sqlite") as ledger:
        ledger.record(_sample_ledger_row("sig-1", experiment_id="H1a-US-v1", config_hash=loaded.sha256))
        ledger.verify_experiment_hash("H1a-US-v1", loaded.sha256)
        with pytest.raises(RegistryIntegrityError, match="hash mismatch"):
            ledger.verify_experiment_hash("H1a-US-v1", "different-hash")


def _make_obs(
    n: int,
    *,
    mid: float,
    p75: float,
    full: float,
    stress: float,
    quality: DataQualityStatus = DataQualityStatus.VERIFIED,
    strategy_version: str = "1.0",
) -> list[TradeObservation]:
    base_ts = datetime(2026, 1, 10, 15, 55, tzinfo=UTC)
    obs: list[TradeObservation] = []
    for i in range(n):
        jitter = 0.05 if i % 2 == 0 else -0.05
        obs.append(
            TradeObservation(
                signal_id=f"s-{i}",
                strategy_id="H1a",
                strategy_version=strategy_version,
                quality_status=quality,
                scenario_returns={
                    FillScenario.MID: mid + jitter,
                    FillScenario.P75: p75 + jitter,
                    FillScenario.FULL: full + jitter,
                    FillScenario.STRESS2X: stress + jitter,
                },
                timestamp=base_ts + timedelta(days=i),
            )
        )
    return obs


def test_qualification_rejects_positive_only_at_mid_or_p75() -> None:
    obs = _make_obs(120, mid=0.06, p75=0.02, full=-0.02, stress=-0.08, quality=DataQualityStatus.VERIFIED)
    report = evaluate_qualification(obs, min_events=100, n_resamples=500, seed=7)

    assert report.level == QualificationLevel.REJECTED
    assert "positive_only_at_mid_or_p75" in report.reasons
    assert "full_expectancy_not_positive" in report.reasons

    # Positive only at MID/P75 is REJECTED even when n < min_events
    small_mid_only = _make_obs(10, mid=0.05, p75=0.01, full=-0.03, stress=-0.09, quality=DataQualityStatus.VERIFIED)
    small_rep = evaluate_qualification(small_mid_only, min_events=100, n_resamples=200, seed=7)
    assert small_rep.level == QualificationLevel.REJECTED
    assert "positive_only_at_mid_or_p75" in small_rep.reasons


def test_qualification_returns_insufficient_data_when_below_min_events() -> None:
    # Zero events -> INSUFFICIENT_DATA (never REJECTED)
    empty_rep = evaluate_qualification([], min_events=100, n_resamples=200, seed=7)
    assert empty_rep.level == QualificationLevel.INSUFFICIENT_DATA

    # n < min_events with positive FULL -> INSUFFICIENT_DATA
    small_pos = _make_obs(20, mid=0.20, p75=0.16, full=0.12, stress=0.06, quality=DataQualityStatus.INDICATIVE)
    pos_rep = evaluate_qualification(small_pos, min_events=100, n_resamples=200, seed=7)
    assert pos_rep.level == QualificationLevel.INSUFFICIENT_DATA

    # n < min_events with negative everywhere -> INSUFFICIENT_DATA (not MID/P75-only)
    small_neg = _make_obs(20, mid=-0.02, p75=-0.04, full=-0.06, stress=-0.10, quality=DataQualityStatus.VERIFIED)
    neg_rep = evaluate_qualification(small_neg, min_events=100, n_resamples=200, seed=7)
    assert neg_rep.level == QualificationLevel.INSUFFICIENT_DATA


def test_qualification_caps_indicative_at_provisional_and_qualifies_verified() -> None:
    ind_obs = _make_obs(110, mid=0.22, p75=0.18, full=0.14, stress=0.08, quality=DataQualityStatus.INDICATIVE)
    # Add degraded and rejected observations to verify separation and rejection rate
    degraded = _make_obs(3, mid=0.5, p75=0.4, full=0.3, stress=0.2, quality=DataQualityStatus.DEGRADED)
    report_ind = evaluate_qualification(
        ind_obs + degraded,
        extra_rejected_reasons=[RejectionReason.STALE_QUOTE, RejectionReason.MISSING_IV],
        min_events=100,
        n_resamples=500,
        seed=7,
    )
    assert report_ind.level == QualificationLevel.PROVISIONAL
    assert report_ind.data_quality_limitation == INDICATIVE_LIMITATION_NOTE
    assert report_ind.primary_metrics.sample_size == 110  # DEGRADED excluded from primary stats
    assert report_ind.primary_metrics.degraded_count == 3
    assert report_ind.degraded_metrics is not None and report_ind.degraded_metrics.sample_size == 3
    assert report_ind.primary_metrics.rejected_counts_by_reason == {"missing_iv": 1, "stale_quote": 1}
    assert report_ind.primary_metrics.rejection_rate == pytest.approx(2 / 115)

    ver_obs = _make_obs(110, mid=0.22, p75=0.18, full=0.14, stress=0.08, quality=DataQualityStatus.VERIFIED)
    report_ver = evaluate_qualification(ver_obs, min_events=100, n_resamples=500, seed=7)
    assert report_ver.level == QualificationLevel.QUALIFIED
    assert report_ver.data_quality_limitation is None
    assert report_ver.primary_metrics.max_drawdown is not None
    assert report_ver.primary_metrics.tail_loss_p05 is not None
    assert report_ver.primary_metrics.trade_frequency_per_month is not None


def test_mixed_strategy_versions_raise_error() -> None:
    v1 = _make_obs(5, mid=0.1, p75=0.1, full=0.1, stress=0.05, strategy_version="1.0")
    v2 = _make_obs(5, mid=0.1, p75=0.1, full=0.1, stress=0.05, strategy_version="2.0")
    with pytest.raises(MixedVersionReportError):
        evaluate_qualification(v1 + v2, min_events=5)


def test_bootstrap_determinism_and_matched_control() -> None:
    values = [0.20, -0.10, 0.35, 0.05, 0.15, -0.05, 0.25, 0.10]
    ci1 = bootstrap_mean_ci(values, confidence=0.90, one_sided_lower=True, n_resamples=1000, seed=99)
    ci2 = bootstrap_mean_ci(values, confidence=0.90, one_sided_lower=True, n_resamples=1000, seed=99)
    assert ci1 == ci2
    assert ci1.upper is None
    assert ci1.lower is not None and ci1.lower < ci1.mean  # type: ignore[operator]

    comp = compare_matched_control(
        filtered_returns=[0.20, 0.18, 0.25, 0.15, 0.22, 0.19],
        control_returns=[-0.02, 0.01, -0.04, 0.02, -0.01, 0.00],
        n_resamples=500,
        seed=42,
    )
    assert comp.mean_diff is not None and comp.mean_diff > 0.15
    assert comp.diff_bootstrap_ci.lower is not None and comp.diff_bootstrap_ci.lower > 0.10
