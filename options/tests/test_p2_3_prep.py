"""Zero-network fixture tests for P2.3-PREP: implied_move, method_selector, burn-in, docs."""

from __future__ import annotations

import hashlib
import inspect
import json
import math
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from options.core.implied_move import (
    ImpliedMoveRejection,
    compute_horizon_matched_realized_moves,
    compute_method_a_iv_event_extraction,
    compute_method_b_horizon_matched_price,
    should_fire_implied_move,
)
from options.core.ledger import load_frozen_registry
from options.core.method_selector import select_implied_move_method
from options.core.stats import TradeObservation, evaluate_qualification
from options.core.types import (
    DataQualityStatus,
    EarningsEvent,
    EarningsTiming,
    FillScenario,
    Market,
    QualificationLevel,
)

UTC = timezone.utc
DOCS_DIR = Path(__file__).resolve().parents[1] / "docs"
REGISTRY_DIR = Path(__file__).resolve().parents[1] / "registry"


# --- 1. Method A (iv_event_extraction) hand-computed & rejection paths ---


def test_method_a_hand_computed_example_and_fire_rule() -> None:
    # IV_post=0.60, T_post=10/252, IV_base=0.30
    # event_var = 0.36*(10/252) - 0.09*(9/252) = 2.79/252
    expected_var = 2.79 / 252.0
    expected_move = math.sqrt(expected_var) * math.sqrt(2.0 / math.pi)

    res_fire = compute_method_a_iv_event_extraction(
        iv_post=0.60,
        t_post_years=10.0 / 252.0,
        iv_base=0.30,
        has_pre_event_expiry=True,
        comparator=0.12,  # 0.8 * 0.12 = 0.096 >= ~0.08395 -> FIRE
        max_ratio=0.80,
    )
    assert res_fire.accepted is True
    assert res_fire.event_variance == pytest.approx(expected_var)
    assert res_fire.implied_move == pytest.approx(expected_move)
    assert res_fire.should_fire is True

    res_no_fire = compute_method_a_iv_event_extraction(
        iv_post=0.60,
        t_post_years=10.0 / 252.0,
        iv_base=0.30,
        has_pre_event_expiry=True,
        comparator=0.10,  # 0.8 * 0.10 = 0.080 < ~0.08395 -> NO FIRE
        max_ratio=0.80,
    )
    assert res_no_fire.accepted is True
    assert res_no_fire.should_fire is False


def test_method_a_all_rejection_paths_never_clamp_negative_variance() -> None:
    # 1. No pre-event expiry
    r1 = compute_method_a_iv_event_extraction(
        iv_post=0.60,
        t_post_years=10.0 / 252.0,
        iv_base=0.30,
        has_pre_event_expiry=False,
        comparator=0.10,
        max_ratio=0.80,
    )
    assert not r1.accepted and r1.rejection_reason == ImpliedMoveRejection.MISSING_PRE_EVENT_EXPIRY

    # 2. Missing or non-positive IV
    for bad_iv in (None, 0.0, -0.25):
        r2 = compute_method_a_iv_event_extraction(
            iv_post=bad_iv,
            t_post_years=10.0 / 252.0,
            iv_base=0.30,
            has_pre_event_expiry=True,
            comparator=0.10,
            max_ratio=0.80,
        )
        assert not r2.accepted and r2.rejection_reason == ImpliedMoveRejection.MISSING_OR_INVALID_IV

    # 3. IV >= 300% (3.0)
    r3 = compute_method_a_iv_event_extraction(
        iv_post=3.20,
        t_post_years=10.0 / 252.0,
        iv_base=0.30,
        has_pre_event_expiry=True,
        comparator=0.10,
        max_ratio=0.80,
    )
    assert not r3.accepted and r3.rejection_reason == ImpliedMoveRejection.IV_EXCEEDS_300PCT

    # 4. Negative event_var -> REJECT (never silently clamped to 0)
    r4 = compute_method_a_iv_event_extraction(
        iv_post=0.20,
        t_post_years=10.0 / 252.0,
        iv_base=0.50,
        has_pre_event_expiry=True,
        comparator=0.10,
        max_ratio=0.80,
    )
    assert not r4.accepted
    assert r4.rejection_reason == ImpliedMoveRejection.NEGATIVE_EVENT_VARIANCE
    assert r4.event_variance is not None and r4.event_variance < 0.0
    assert r4.implied_move is None

    # 5. Invalid T_post
    r5 = compute_method_a_iv_event_extraction(
        iv_post=0.60,
        t_post_years=0.0,
        iv_base=0.30,
        has_pre_event_expiry=True,
        comparator=0.10,
        max_ratio=0.80,
    )
    assert not r5.accepted and r5.rejection_reason == ImpliedMoveRejection.INVALID_TIME_TO_EXPIRY


