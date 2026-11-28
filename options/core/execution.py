"""Buyer-only multi-leg execution simulator (Plan v3 Section 4).

Computes all four fill scenarios for every valid simulated trade:
- MID: diagnostic only (never used for pass/fail)
- P75: 75% of the way from mid to the adverse side (optimistic sensitivity)
- FULL: buy at ask, sell at bid, per leg (PRIMARY result for pass/fail)
- STRESS2X: spread doubled around mid (stress test)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Sequence

from options.core.costs import CostBreakdown, NseCostSchedule, UsCostSchedule
from options.core.data_quality import (
    RejectionReason,
    base_status_for_feed,
    check_executable_quote,
    check_snapshot_freshness,
    combine_quality_statuses,
)
from options.core.types import DataQualityStatus, FillScenario, Quote, TradeLeg


@dataclass(frozen=True)
class LegQuotePair:
    """Buyer-only leg paired with its entry and exit quotes."""

    leg: TradeLeg
    entry_quote: Quote
    exit_quote: Quote


@dataclass(frozen=True)
class ScenarioResult:
    """Simulated execution outcome under a single fill scenario."""

    scenario: FillScenario
    entry_leg_prices: dict[str, float]
    exit_leg_prices: dict[str, float]
    gross_entry_debit: float
    gross_exit_credit: float
    costs: CostBreakdown
    net_entry_cost: float
    net_exit_value: float
    net_pnl: float
    r_return: float
    pnl_per_underlying_unit: float | None = None
    underlying_move_effect: float | None = None
    iv_change_effect: float | None = None
    residual_effect: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "scenario": self.scenario.value,
            "entry_leg_prices": dict(self.entry_leg_prices),
            "exit_leg_prices": dict(self.exit_leg_prices),
            "gross_entry_debit": self.gross_entry_debit,
            "gross_exit_credit": self.gross_exit_credit,
            "costs": self.costs.to_dict(),
            "net_entry_cost": self.net_entry_cost,
            "net_exit_value": self.net_exit_value,
            "net_pnl": self.net_pnl,
            "r_return": self.r_return,
            "pnl_per_underlying_unit": self.pnl_per_underlying_unit,
            "underlying_move_effect": self.underlying_move_effect,
            "iv_change_effect": self.iv_change_effect,
            "residual_effect": self.residual_effect,
        }


@dataclass(frozen=True)
class TradeSimulationResult:
    """Complete execution simulation outcome across all four fill scenarios."""

    accepted: bool
    quality_status: DataQualityStatus
    rejection_reasons: tuple[RejectionReason, ...] = ()
    notes: tuple[str, ...] = ()
    legging_risk_flag: bool = False
    entry_spread_pct: float | None = None
    scenarios: dict[FillScenario, ScenarioResult] = field(default_factory=dict)

    @property
    def primary(self) -> ScenarioResult:
        if not self.accepted or FillScenario.FULL not in self.scenarios:
            raise ValueError("No primary FULL scenario result for a rejected trade")
        return self.scenarios[FillScenario.FULL]


def fill_price_for_scenario(
    quote: Quote,
    *,
    is_buy: bool,
    scenario: FillScenario,
) -> float:
    """Compute leg execution price for a valid quote under a given fill scenario."""
    if quote.bid is None or quote.ask is None or quote.mid is None:
        raise ValueError(f"Cannot compute fill price for invalid quote {quote.contract.symbol}")
    mid = quote.mid
    spread = quote.ask - quote.bid
    half_spread = spread / 2.0

    if scenario == FillScenario.MID:
        return mid
    if scenario == FillScenario.P75:
        # 75% of the way from mid toward adverse side (ask for buy, bid for sell)
        return mid + 0.75 * half_spread if is_buy else max(0.0, mid - 0.75 * half_spread)
    if scenario == FillScenario.FULL:
        return quote.ask if is_buy else quote.bid
    if scenario == FillScenario.STRESS2X:
        # Spread doubled around mid (2x half-spread = full spread each side)
        return mid + spread if is_buy else max(0.0, mid - spread)
    raise ValueError(f"Unknown FillScenario: {scenario!r}")


def _compute_attribution(
    leg_pairs: Sequence[LegQuotePair],
    *,
    gross_pnl: float,
    spot_entry: float | None,
    spot_exit: float | None,
) -> tuple[float | None, float | None, float | None]:
    """Split gross P&L into underlying-move and IV-change effects when IV & Greeks exist.

    Uses standard vega-per-1%-IV convention (1 vol point = 0.01 in decimal IV).
    Returns (None, None, None) if any required IV, Greek, or spot value is missing (R6).
    """
    if spot_entry is None or spot_exit is None:
        return None, None, None

    delta_spot = spot_exit - spot_entry
    underlying_effect = 0.0
    iv_effect = 0.0

    for pair in leg_pairs:
        eq = pair.entry_quote
        xq = pair.exit_quote
        mult = pair.leg.contract.multiplier
        if (
            mult is None
            or eq.iv is None
            or xq.iv is None
            or eq.greeks is None
            or eq.greeks.delta is None
            or eq.greeks.gamma is None
            or eq.greeks.vega is None
        ):
            return None, None, None

        scale = mult * pair.leg.quantity
        underlying_effect += (
            eq.greeks.delta * delta_spot + 0.5 * eq.greeks.gamma * (delta_spot**2)
        ) * scale
        delta_iv_pts = (xq.iv - eq.iv) * 100.0
        iv_effect += (eq.greeks.vega * delta_iv_pts) * scale

    residual = gross_pnl - underlying_effect - iv_effect
    return underlying_effect, iv_effect, residual


def _calculate_costs(
    cost_schedule: UsCostSchedule | NseCostSchedule,
    *,
    entry_notional: float,
    exit_notional: float,
    leg_pairs: Sequence[LegQuotePair],
    is_stock_option: bool,
    reaches_expiry: bool,
    require_verified_nse_costs: bool,
) -> CostBreakdown:
    if isinstance(cost_schedule, UsCostSchedule):
        total_contracts = sum(p.leg.quantity for p in leg_pairs)
        return cost_schedule.calculate_round_trip(
            entry_notional=entry_notional,
            exit_notional=exit_notional,
            total_contracts_per_side=total_contracts,
        )
    return cost_schedule.calculate_round_trip(
        entry_notional=entry_notional,
        exit_notional=exit_notional,
        entry_orders=len(leg_pairs),
        exit_orders=len(leg_pairs),
        is_stock_option=is_stock_option,
        reaches_expiry=reaches_expiry,
        require_verified=require_verified_nse_costs,
    )


def simulate_round_trip(
    leg_pairs: Sequence[LegQuotePair],
    *,
    entry_as_of: datetime,
    exit_as_of: datetime,
    cost_schedule: UsCostSchedule | NseCostSchedule,
    staleness_limit_sec: float = 60.0,
    max_entry_spread_pct: float | None = 0.06,
    low_price_threshold: float | None = None,
    low_price_max_spread: float | None = None,
    expected_leg_count: int | None = None,
    spot_entry: float | None = None,
    spot_exit: float | None = None,
    is_stock_option: bool = True,
    reaches_expiry: bool = False,
    require_verified_nse_costs: bool = False,
) -> TradeSimulationResult:
    """Validate quotes and simulate a buyer-only round-trip across all 4 fill scenarios."""
    if isinstance(cost_schedule, NseCostSchedule) and require_verified_nse_costs:
        cost_schedule.require_verified_for_profitability()

    reasons: list[RejectionReason] = []
    notes: list[str] = []
    quality_statuses: list[DataQualityStatus] = []

    if not leg_pairs or (
        expected_leg_count is not None and len(leg_pairs) != expected_leg_count
    ):
        return TradeSimulationResult(
            accepted=False,
            quality_status=DataQualityStatus.REJECTED,
            rejection_reasons=(RejectionReason.MISSING_LEG,),
            notes=(
                f"Expected {expected_leg_count or '>=1'} leg(s), received {len(leg_pairs)}",
            ),
            legging_risk_flag=len(leg_pairs) > 1,
        )

    legging_risk_flag = len(leg_pairs) > 1

    for pair in leg_pairs:
        sym = pair.leg.contract.symbol
        if (
            pair.entry_quote.contract.symbol != sym
            or pair.exit_quote.contract.symbol != sym
        ):
            reasons.append(RejectionReason.MISSING_LEG)
            notes.append(f"Contract symbol mismatch on leg {sym}")
            continue

        # Executable quote checks (bid/ask/crossed/locked/multiplier)
        for label, quote, as_of in (
            ("entry", pair.entry_quote, entry_as_of),
            ("exit", pair.exit_quote, exit_as_of),
        ):
            exec_q = check_executable_quote(quote)
            if exec_q.is_rejected:
                reasons.extend(exec_q.reasons)
                notes.extend(f"{label}: {n}" for n in exec_q.notes)
                continue

            fresh_q = check_snapshot_freshness(
                quote, as_of=as_of, staleness_limit_sec=staleness_limit_sec
            )
            if fresh_q.is_rejected:
                reasons.extend(fresh_q.reasons)
                notes.extend(f"{label}: {n}" for n in fresh_q.notes)
            else:
                quality_statuses.append(fresh_q.status)
                if fresh_q.notes:
                    notes.extend(f"{label}: {n}" for n in fresh_q.notes)

            quality_statuses.append(base_status_for_feed(quote.feed))

        # Displayed size checks (Section 4 rule 3; missing size -> DEGRADED)
        if pair.entry_quote.ask_size is None:
            quality_statuses.append(DataQualityStatus.DEGRADED)
            notes.append(f"entry: missing displayed ask_size for {sym}")
        elif pair.entry_quote.ask_size < pair.leg.quantity:
            reasons.append(RejectionReason.INSUFFICIENT_DISPLAYED_SIZE)
            notes.append(
                f"entry: ask_size {pair.entry_quote.ask_size} < qty {pair.leg.quantity} for {sym}"
            )

        if pair.exit_quote.bid_size is None:
            quality_statuses.append(DataQualityStatus.DEGRADED)
            notes.append(f"exit: missing displayed bid_size for {sym}")
        elif pair.exit_quote.bid_size < pair.leg.quantity:
            reasons.append(RejectionReason.INSUFFICIENT_DISPLAYED_SIZE)
            notes.append(
                f"exit: bid_size {pair.exit_quote.bid_size} < qty {pair.leg.quantity} for {sym}"
            )

    if reasons:
        deduped = tuple(dict.fromkeys(reasons))
        return TradeSimulationResult(
            accepted=False,
            quality_status=DataQualityStatus.REJECTED,
            rejection_reasons=deduped,
            notes=tuple(notes),
            legging_risk_flag=legging_risk_flag,
        )

    # Combined entry spread gate (Section 4 rule 4 / H0 cost gate)
    total_entry_spread = 0.0
    total_entry_mid = 0.0
    all_low_price_pass = (
        low_price_threshold is not None and low_price_max_spread is not None
    )
    for pair in leg_pairs:
        eq = pair.entry_quote
        mult = pair.leg.contract.multiplier
        assert eq.bid is not None and eq.ask is not None and eq.mid is not None and mult is not None
        spread = eq.ask - eq.bid
        scale = mult * pair.leg.quantity
        total_entry_spread += spread * scale
        total_entry_mid += eq.mid * scale
        if all_low_price_pass:
            assert low_price_threshold is not None and low_price_max_spread is not None
            if not (eq.mid < low_price_threshold and spread <= low_price_max_spread):
                all_low_price_pass = False

    entry_spread_pct = total_entry_spread / total_entry_mid
    if (
        max_entry_spread_pct is not None
        and entry_spread_pct > max_entry_spread_pct
        and not all_low_price_pass
    ):
        return TradeSimulationResult(
            accepted=False,
            quality_status=DataQualityStatus.REJECTED,
            rejection_reasons=(RejectionReason.SPREAD_EXCEEDS_COST_GATE,),
            notes=tuple(
                notes
                + [
                    f"Entry spread {entry_spread_pct:.4f} exceeds cost gate {max_entry_spread_pct:.4f}"
                ]
            ),
            legging_risk_flag=legging_risk_flag,
            entry_spread_pct=entry_spread_pct,
        )

    overall_quality = combine_quality_statuses(quality_statuses)
    scenarios: dict[FillScenario, ScenarioResult] = {}

    for scenario in (
        FillScenario.MID,
        FillScenario.P75,
        FillScenario.FULL,
        FillScenario.STRESS2X,
    ):
        entry_prices: dict[str, float] = {}
        exit_prices: dict[str, float] = {}
        gross_debit = 0.0
        gross_credit = 0.0

        for pair in leg_pairs:
            sym = pair.leg.contract.symbol
            mult = pair.leg.contract.multiplier
            assert mult is not None
            ep = fill_price_for_scenario(pair.entry_quote, is_buy=True, scenario=scenario)
            xp = fill_price_for_scenario(pair.exit_quote, is_buy=False, scenario=scenario)
            entry_prices[sym] = ep
            exit_prices[sym] = xp
            gross_debit += ep * mult * pair.leg.quantity
            gross_credit += xp * mult * pair.leg.quantity

        costs = _calculate_costs(
            cost_schedule,
            entry_notional=gross_debit,
            exit_notional=gross_credit,
            leg_pairs=leg_pairs,
            is_stock_option=is_stock_option,
            reaches_expiry=reaches_expiry,
            require_verified_nse_costs=require_verified_nse_costs,
        )

        net_entry = gross_debit + costs.entry_cost
        net_exit = gross_credit - costs.exit_cost
        net_pnl = net_exit - net_entry
        r_return = (net_exit - net_entry) / net_entry

        pnl_per_unit: float | None = None
        if spot_entry is not None and spot_exit is not None:
            abs_move = abs(spot_exit - spot_entry)
            if abs_move > 0.0:
                pnl_per_unit = net_pnl / abs_move

        gross_pnl = gross_credit - gross_debit
        u_eff, iv_eff, resid = _compute_attribution(
            leg_pairs,
            gross_pnl=gross_pnl,
            spot_entry=spot_entry,
            spot_exit=spot_exit,
        )

        scenarios[scenario] = ScenarioResult(
            scenario=scenario,
            entry_leg_prices=entry_prices,
            exit_leg_prices=exit_prices,
            gross_entry_debit=gross_debit,
            gross_exit_credit=gross_credit,
            costs=costs,
            net_entry_cost=net_entry,
            net_exit_value=net_exit,
            net_pnl=net_pnl,
            r_return=r_return,
            pnl_per_underlying_unit=pnl_per_unit,
            underlying_move_effect=u_eff,
            iv_change_effect=iv_eff,
            residual_effect=resid,
        )

    return TradeSimulationResult(
        accepted=True,
        quality_status=overall_quality,
        notes=tuple(notes),
        legging_risk_flag=legging_risk_flag,
        entry_spread_pct=entry_spread_pct,
        scenarios=scenarios,
    )
