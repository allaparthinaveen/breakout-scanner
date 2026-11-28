"""Fixture tests for costs.py and execution.py (Sections 4, 6.6, and N2)."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from options.core.costs import (
    CostComponent,
    NseCostSchedule,
    UnverifiedCostScheduleError,
    default_nse_cost_schedule,
    default_us_cost_schedule,
)
from options.core.data_quality import RejectionReason
from options.core.execution import LegQuotePair, fill_price_for_scenario, simulate_round_trip
from options.core.types import (
    Contract,
    DataFeed,
    DataQualityStatus,
    FillScenario,
    Greeks,
    Market,
    OptionRight,
    Quote,
    TradeLeg,
)

FIXTURE_PATH = Path(__file__).resolve().parent / "fixtures" / "core_quotes.json"


def _load_fixture_case(name: str) -> tuple[list[LegQuotePair], dict[str, object]]:
    raw = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))[name]
    pairs: list[LegQuotePair] = []
    for item in raw["legs"]:
        c_raw = item["contract"]
        contract = Contract(
            symbol=c_raw["symbol"],
            underlying=c_raw["underlying"],
            market=Market(c_raw["market"]),
            expiry=date.fromisoformat(c_raw["expiry"]),
            strike=float(c_raw["strike"]),
            right=OptionRight(c_raw["right"]),
            multiplier=c_raw["multiplier"],
            is_monthly=c_raw["is_monthly"],
        )

        def _make_q(q_raw: dict[str, object]) -> Quote:
            g_raw = q_raw.get("greeks")
            greeks = (
                Greeks(
                    delta=g_raw.get("delta"),
                    gamma=g_raw.get("gamma"),
                    theta=g_raw.get("theta"),
                    vega=g_raw.get("vega"),
                )
                if isinstance(g_raw, dict)
                else None
            )
            return Quote(
                contract=contract,
                bid=q_raw.get("bid"),  # type: ignore[arg-type]
                ask=q_raw.get("ask"),  # type: ignore[arg-type]
                bid_size=q_raw.get("bid_size"),  # type: ignore[arg-type]
                ask_size=q_raw.get("ask_size"),  # type: ignore[arg-type]
                iv=q_raw.get("iv"),  # type: ignore[arg-type]
                greeks=greeks,
                open_interest=q_raw.get("open_interest"),  # type: ignore[arg-type]
                volume=q_raw.get("volume"),  # type: ignore[arg-type]
                quote_ts=datetime.fromisoformat(str(q_raw["quote_ts"])),
                feed=DataFeed(str(q_raw["feed"])),
            )

        pairs.append(
            LegQuotePair(
                leg=TradeLeg(contract=contract, quantity=int(item["quantity"])),
                entry_quote=_make_q(item["entry"]),
                exit_quote=_make_q(item["exit"]),
            )
        )
    return pairs, raw


def _verified_nse_schedule() -> NseCostSchedule:
    base = default_nse_cost_schedule()
    return NseCostSchedule(
        brokerage_per_order=replace(base.brokerage_per_order, source="broker_note", verified_on="2026-05-01"),
        exchange_txn_rate=replace(base.exchange_txn_rate, source="broker_note", verified_on="2026-05-01"),
        stt_sell_rate=replace(base.stt_sell_rate, source="finance_act_2026", verified_on="2026-05-01"),
        stt_exercise_rate=replace(base.stt_exercise_rate, source="broker_note", verified_on="2026-05-01"),
        sebi_turnover_rate=replace(base.sebi_turnover_rate, source="broker_note", verified_on="2026-05-01"),
        gst_rate=replace(base.gst_rate, source="broker_note", verified_on="2026-05-01"),
        stamp_duty_buy_rate=replace(base.stamp_duty_buy_rate, source="broker_note", verified_on="2026-05-01"),
        signed_by_user=True,
        signed_on="2026-05-01",
    )


def test_four_fill_scenarios_exact_math_and_attribution() -> None:
    pairs, meta = _load_fixture_case("us_straddle_valid")
    # Call entry: bid=4.20, ask=4.40, mid=4.30, half=0.10
    assert fill_price_for_scenario(pairs[0].entry_quote, is_buy=True, scenario=FillScenario.MID) == pytest.approx(4.30)
    assert fill_price_for_scenario(pairs[0].entry_quote, is_buy=True, scenario=FillScenario.P75) == pytest.approx(4.375)
    assert fill_price_for_scenario(pairs[0].entry_quote, is_buy=True, scenario=FillScenario.FULL) == pytest.approx(4.40)
    assert fill_price_for_scenario(pairs[0].entry_quote, is_buy=True, scenario=FillScenario.STRESS2X) == pytest.approx(4.50)

    # Call exit: bid=12.20, ask=12.60, mid=12.40, half=0.20, spread=0.40
    assert fill_price_for_scenario(pairs[0].exit_quote, is_buy=False, scenario=FillScenario.MID) == pytest.approx(12.40)
    assert fill_price_for_scenario(pairs[0].exit_quote, is_buy=False, scenario=FillScenario.P75) == pytest.approx(12.25)
    assert fill_price_for_scenario(pairs[0].exit_quote, is_buy=False, scenario=FillScenario.FULL) == pytest.approx(12.20)
    assert fill_price_for_scenario(pairs[0].exit_quote, is_buy=False, scenario=FillScenario.STRESS2X) == pytest.approx(12.00)

    res = simulate_round_trip(
        pairs,
        entry_as_of=datetime.fromisoformat(str(meta["entry_as_of"])),
        exit_as_of=datetime.fromisoformat(str(meta["exit_as_of"])),
        cost_schedule=default_us_cost_schedule(),
        spot_entry=float(meta["spot_entry"]),
        spot_exit=float(meta["spot_exit"]),
        expected_leg_count=2,
    )

    assert res.accepted is True
    assert res.legging_risk_flag is True
    assert res.quality_status == DataQualityStatus.INDICATIVE
    assert set(res.scenarios.keys()) == {
        FillScenario.MID,
        FillScenario.P75,
        FillScenario.FULL,
        FillScenario.STRESS2X,
    }

    # FULL: debit = (4.40 + 4.20) * 100 = 860, credit = (12.20 + 0.35) * 100 = 1255
    full = res.primary
    assert full.gross_entry_debit == pytest.approx(860.0)
    assert full.gross_exit_credit == pytest.approx(1255.0)
    assert full.r_return == pytest.approx((full.net_exit_value - full.net_entry_cost) / full.net_entry_cost)
    assert full.pnl_per_underlying_unit == pytest.approx(full.net_pnl / 12.0)

    # Monotonic ordering: MID > P75 > FULL > STRESS2X
    assert res.scenarios[FillScenario.MID].r_return > res.scenarios[FillScenario.P75].r_return
    assert res.scenarios[FillScenario.P75].r_return > res.scenarios[FillScenario.FULL].r_return
    assert res.scenarios[FillScenario.FULL].r_return > res.scenarios[FillScenario.STRESS2X].r_return

    # Attribution present when IV & Greeks provided
    assert full.underlying_move_effect is not None
    assert full.iv_change_effect is not None and full.iv_change_effect < 0.0  # IV crushed from 55/54% to 35/34%


def test_execution_rejects_all_invalid_quote_conditions() -> None:
    pairs, meta = _load_fixture_case("us_straddle_valid")
    entry_ts = datetime.fromisoformat(str(meta["entry_as_of"]))
    exit_ts = datetime.fromisoformat(str(meta["exit_as_of"]))
    us_costs = default_us_cost_schedule()

    # 1. Missing leg
    res_leg = simulate_round_trip([pairs[0]], entry_as_of=entry_ts, exit_as_of=exit_ts, cost_schedule=us_costs, expected_leg_count=2)
    assert not res_leg.accepted and RejectionReason.MISSING_LEG in res_leg.rejection_reasons

    # 2. Crossed/locked quote (ask <= bid)
    locked = [replace(pairs[0], entry_quote=replace(pairs[0].entry_quote, bid=4.40, ask=4.40)), pairs[1]]
    res_locked = simulate_round_trip(locked, entry_as_of=entry_ts, exit_as_of=exit_ts, cost_schedule=us_costs)
    assert not res_locked.accepted and RejectionReason.CROSSED_OR_LOCKED_QUOTE in res_locked.rejection_reasons

    # 3. Non-positive bid
    zero_bid = [replace(pairs[0], entry_quote=replace(pairs[0].entry_quote, bid=0.0, ask=0.10)), pairs[1]]
    res_zero = simulate_round_trip(zero_bid, entry_as_of=entry_ts, exit_as_of=exit_ts, cost_schedule=us_costs)
    assert not res_zero.accepted and RejectionReason.NON_POSITIVE_BID in res_zero.rejection_reasons

    # 4. Unknown multiplier
    no_mult_contract = replace(pairs[0].leg.contract, multiplier=None)
    no_mult = [
        LegQuotePair(
            leg=TradeLeg(contract=no_mult_contract, quantity=1),
            entry_quote=replace(pairs[0].entry_quote, contract=no_mult_contract),
            exit_quote=replace(pairs[0].exit_quote, contract=no_mult_contract),
        ),
        pairs[1],
    ]
    res_mult = simulate_round_trip(no_mult, entry_as_of=entry_ts, exit_as_of=exit_ts, cost_schedule=us_costs)
    assert not res_mult.accepted and RejectionReason.MISSING_MULTIPLIER in res_mult.rejection_reasons

    # 5. Stale quote (> 60s)
    stale = [replace(pairs[0], entry_quote=replace(pairs[0].entry_quote, quote_ts=entry_ts - timedelta(seconds=61))), pairs[1]]
    res_stale = simulate_round_trip(stale, entry_as_of=entry_ts, exit_as_of=exit_ts, cost_schedule=us_costs)
    assert not res_stale.accepted and RejectionReason.STALE_QUOTE in res_stale.rejection_reasons

    # 6. Displayed size smaller than intended quantity
    thin = [replace(pairs[0], leg=TradeLeg(contract=pairs[0].leg.contract, quantity=50)), pairs[1]]
    res_thin = simulate_round_trip(thin, entry_as_of=entry_ts, exit_as_of=exit_ts, cost_schedule=us_costs)
    assert not res_thin.accepted and RejectionReason.INSUFFICIENT_DISPLAYED_SIZE in res_thin.rejection_reasons

    # 7. Spread exceeds cost gate (6%)
    wide = [replace(pairs[0], entry_quote=replace(pairs[0].entry_quote, bid=3.80, ask=4.80)), pairs[1]]
    res_wide = simulate_round_trip(wide, entry_as_of=entry_ts, exit_as_of=exit_ts, cost_schedule=us_costs, max_entry_spread_pct=0.06)
    assert not res_wide.accepted and RejectionReason.SPREAD_EXCEEDS_COST_GATE in res_wide.rejection_reasons


def test_missing_timestamp_or_size_marks_degraded_without_fabricating() -> None:
    pairs, meta = _load_fixture_case("us_straddle_valid")
    no_ts = [replace(pairs[0], entry_quote=replace(pairs[0].entry_quote, quote_ts=None, iv=None)), pairs[1]]
    res = simulate_round_trip(
        no_ts,
        entry_as_of=datetime.fromisoformat(str(meta["entry_as_of"])),
        exit_as_of=datetime.fromisoformat(str(meta["exit_as_of"])),
        cost_schedule=default_us_cost_schedule(),
        spot_entry=140.0,
        spot_exit=152.0,
    )
    assert res.accepted is True
    assert res.quality_status == DataQualityStatus.DEGRADED
    # Missing IV keeps attribution as None (R6)
    assert res.primary.iv_change_effect is None
    assert res.primary.underlying_move_effect is None


def test_nse_cost_schedule_verification_gate_stt_and_physical_settlement() -> None:
    unverified = default_nse_cost_schedule()
    assert unverified.is_fully_verified is False
    assert unverified.stt_sell_rate.rate == pytest.approx(0.0015)

    with pytest.raises(UnverifiedCostScheduleError, match="user_signature"):
        unverified.require_verified_for_profitability()

    pairs, meta = _load_fixture_case("nse_straddle_valid")
    entry_ts = datetime.fromisoformat(str(meta["entry_as_of"]))
    exit_ts = datetime.fromisoformat(str(meta["exit_as_of"]))

    # Refused when profitability gate enforced on unverified schedule
    with pytest.raises(UnverifiedCostScheduleError):
        simulate_round_trip(
            pairs,
            entry_as_of=entry_ts,
            exit_as_of=exit_ts,
            cost_schedule=unverified,
            require_verified_nse_costs=True,
        )

    # Verified + signed schedule succeeds and flags physical settlement if reaching expiry
    verified = _verified_nse_schedule()
    assert verified.is_fully_verified is True

    res = simulate_round_trip(
        pairs,
        entry_as_of=entry_ts,
        exit_as_of=exit_ts,
        cost_schedule=verified,
        is_stock_option=True,
        reaches_expiry=True,
        require_verified_nse_costs=True,
    )
    assert res.accepted is True
    assert res.quality_status == DataQualityStatus.VERIFIED
    full = res.primary
    assert full.costs.currency == "INR"
    assert full.costs.all_verified is True
    assert full.costs.physical_settlement_risk is True
    # FULL entry debit = (50 + 46) * 400 = 38,400; exit credit = (118 + 8) * 400 = 50,400
    assert full.gross_entry_debit == pytest.approx(38400.0)
    assert full.gross_exit_credit == pytest.approx(50400.0)
    # 0.15% sell STT on 50,400 = 75.60 INR
    assert full.costs.components["exit_stt_sell"] == pytest.approx(50400.0 * 0.0015)
    # Flat ₹20/order * 2 legs = ₹40 entry + ₹40 exit
    assert full.costs.components["entry_brokerage"] == pytest.approx(40.0)
    assert full.costs.components["exit_brokerage"] == pytest.approx(40.0)
    # 18% GST applies to brokerage + exchange + SEBI
    expected_entry_gst = 0.18 * (
        full.costs.components["entry_brokerage"]
        + full.costs.components["entry_exchange_txn"]
        + full.costs.components["entry_sebi"]
    )
    assert full.costs.components["entry_gst"] == pytest.approx(expected_entry_gst)

    # Negative cost component rate refused
    with pytest.raises(ValueError, match=">= 0"):
        CostComponent(name="bad", rate=-0.01, basis="per_order", source="test")