# --- 2. Method B (horizon_matched_price) hand-computed & rejection paths ---


def test_method_b_hand_computed_example_and_horizon_moves() -> None:
    # 8 prior horizon-matched moves -> median = (0.10 + 0.12)/2 = 0.11; 0.8 * 0.11 = 0.088
    prior_8 = [0.04, 0.06, 0.08, 0.10, 0.12, 0.14, 0.16, 0.20]

    fire = compute_method_b_horizon_matched_price(
        call_mid=4.20,
        put_mid=4.00,
        spot=100.0,  # implied = 0.082 <= 0.088 -> FIRE
        prior_horizon_moves=prior_8,
        max_ratio=0.80,
    )
    assert fire.accepted is True
    assert fire.implied_move == pytest.approx(0.082)
    assert fire.comparator == pytest.approx(0.11)
    assert fire.should_fire is True

    no_fire = compute_method_b_horizon_matched_price(
        call_mid=4.60,
        put_mid=4.50,
        spot=100.0,  # implied = 0.091 > 0.088 -> NO FIRE
        prior_horizon_moves=prior_8,
        max_ratio=0.80,
    )
    assert no_fire.accepted is True
    assert no_fire.should_fire is False

    # Calendar horizon-matched close lookup: AMC on Wed 2025-01-29 + 10 DTE = Sat 2025-02-08 -> Fri 2025-02-07 close
    closes = {
        date(2025, 1, 29): 100.0,
        date(2025, 2, 7): 112.0,   # last session <= Sat Feb 8 (+12%)
        date(2025, 2, 10): 125.0,  # Monday after -> must NOT be used
    }
    ev = EarningsEvent("AAPL", Market.US, date(2025, 1, 29), EarningsTiming.AMC, source="ir")
    moves = compute_horizon_matched_realized_moves(
        [ev], closes, dte_calendar_days=10, before_event_date=date(2025, 5, 1)
    )
    assert len(moves) == 1
    assert moves[0] == pytest.approx(0.12)


def test_method_b_rejection_paths() -> None:
    # Fewer than 8 prior reports -> REJECT
    r_few = compute_method_b_horizon_matched_price(
        call_mid=4.0,
        put_mid=4.0,
        spot=100.0,
        prior_horizon_moves=[0.10] * 7,
        max_ratio=0.80,
    )
    assert not r_few.accepted
    assert r_few.rejection_reason == ImpliedMoveRejection.INSUFFICIENT_PRIOR_REPORTS

    # Missing straddle/spot -> REJECT
    r_miss = compute_method_b_horizon_matched_price(
        call_mid=None,
        put_mid=4.0,
        spot=100.0,
        prior_horizon_moves=[0.10] * 8,
        max_ratio=0.80,
    )
    assert not r_miss.accepted
    assert r_miss.rejection_reason == ImpliedMoveRejection.MISSING_STRADDLE_OR_SPOT


def test_no_tunable_default_for_0_8_in_implied_move_functions() -> None:
    for fn in (
        should_fire_implied_move,
        compute_method_a_iv_event_extraction,
        compute_method_b_horizon_matched_price,
    ):
        sig = inspect.signature(fn)
        assert "max_ratio" in sig.parameters
        assert sig.parameters["max_ratio"].default is inspect.Parameter.empty

    with pytest.raises(TypeError):
        should_fire_implied_move(0.05, 0.10)  # type: ignore[call-arg]


