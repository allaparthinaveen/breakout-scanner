"""Fixture-only unit tests for P3.2 options/research/backtest_us.py (no network)."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from options.core.costs import default_us_cost_schedule
from options.core.ledger import load_frozen_registry
from options.core.types import EarningsEvent, EarningsTiming, FillScenario, Market, QualificationLevel
from options.research.backtest_us import (
    REALIZED_TABLE_LABEL,
    TABLE_LABEL,
    compute_realized_earnings_moves,
    compute_rv20,
    evaluate_h0_cost_gate,
    load_snapshots_bundle,
    prior_realized_median,
    render_dev_memo_markdown,
    run_earnings_straddle_dev,
    run_h2_cheap_iv_dev,
)

REGISTRY_DIR = Path(__file__).resolve().parents[1] / "registry"
FIXTURE_BUNDLE = Path(__file__).resolve().parent / "fixtures" / "backtest_us_fixtures.json"


def test_realized_earnings_moves_amc_bmo_and_no_lookahead() -> None:
    closes = {
        date(2024, 10, 30): 100.0,
        date(2024, 10, 31): 100.0,  # AMC close before
        date(2024, 11, 1): 110.0,   # AMC close after (+10%)
        date(2025, 1, 14): 200.0,   # BMO close before
        date(2025, 1, 15): 184.0,   # BMO close after (-8%)
        date(2025, 1, 30): 200.0,
        date(2025, 1, 31): 218.0,   # future event (+9%)
    }
    events = [
        EarningsEvent("AAPL", Market.US, date(2024, 10, 31), EarningsTiming.AMC, source="test"),
        EarningsEvent("AAPL", Market.US, date(2025, 1, 15), EarningsTiming.BMO, source="test"),
        EarningsEvent("AAPL", Market.US, date(2025, 1, 20), EarningsTiming.UNKNOWN, source="test"),
        EarningsEvent("AAPL", Market.US, date(2025, 1, 30), EarningsTiming.AMC, source="test"),
    ]
    recs, summary = compute_realized_earnings_moves("AAPL", events, closes)

    assert summary.total_events == 4
    assert summary.usable_events == 3
    assert summary.rejected_unknown_timing == 1
    assert recs[0].abs_move == pytest.approx(0.10)
    assert recs[1].abs_move == pytest.approx(0.08)
    assert recs[2].abs_move == pytest.approx(0.09)

    # Prior median before 2025-01-30 MUST exclude 2025-01-30 itself (zero look-ahead)
    med = prior_realized_median(recs, before_date=date(2025, 1, 30), lookback_reports=8)
    assert med == pytest.approx(0.09)  # median of [0.08, 0.10]


def test_compute_rv20_requires_sufficient_history() -> None:
    assert compute_rv20({date(2025, 1, 2): 100.0}, date(2025, 1, 2)) is None
    closes = {date(2025, 1, d): 100.0 + (1.0 if d % 2 == 0 else -1.0) for d in range(1, 25)}
    rv = compute_rv20(closes, date(2025, 1, 24), lookback=20)
    assert rv is not None and rv > 0.0


def test_h0_h1a_h1b_h2_dev_simulations_and_memo_labels() -> None:
    h0_reg = load_frozen_registry(REGISTRY_DIR / "H0-US-v1.json")
    h1a_reg = load_frozen_registry(REGISTRY_DIR / "H1a-US-v1.json")
    h1b_reg = load_frozen_registry(REGISTRY_DIR / "H1b-US-v1.json")
    h2_reg = load_frozen_registry(REGISTRY_DIR / "H2-US-v1.json")
    us_costs = default_us_cost_schedule()

    h1a_snaps, h1b_snaps, h2_cands = load_snapshots_bundle(FIXTURE_BUNDLE)

    # Prior realized moves median = 0.08 (8%), so 0.8 * 0.08 = 0.064 (6.4%)
    # Fixture AAPL implied move = (5.00 + 4.80) / 200 = 0.049 (4.9% <= 6.4%) -> passes filter!
    prior_closes = {
        date(2024, 10, 31): 100.0,
        date(2024, 11, 1): 108.0,
    }
    recs, summ = compute_realized_earnings_moves(
        "AAPL",
        [EarningsEvent("AAPL", Market.US, date(2024, 10, 31), EarningsTiming.AMC, source="test")],
        prior_closes,
    )
    realized_map = {"AAPL": recs}

    h0 = evaluate_h0_cost_gate(h1a_snaps, h0_registry=h0_reg, cost_schedule=us_costs)
    assert h0.usable_events == 2
    assert h0.median_round_trip_cost_pct is not None

    h1a = run_earnings_straddle_dev(h1a_snaps, realized_map, registry=h1a_reg, cost_schedule=us_costs)
    assert h1a.total_candidates == 2
    assert h1a.usable_option_events == 1  # unknown timing rejected!
    assert h1a.filtered_events == 1
    assert h1a.rejection_counts["missing_earnings_date_or_timing"] == 1
    assert h1a.qualification.level == QualificationLevel.INSUFFICIENT_DATA  # n=1 < 100
    assert h1a.qualification.scenario_expectancies[FillScenario.FULL] is not None
    assert h1a.qualification.scenario_expectancies[FillScenario.FULL] > 0.0

    h1b = run_earnings_straddle_dev(h1b_snaps, realized_map, registry=h1b_reg, cost_schedule=us_costs)
    assert h1b.usable_option_events == 1
    assert h1b.filtered_events == 1

    h2 = run_h2_cheap_iv_dev(h2_cands, registry=h2_reg, cost_schedule=us_costs)
    assert h2.total_candidates == 2
    assert h2.usable_option_events == 1  # missing IV rejected!
    assert h2.filtered_events == 1
    assert h2.rejection_counts["missing_iv"] == 1

    md = render_dev_memo_markdown(
        generated_utc="2026-11-29T00:00:00+00:00",
        realized_summaries=[summ],
        h0=h0,
        strategies=[h1a, h1b, h2],
        historical_snapshots_source=str(FIXTURE_BUNDLE),
    )
    assert f"({REALIZED_TABLE_LABEL})" in md
    assert md.count(TABLE_LABEL) == 2
    assert "INDICATIVE DATA LIMITATION" in md
    assert "Go / No-Go Memo (Not Proof)" in md
