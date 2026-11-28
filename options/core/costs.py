"""Explicit US and NSE option cost schedules (Sections 4, 6.6, and N2).

Design rules:
- Every cost component carries explicit ``source`` and ``verified_on`` metadata.
- Default schedules are explicitly UNVERIFIED placeholders until cross-checked
  against broker schedules / contract notes.
- Per N2, the NSE lane MUST NOT emit profitability results until every NSE cost
  component is verified against the chosen broker's contract note and signed.
- NSE stock options are physically settled at expiry; flag positions reaching expiry.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping


class UnverifiedCostScheduleError(ValueError):
    """Raised when profitability output is attempted on an unverified NSE schedule."""


@dataclass(frozen=True)
class CostComponent:
    """Single fee/tax component with provenance metadata."""

    name: str
    rate: float
    basis: str
    source: str
    verified_on: str | None = None

    def __post_init__(self) -> None:
        if self.rate < 0.0:
            raise ValueError(f"Cost component {self.name!r} rate must be >= 0, got {self.rate}")

    @property
    def is_verified(self) -> bool:
        return bool(
            self.verified_on
            and self.source
            and self.source.strip().lower() != "unverified_placeholder"
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "rate": self.rate,
            "basis": self.basis,
            "source": self.source,
            "verified_on": self.verified_on,
            "is_verified": self.is_verified,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> CostComponent:
        return cls(
            name=str(data["name"]),
            rate=float(data["rate"]),
            basis=str(data["basis"]),
            source=str(data["source"]),
            verified_on=(
                str(data["verified_on"]) if data.get("verified_on") is not None else None
            ),
        )


@dataclass(frozen=True)
class CostBreakdown:
    """Itemized non-spread round-trip transaction costs."""

    currency: str
    entry_cost: float
    exit_cost: float
    components: dict[str, float]
    all_verified: bool
    physical_settlement_risk: bool = False

    @property
    def total_cost(self) -> float:
        return self.entry_cost + self.exit_cost

    def to_dict(self) -> dict[str, Any]:
        return {
            "currency": self.currency,
            "entry_cost": self.entry_cost,
            "exit_cost": self.exit_cost,
            "total_cost": self.total_cost,
            "components": dict(self.components),
            "all_verified": self.all_verified,
            "physical_settlement_risk": self.physical_settlement_risk,
        }


@dataclass(frozen=True)
class UsCostSchedule:
    """US options commission and regulatory fee schedule (USD)."""

    commission_per_contract: CostComponent
    orf_and_exchange_per_contract: CostComponent
    sec_fee_sell_rate: CostComponent
    taf_sell_per_contract: CostComponent

    @property
    def all_components(self) -> tuple[CostComponent, ...]:
        return (
            self.commission_per_contract,
            self.orf_and_exchange_per_contract,
            self.sec_fee_sell_rate,
            self.taf_sell_per_contract,
        )

    @property
    def is_fully_verified(self) -> bool:
        return all(c.is_verified for c in self.all_components)

    def calculate_round_trip(
        self,
        entry_notional: float,
        exit_notional: float,
        *,
        total_contracts_per_side: int,
    ) -> CostBreakdown:
        """Compute itemized US round-trip fees for buying then selling options."""
        if total_contracts_per_side <= 0:
            raise ValueError("total_contracts_per_side must be > 0")
        if entry_notional < 0.0 or exit_notional < 0.0:
            raise ValueError("entry_notional and exit_notional must be >= 0")

        entry_comm = self.commission_per_contract.rate * total_contracts_per_side
        entry_orf = self.orf_and_exchange_per_contract.rate * total_contracts_per_side
        entry_total = entry_comm + entry_orf

        exit_comm = self.commission_per_contract.rate * total_contracts_per_side
        exit_orf = self.orf_and_exchange_per_contract.rate * total_contracts_per_side
        exit_sec = self.sec_fee_sell_rate.rate * exit_notional
        exit_taf = self.taf_sell_per_contract.rate * total_contracts_per_side
        exit_total = exit_comm + exit_orf + exit_sec + exit_taf

        return CostBreakdown(
            currency="USD",
            entry_cost=entry_total,
            exit_cost=exit_total,
            components={
                "entry_commission": entry_comm,
                "entry_orf_exchange": entry_orf,
                "exit_commission": exit_comm,
                "exit_orf_exchange": exit_orf,
                "exit_sec_fee": exit_sec,
                "exit_finra_taf": exit_taf,
            },
            all_verified=self.is_fully_verified,
            physical_settlement_risk=False,
        )


@dataclass(frozen=True)
class NseCostSchedule:
    """NSE options statutory and brokerage cost schedule (INR, Plan v3 N2).

    Every component carries ``source`` and ``verified_on``. Profitability output
    is refused unless every component is verified and the schedule is user-signed.
    """

    brokerage_per_order: CostComponent
    exchange_txn_rate: CostComponent
    stt_sell_rate: CostComponent
    stt_exercise_rate: CostComponent
    sebi_turnover_rate: CostComponent
    gst_rate: CostComponent
    stamp_duty_buy_rate: CostComponent
    signed_by_user: bool = False
    signed_on: str | None = None

    @property
    def all_components(self) -> tuple[CostComponent, ...]:
        return (
            self.brokerage_per_order,
            self.exchange_txn_rate,
            self.stt_sell_rate,
            self.stt_exercise_rate,
            self.sebi_turnover_rate,
            self.gst_rate,
            self.stamp_duty_buy_rate,
        )

    @property
    def unverified_components(self) -> tuple[str, ...]:
        return tuple(c.name for c in self.all_components if not c.is_verified)

    @property
    def is_fully_verified(self) -> bool:
        return (
            len(self.unverified_components) == 0
            and self.signed_by_user
            and bool(self.signed_on)
        )

    def require_verified_for_profitability(self) -> None:
        """Gate per N2: refuse NSE profitability output until verified & signed."""
        missing: list[str] = list(self.unverified_components)
        if not self.signed_by_user or not self.signed_on:
            missing.append("user_signature")
        if missing:
            raise UnverifiedCostScheduleError(
                "NSE cost schedule is not verified/signed for profitability output; "
                f"unverified items: {', '.join(missing)}"
            )

    def calculate_round_trip(
        self,
        entry_notional: float,
        exit_notional: float,
        *,
        entry_orders: int,
        exit_orders: int,
        exercised_intrinsic: float = 0.0,
        is_stock_option: bool = True,
        reaches_expiry: bool = False,
        require_verified: bool = False,
    ) -> CostBreakdown:
        """Compute itemized NSE round-trip costs (INR)."""
        if require_verified:
            self.require_verified_for_profitability()
        if entry_orders <= 0 or exit_orders < 0:
            raise ValueError("entry_orders must be > 0 and exit_orders >= 0")
        if entry_notional < 0.0 or exit_notional < 0.0 or exercised_intrinsic < 0.0:
            raise ValueError("Notionals and exercised_intrinsic must be >= 0")

        entry_brokerage = self.brokerage_per_order.rate * entry_orders
        entry_exchange = self.exchange_txn_rate.rate * entry_notional
        entry_sebi = self.sebi_turnover_rate.rate * entry_notional
        entry_gst = self.gst_rate.rate * (entry_brokerage + entry_exchange + entry_sebi)
        entry_stamp = self.stamp_duty_buy_rate.rate * entry_notional
        entry_total = entry_brokerage + entry_exchange + entry_sebi + entry_gst + entry_stamp

        exit_brokerage = self.brokerage_per_order.rate * exit_orders
        exit_exchange = self.exchange_txn_rate.rate * exit_notional
        exit_sebi = self.sebi_turnover_rate.rate * exit_notional
        exit_gst = self.gst_rate.rate * (exit_brokerage + exit_exchange + exit_sebi)
        exit_stt = self.stt_sell_rate.rate * exit_notional
        exercise_stt = self.stt_exercise_rate.rate * exercised_intrinsic
        exit_total = (
            exit_brokerage + exit_exchange + exit_sebi + exit_gst + exit_stt + exercise_stt
        )

        return CostBreakdown(
            currency="INR",
            entry_cost=entry_total,
            exit_cost=exit_total,
            components={
                "entry_brokerage": entry_brokerage,
                "entry_exchange_txn": entry_exchange,
                "entry_sebi": entry_sebi,
                "entry_gst": entry_gst,
                "entry_stamp_duty": entry_stamp,
                "exit_brokerage": exit_brokerage,
                "exit_exchange_txn": exit_exchange,
                "exit_sebi": exit_sebi,
                "exit_gst": exit_gst,
                "exit_stt_sell": exit_stt,
                "exit_stt_exercise": exercise_stt,
            },
            all_verified=self.is_fully_verified,
            physical_settlement_risk=bool(is_stock_option and reaches_expiry),
        )


def default_us_cost_schedule() -> UsCostSchedule:
    """Draft UNVERIFIED US placeholder schedule (verify against broker before live decisions)."""
    return UsCostSchedule(
        commission_per_contract=CostComponent(
            name="commission_per_contract",
            rate=0.65,
            basis="per_contract",
            source="unverified_placeholder",
            verified_on=None,
        ),
        orf_and_exchange_per_contract=CostComponent(
            name="orf_and_exchange_per_contract",
            rate=0.05,
            basis="per_contract",
            source="unverified_placeholder",
            verified_on=None,
        ),
        sec_fee_sell_rate=CostComponent(
            name="sec_fee_sell_rate",
            rate=0.0000278,
            basis="pct_of_sell_premium",
            source="unverified_placeholder",
            verified_on=None,
        ),
        taf_sell_per_contract=CostComponent(
            name="taf_sell_per_contract",
            rate=0.00279,
            basis="per_contract",
            source="unverified_placeholder",
            verified_on=None,
        ),
    )


def default_nse_cost_schedule() -> NseCostSchedule:
    """Draft UNVERIFIED NSE schedule (includes 0.15% sell STT effective 2026-04-01).

    Per N2, verify every line against the chosen broker's contract note and set
    ``verified_on``, ``signed_by_user=True``, and ``signed_on`` before any NSE
    profitability output.
    """
    return NseCostSchedule(
        brokerage_per_order=CostComponent(
            name="brokerage_per_order",
            rate=20.0,
            basis="per_order",
            source="unverified_placeholder",
            verified_on=None,
        ),
        exchange_txn_rate=CostComponent(
            name="exchange_txn_rate",
            rate=0.0003503,
            basis="pct_of_premium_turnover",
            source="unverified_placeholder",
            verified_on=None,
        ),
        stt_sell_rate=CostComponent(
            name="stt_sell_rate",
            rate=0.0015,  # 0.15% on option premium sold from April 1, 2026
            basis="pct_of_sell_premium",
            source="unverified_placeholder",
            verified_on=None,
        ),
        stt_exercise_rate=CostComponent(
            name="stt_exercise_rate",
            rate=0.00125,
            basis="pct_of_exercised_intrinsic",
            source="unverified_placeholder",
            verified_on=None,
        ),
        sebi_turnover_rate=CostComponent(
            name="sebi_turnover_rate",
            rate=0.000001,
            basis="pct_of_premium_turnover",
            source="unverified_placeholder",
            verified_on=None,
        ),
        gst_rate=CostComponent(
            name="gst_rate",
            rate=0.18,
            basis="pct_of_fees",
            source="unverified_placeholder",
            verified_on=None,
        ),
        stamp_duty_buy_rate=CostComponent(
            name="stamp_duty_buy_rate",
            rate=0.00003,
            basis="pct_of_buy_premium",
            source="unverified_placeholder",
            verified_on=None,
        ),
        signed_by_user=False,
        signed_on=None,
    )