# --- 3. Method selector (core/method_selector.py) ---


def test_method_selector_a_b_and_undecided() -> None:
    # >= 95% sane pre+post IV -> "A"
    res_a = select_implied_move_method(
        {"status": "PASS", "atm_contracts_total": 80, "pre_and_post_sane_iv_count": 76}
    )
    assert res_a.decision == "A"
    assert res_a.method_name == "iv_event_extraction"
    assert res_a.evidence["pre_and_post_sane_iv_share"] == pytest.approx(0.95)

    # < 95% sane pre+post IV -> "B"
    res_b = select_implied_move_method(
        {"status": "PASS", "atm_contracts_total": 80, "pre_and_post_sane_iv_count": 75}
    )
    assert res_b.decision == "B"
    assert res_b.method_name == "horizon_matched_price"

    # Per-contract atm_pairs with insane IV (>=300%) or missing -> counted as not sane -> "B"
    pairs = [{"iv_pre": 0.30, "iv_post": 0.55} for _ in range(18)] + [
        {"iv_pre": 3.50, "iv_post": 0.50},
        {"iv_pre": None, "iv_post": 0.50},
    ]
    res_pairs_b = select_implied_move_method({"status": "PASS", "atm_pairs": pairs})
    assert res_pairs_b.decision == "B"
    assert res_pairs_b.evidence["pre_and_post_sane_iv_count"] == 18

    # Missing or BLOCKED input -> MUST return "UNDECIDED", never a default
    assert select_implied_move_method(None).decision == "UNDECIDED"
    assert select_implied_move_method({"status": "BLOCKED"}).decision == "UNDECIDED"
    assert select_implied_move_method({"status": "NOT_RUN"}).decision == "UNDECIDED"
    assert select_implied_move_method({"status": "PASS"}).decision == "UNDECIDED"


# --- 4. Burn-in enforcement in stats.py ---


def _obs_on(day: date, idx: int, *, full_r: float) -> TradeObservation:
    return TradeObservation(
        signal_id=f"sig-{day.isoformat()}-{idx}",
        strategy_id="H1a",
        strategy_version="2.0",
        quality_status=DataQualityStatus.VERIFIED,
        scenario_returns={
            FillScenario.MID: full_r + 0.04,
            FillScenario.P75: full_r + 0.02,
            FillScenario.FULL: full_r,
            FillScenario.STRESS2X: full_r - 0.04,
        },
        timestamp=datetime(day.year, day.month, day.day, 15, 55, tzinfo=UTC),
    )


def test_burn_in_rows_before_forward_start_date_excluded_from_qualification() -> None:
    fwd_start = date(2027, 1, 4)

    # 120 winning burn-in rows before 2027-01-04 + only 15 rows on/after -> INSUFFICIENT_DATA
    burn_in = [_obs_on(date(2026, 12, 15) + timedelta(days=i % 15), i, full_r=0.25) for i in range(120)]
    forward_small = [_obs_on(fwd_start + timedelta(days=i), i, full_r=0.20) for i in range(15)]

    rep_small = evaluate_qualification(
        burn_in + forward_small,
        forward_start_date=fwd_start,
        min_events=100,
        n_resamples=300,
        seed=7,
    )
    assert rep_small.burn_in_count == 120
    assert rep_small.primary_metrics.burn_in_count == 120
    assert rep_small.primary_metrics.sample_size == 15
    assert rep_small.level == QualificationLevel.INSUFFICIENT_DATA
    assert rep_small.primary_metrics.render_summary()["burn_in_count"] == 120

    # 20 losing burn-in rows + 105 winning verified forward rows -> QUALIFIED
    bad_burn = [_obs_on(date(2026, 12, 20), i, full_r=-0.90) for i in range(20)]
    good_fwd = [_obs_on(fwd_start + timedelta(days=i % 60), i, full_r=0.20) for i in range(105)]

    rep_ok = evaluate_qualification(
        bad_burn + good_fwd,
        forward_start_date=fwd_start,
        min_events=100,
        n_resamples=300,
        seed=7,
    )
    assert rep_ok.burn_in_count == 20
    assert rep_ok.primary_metrics.sample_size == 105
    assert rep_ok.level == QualificationLevel.QUALIFIED


