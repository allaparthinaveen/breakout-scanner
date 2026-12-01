"""Verification tests for frozen registry files and PREREG_OPTIONS.md (P3.1)."""

from __future__ import annotations

import json
from pathlib import Path

from options.core.ledger import load_frozen_registry

REGISTRY_DIR = Path(__file__).resolve().parents[1] / "registry"
PREREG_PATH = Path(__file__).resolve().parents[1] / "docs" / "PREREG_OPTIONS.md"
PREREG_V2_PATH = Path(__file__).resolve().parents[1] / "docs" / "PREREG_OPTIONS_V2.md"

EXPECTED_V1_EXPERIMENTS = {
    "H0-US-v1",
    "H0-NSE-v1",
    "H1a-US-v1",
    "H1a-NSE-v1",
    "H1b-US-v1",
    "H2-US-v1",
    "H3-US-v1",
}

EXPECTED_V2_EXPERIMENTS = {
    "H0-US-v2",
    "H1a-US-v2",
    "H1b-US-v2",
}

EXPECTED_EXPERIMENTS = EXPECTED_V1_EXPERIMENTS | EXPECTED_V2_EXPERIMENTS

EXPECTED_GRADUATION_TESTS = {
    "H1a-US-v1",
    "H1a-NSE-v1",
    "H1b-US-v1",
    "H2-US-v1",
}


def test_all_frozen_registry_files_exist_and_verify_sha256() -> None:
    json_files = sorted(REGISTRY_DIR.glob("*.json"))
    found_ids = set()
    grad_ids = set()

    for path in json_files:
        if path.name == "SIGNATURE.json":
            continue
        reg = load_frozen_registry(path)
        found_ids.add(reg.experiment_id)
        raw = json.loads(path.read_text(encoding="utf-8"))
        if raw.get("graduation_test") is True:
            grad_ids.add(reg.experiment_id)

        # Safety invariants across strategy registries
        params = reg.parameters
        if "allow_0dte" in params:
            assert params["allow_0dte"] is False
        if reg.strategy_id in {"H1a", "H1b"}:
            assert params["implied_to_realized_max_ratio"] == 0.80
            assert params["min_calendar_days_after_event"] == 5
            assert params["min_filtered_events"] == 100
        if reg.strategy_id == "H1a":
            assert params["holds_event"] is True
        if reg.strategy_id == "H1b":
            assert params["holds_event"] is False
            assert params["entry_lead_trading_days"] == 5
        if reg.strategy_id == "H2":
            assert params["iv30_to_rv20_max_ratio"] == 0.90
            assert params["iv_percentile_max"] == 20.0
            assert params["hold_trading_days"] == 10
            assert params["reject_on_missing_iv"] is True
        if raw.get("market") == "NSE":
            assert params["monthly_series_only"] is True
            assert params["require_verified_nse_cost_schedule"] is True

    assert found_ids == EXPECTED_EXPERIMENTS
    assert grad_ids == EXPECTED_GRADUATION_TESTS


def test_prereg_doc_references_every_frozen_hash_and_indicative_limitation() -> None:
    text_v1 = PREREG_PATH.read_text(encoding="utf-8")
    assert "INDICATIVE DATA LIMITATION" in text_v1
    assert "INSUFFICIENT_DATA" in text_v1
    assert "PROVISIONAL" in text_v1
    assert "QUALIFIED" in text_v1
    assert "PENDING USER CONFIRMATION" in text_v1
    assert "SIGNATURE.json" in text_v1

    text_v2 = PREREG_V2_PATH.read_text(encoding="utf-8")
    assert "PENDING USER SIGNATURE" in text_v2
    assert "SIGNATURE.json" in text_v2

    for path in sorted(REGISTRY_DIR.glob("*.json")):
        if path.name == "SIGNATURE.json":
            continue
        reg = load_frozen_registry(path)
        if reg.experiment_id in EXPECTED_V1_EXPERIMENTS:
            assert reg.experiment_id in text_v1
            assert reg.sha256 in text_v1
        if reg.experiment_id in EXPECTED_V2_EXPERIMENTS:
            assert reg.experiment_id in text_v2
            assert reg.sha256 in text_v2