# --- 5. Draft docs & hard limits verification ---


def test_p2_3_prep_docs_and_no_premature_v2_registry_or_signature() -> None:
    prereg_v2 = (DOCS_DIR / "PREREG_V2_DRAFT.md").read_text(encoding="utf-8")
    assert "DRAFT — NOT SIGNED — HASHES TBD" in prereg_v2
    assert "Process Note" in prereg_v2
    assert "iv_event_extraction" in prereg_v2
    assert "horizon_matched_price" in prereg_v2
    assert "2027-01-04" in prereg_v2
    assert "BLOCKED_NO_IV_HISTORY" in prereg_v2
    assert "INSUFFICIENT_DATA" in prereg_v2
    assert "min_filtered_events = 100" in prereg_v2

    addendum = (DOCS_DIR / "PLAN_V3_1_ADDENDUM.md").read_text(encoding="utf-8")
    assert "options-scanner" in addendum
    assert "SIGNATURE.json" in addendum

    p4_spec = (DOCS_DIR / "P4_SPEC.md").read_text(encoding="utf-8")
    assert "DRAFT" in p4_spec
    assert "TBD-AFTER-PROBE" in p4_spec
    assert "150 calls/min" in p4_spec
    assert "implied_move_method" in p4_spec

    # Hard limit: NO SIGNATURE.json until user explicitly confirms "I sign"
    assert not (REGISTRY_DIR / "SIGNATURE.json").exists()


def test_item2_deferred_disclosure_universe_freeze_and_prereg_v2_package() -> None:
    research_dir = Path(__file__).resolve().parents[1] / "research"
    universe_path = research_dir / "universe_us_sp500_ndx100.json"
    probe40_path = research_dir / "universe_probe_40.json"
    assert universe_path.is_file()
    assert probe40_path.is_file()

    payload = json.loads(universe_path.read_text(encoding="utf-8"))
    assert payload["effective_date"] == "2026-12-01"
    assert payload["counts"]["sp500"] == 503
    assert payload["counts"]["nasdaq100"] == 101
    assert payload["counts"]["union"] == 518
    assert len(payload["tickers"]) == 518
    assert payload["tickers"] == sorted(set(payload["tickers"]))

    canonical_sha = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    probe40_sha = hashlib.sha256(
        json.dumps(json.loads(probe40_path.read_text(encoding="utf-8")), sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()

    prereg_v2 = (DOCS_DIR / "PREREG_OPTIONS_V2.md").read_text(encoding="utf-8")
    p4_spec = (DOCS_DIR / "P4_SPEC.md").read_text(encoding="utf-8")
    addendum = (DOCS_DIR / "PLAN_V3_1_ADDENDUM.md").read_text(encoding="utf-8")
    probe_doc = (DOCS_DIR / "ALPACA_PROBE.md").read_text(encoding="utf-8")

    # 1. Item 2 DEFERRED + standing disclosure present in all required docs
    for doc_text in (probe_doc, addendum, p4_spec, prereg_v2):
        assert "DEFERRED" in doc_text
        assert "unvalidated against broker quotes" in doc_text
        assert "directional only" in doc_text
        assert "QUALIFIED" in doc_text
        assert "real-money" in doc_text

    # 2. Exactly 3 v2 registry JSONs exist, verify SHA-256, and match PREREG_OPTIONS_V2.md
    v2_files = sorted(p.name for p in REGISTRY_DIR.glob("*v2*.json"))
    assert v2_files == ["H0-US-v2.json", "H1a-US-v2.json", "H1b-US-v2.json"]

    h0_v2 = load_frozen_registry(REGISTRY_DIR / "H0-US-v2.json")
    h1a_v2 = load_frozen_registry(REGISTRY_DIR / "H1a-US-v2.json")
    h1b_v2 = load_frozen_registry(REGISTRY_DIR / "H1b-US-v2.json")

    # Final volume gate + stale-quote exclusion outputs in H0-US-v2
    assert h0_v2.parameters["volume_gate_status"] == "FINAL"
    assert h0_v2.parameters["min_prev_session_vol"] == 200
    assert h0_v2.parameters["min_curr_session_vol"] == 200
    assert h0_v2.parameters["min_curr_session_trades"] == 10
    assert h0_v2.parameters["volume_gate_date_verified"] is True
    assert h0_v2.parameters["min_valid_gated_events"] == 30
    assert h0_v2.parameters["pre_verdict_feed_validation_deadline"] == "2027-01-31"
    assert h0_v2.parameters["report_stale_quote_exclusion_count_and_rate"] is True
    assert "stale_quote_exclusion_count" in h0_v2.parameters["required_reported_outputs"]
    assert "stale_quote_exclusion_rate" in h0_v2.parameters["required_reported_outputs"]

    # Option 3: H1a-US-v2 & H1b-US-v2 are descriptive-only DEV, non-graduation
    for fname in ("H1a-US-v2.json", "H1b-US-v2.json"):
        raw = json.loads((REGISTRY_DIR / fname).read_text(encoding="utf-8"))
        assert raw["graduation_test"] is False
        assert raw["data_role"] == "DEV"
        assert raw["parameters"]["implied_move_method"] == "horizon_matched_price"
        assert raw["parameters"]["implied_to_realized_max_ratio"] == 0.8

    # 3. Every v1 registry JSON remains byte-identical to its original frozen SHA-256
    expected_v1_hashes = {
        "H0-US-v1.json": "871a56793ee757112006e0fa698a701375f9516c7822111c719eb0b67fee7128",
        "H0-NSE-v1.json": "1da09f85c33f047128ad822c5e6537a64a827f21329ea06ff5c1df1eaa77505f",
        "H1a-US-v1.json": "b24a3202e926a6d2af6da1e52570d3fc5b57fc73c9ac5d43e4aab00874f1b93d",
        "H1a-NSE-v1.json": "d7ff8829d944fb992e00b7137e26198025d6e44c4f8cf165eaec96d921d55273",
        "H1b-US-v1.json": "71bc7d1d11913cb8584706b3340aa6bff7d982a071e078df5dc9ee34e2135cc8",
        "H2-US-v1.json": "9f4ae536f6041ac2130806f2cc61c1c5205bbb587afe6e82ab6b486e72751ce3",
        "H3-US-v1.json": "e92dcacdb365fc15469f4abe1b89d11d8aae39729e72cddbb4d5dc55eeeb9608",
    }
    for fname, exp_sha in expected_v1_hashes.items():
        assert load_frozen_registry(REGISTRY_DIR / fname).sha256 == exp_sha

    # 4. PREREG_OPTIONS_V2.md contains all canonical hashes, US-only signature scope, NOT COVERED exclusions, NSE mandate, and still no SIGNATURE.json
    for sha in (h0_v2.sha256, h1a_v2.sha256, h1b_v2.sha256, canonical_sha, probe40_sha):
        assert sha in prereg_v2
    assert "NOT COVERED" in prereg_v2
    assert "H1a-NSE` gets its own separate pre-registration after N0" in prereg_v2
    assert "monthly-expiry horizon problem" in prereg_v2
    assert "stale_quote_exclusion_count" in prereg_v2
    assert "stale_quote_exclusion_rate" in prereg_v2
    assert "MethodSelectionResult(decision='B', method_name='horizon_matched_price'" in prereg_v2
    assert "the US single-stock options lane closes" in prereg_v2
    assert "DEV`, NOT `FORWARD`" in prereg_v2
    assert "503 + 101 - 86 = 518" in prereg_v2
    assert not (REGISTRY_DIR / "SIGNATURE.json").exists()
