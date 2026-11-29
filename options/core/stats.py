"""Statistical evaluation, bootstrap CI, matched controls, and qualification (Section 6).

Rules:
- Section 6.1: Never mix strategy versions in one report.
- Section 6.2: Report full metric suite (win rate is information, never the gate).
- Section 6.3: Qualification judged strictly on FULL fills (+ STRESS2X > 0).
  Positive only at MID or P75 -> REJECTED.
  INDICATIVE data can never be better than PROVISIONAL.
- Section 5: Stats use VERIFIED and INDICATIVE only; DEGRADED is reported separately;
  REJECTED counts and rejection rate are reported alongside every result.
"""

from __future__ import annotations

import math
import random
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any, Callable, Mapping, Sequence

from options.core.data_quality import RejectionReason
from options.core.ledger import MixedVersionReportError
from options.core.types import DataQualityStatus, FillScenario, QualificationLevel

MIN_INTERPRETABLE_N: int = 30
NOT_INTERPRETABLE_LABEL: str = "n<30, not interpretable"

INDICATIVE_LIMITATION_NOTE = (
    "INDICATIVE DATA LIMITATION: Results include Alpaca indicative quotes, "
    "not exchange-grade OPRA/broker quotes. Directional evidence only; "
    "cannot exceed PROVISIONAL until confirmed on VERIFIED forward data."
)


@dataclass(frozen=True)
class BootstrapCI:
    """Seeded bootstrap confidence interval for the sample mean."""

    mean: float | None
    lower: float | None
    upper: float | None
    confidence: float
    one_sided_lower: bool
    n_resamples: int
    seed: int


@dataclass(frozen=True)
class TradeObservation:
    """Single strategy trade observation for statistical evaluation."""

    signal_id: str
    strategy_id: str
    strategy_version: str
    quality_status: DataQualityStatus
    scenario_returns: Mapping[FillScenario, float]
    timestamp: datetime
    rejection_reason: RejectionReason | None = None


@dataclass(frozen=True)
class ExperimentMetrics:
    """Complete Plan v3 Section 6.2 metrics bundle."""

    sample_size: int
    win_rate: float | None
    expectancy: float | None
    profit_factor: float | None
    average_loss: float | None
    tail_loss_p05: float | None
    worst_trade: float | None
    max_drawdown: float | None
    percentiles: dict[str, float]
    bootstrap_ci: BootstrapCI
    trade_frequency_per_month: float | None
    rejection_rate: float
    degraded_count: int
    rejected_counts_by_reason: dict[str, int]
    burn_in_count: int = 0

    @property
    def is_interpretable(self) -> bool:
        return self.sample_size >= MIN_INTERPRETABLE_N

    def render_summary(
        self, *, min_interpretable_n: int = MIN_INTERPRETABLE_N
    ) -> dict[str, Any]:
        """Render display metrics; any metric on n < min_interpretable_n renders guarded label."""
        n = self.sample_size
        pct = lambda v: f"{v * 100.0:+.2f}%"  # noqa: E731
        pct_u = lambda v: f"{v * 100.0:.2f}%"  # noqa: E731
        num = lambda v: f"{v:.2f}"  # noqa: E731

        return {
            "sample_size": n,
            "burn_in_count": self.burn_in_count,
            "win_rate": format_metric_guarded(
                self.win_rate, n=n, formatter=pct_u, min_interpretable_n=min_interpretable_n
            ),
            "expectancy": format_metric_guarded(
                self.expectancy, n=n, formatter=pct, min_interpretable_n=min_interpretable_n
            ),
            "profit_factor": format_metric_guarded(
                self.profit_factor, n=n, formatter=num, min_interpretable_n=min_interpretable_n
            ),
            "average_loss": format_metric_guarded(
                self.average_loss, n=n, formatter=pct, min_interpretable_n=min_interpretable_n
            ),
            "tail_loss_p05": format_metric_guarded(
                self.tail_loss_p05, n=n, formatter=pct, min_interpretable_n=min_interpretable_n
            ),
            "worst_trade": format_metric_guarded(
                self.worst_trade, n=n, formatter=pct, min_interpretable_n=min_interpretable_n
            ),
            "max_drawdown": format_metric_guarded(
                self.max_drawdown, n=n, formatter=pct_u, min_interpretable_n=min_interpretable_n
            ),
            "bootstrap_ci_lower": format_metric_guarded(
                self.bootstrap_ci.lower, n=n, formatter=pct, min_interpretable_n=min_interpretable_n
            ),
            "trade_frequency_per_month": format_metric_guarded(
                self.trade_frequency_per_month,
                n=n,
                formatter=num,
                min_interpretable_n=min_interpretable_n,
            ),
            "rejection_rate": f"{self.rejection_rate * 100.0:.1f}%",
            "degraded_count": self.degraded_count,
        }


def format_metric_guarded(
    value: float | None,
    *,
    n: int,
    formatter: Callable[[float], str],
    min_interpretable_n: int = MIN_INTERPRETABLE_N,
) -> str:
    """Format a statistical metric, guarding n < 30 as 'n<30, not interpretable'."""
    if n < min_interpretable_n:
        return NOT_INTERPRETABLE_LABEL
    if value is None:
        return "N/A"
    return formatter(value)


@dataclass(frozen=True)
class MatchedControlComparison:
    """Comparison of filtered signals against an unfiltered matched control set."""

    filtered_n: int
    control_n: int
    filtered_mean: float | None
    control_mean: float | None
    mean_diff: float | None
    diff_bootstrap_ci: BootstrapCI


@dataclass(frozen=True)
class QualificationReport:
    """Pre-registered qualification decision (Section 6.3)."""

    level: QualificationLevel
    reasons: tuple[str, ...]
    primary_metrics: ExperimentMetrics
    scenario_expectancies: dict[FillScenario, float | None]
    degraded_metrics: ExperimentMetrics | None
    data_quality_limitation: str | None
    burn_in_count: int = 0
    forward_start_date: date | None = None


def percentile(sorted_values: Sequence[float], q: float) -> float:
    """Linear-interpolation percentile for q in [0.0, 1.0]."""
    if not sorted_values:
        raise ValueError("Cannot compute percentile of empty sequence")
    if not 0.0 <= q <= 1.0:
        raise ValueError(f"Percentile q must be in [0, 1], got {q}")
    n = len(sorted_values)
    if n == 1:
        return sorted_values[0]
    pos = q * (n - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return sorted_values[lo]
    frac = pos - lo
    return sorted_values[lo] + frac * (sorted_values[hi] - sorted_values[lo])


def bootstrap_mean_ci(
    values: Sequence[float],
    *,
    confidence: float = 0.90,
    one_sided_lower: bool = True,
    n_resamples: int = 2000,
    seed: int = 42,
) -> BootstrapCI:
    """Deterministic seeded bootstrap confidence interval for the mean."""
    n = len(values)
    if n == 0:
        return BootstrapCI(
            mean=None,
            lower=None,
            upper=None,
            confidence=confidence,
            one_sided_lower=one_sided_lower,
            n_resamples=n_resamples,
            seed=seed,
        )
    sample_mean = sum(values) / n
    if n < 2:
        return BootstrapCI(
            mean=sample_mean,
            lower=None,
            upper=None,
            confidence=confidence,
            one_sided_lower=one_sided_lower,
            n_resamples=n_resamples,
            seed=seed,
        )

    rng = random.Random(seed)
    vals = list(values)
    boot_means: list[float] = []
    for _ in range(n_resamples):
        total = 0.0
        for _ in range(n):
            total += vals[rng.randrange(n)]
        boot_means.append(total / n)
    boot_means.sort()

    alpha = 1.0 - confidence
    if one_sided_lower:
        lower = percentile(boot_means, alpha)
        upper = None
    else:
        lower = percentile(boot_means, alpha / 2.0)
        upper = percentile(boot_means, 1.0 - alpha / 2.0)

    return BootstrapCI(
        mean=sample_mean,
        lower=lower,
        upper=upper,
        confidence=confidence,
        one_sided_lower=one_sided_lower,
        n_resamples=n_resamples,
        seed=seed,
    )


def max_drawdown_from_returns(
    returns: Sequence[float], *, risk_per_trade: float = 0.01
) -> float | None:
    """Max peak-to-trough drawdown on a paper equity curve risking ``risk_per_trade`` per trade."""
    if not returns:
        return None
    equity = 1.0
    peak = 1.0
    max_dd = 0.0
    for r in returns:
        equity *= max(0.0, 1.0 + risk_per_trade * r)
        if equity > peak:
            peak = equity
        if peak > 0.0:
            dd = (peak - equity) / peak
            if dd > max_dd:
                max_dd = dd
    return max_dd


def assert_single_strategy_version(observations: Sequence[TradeObservation]) -> None:
    """Refuse to mix multiple strategy versions in a single report (Section 6.1)."""
    versions = {(o.strategy_id, o.strategy_version) for o in observations}
    if len(versions) > 1:
        raise MixedVersionReportError(
            f"Report cannot span multiple strategy versions: {sorted(versions)}"
        )


def compute_experiment_metrics(
    returns: Sequence[float],
    *,
    timestamps: Sequence[datetime] = (),
    rejected_reasons: Sequence[RejectionReason] = (),
    degraded_count: int = 0,
    burn_in_count: int = 0,
    confidence: float = 0.90,
    one_sided_lower: bool = True,
    n_resamples: int = 2000,
    seed: int = 42,
    risk_per_trade: float = 0.01,
) -> ExperimentMetrics:
    """Compute all Section 6.2 metrics for a return series."""
    n = len(returns)
    rejected_count = len(rejected_reasons)
    total_attempts = n + degraded_count + rejected_count
    rejection_rate = (rejected_count / total_attempts) if total_attempts > 0 else 0.0
    reason_counts = Counter(r.value for r in rejected_reasons)

    boot = bootstrap_mean_ci(
        returns,
        confidence=confidence,
        one_sided_lower=one_sided_lower,
        n_resamples=n_resamples,
        seed=seed,
    )

    if n == 0:
        return ExperimentMetrics(
            sample_size=0,
            win_rate=None,
            expectancy=None,
            profit_factor=None,
            average_loss=None,
            tail_loss_p05=None,
            worst_trade=None,
            max_drawdown=None,
            percentiles={},
            bootstrap_ci=boot,
            trade_frequency_per_month=None,
            rejection_rate=rejection_rate,
            degraded_count=degraded_count,
            rejected_counts_by_reason=dict(sorted(reason_counts.items())),
            burn_in_count=burn_in_count,
        )

    sorted_r = sorted(returns)
    wins = [r for r in returns if r > 0.0]
    losses = [r for r in returns if r < 0.0]
    win_rate = len(wins) / n
    expectancy = sum(returns) / n

    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))
    if gross_loss > 0.0:
        profit_factor = gross_profit / gross_loss
    elif gross_profit > 0.0:
        profit_factor = math.inf
    else:
        profit_factor = 0.0

    avg_loss = (sum(losses) / len(losses)) if losses else 0.0
    pcts = {
        "p05": percentile(sorted_r, 0.05),
        "p25": percentile(sorted_r, 0.25),
        "p50": percentile(sorted_r, 0.50),
        "p75": percentile(sorted_r, 0.75),
        "p95": percentile(sorted_r, 0.95),
    }

    freq_per_month: float | None = None
    if len(timestamps) >= 2:
        span_days = (max(timestamps) - min(timestamps)).total_seconds() / 86400.0
        if span_days > 0.0:
            freq_per_month = n / (span_days / 30.4375)

    return ExperimentMetrics(
        sample_size=n,
        win_rate=win_rate,
        expectancy=expectancy,
        profit_factor=profit_factor,
        average_loss=avg_loss,
        tail_loss_p05=pcts["p05"],
        worst_trade=sorted_r[0],
        max_drawdown=max_drawdown_from_returns(returns, risk_per_trade=risk_per_trade),
        percentiles=pcts,
        bootstrap_ci=boot,
        trade_frequency_per_month=freq_per_month,
        rejection_rate=rejection_rate,
        degraded_count=degraded_count,
        rejected_counts_by_reason=dict(sorted(reason_counts.items())),
        burn_in_count=burn_in_count,
    )


def compare_matched_control(
    filtered_returns: Sequence[float],
    control_returns: Sequence[float],
    *,
    confidence: float = 0.90,
    one_sided_lower: bool = True,
    n_resamples: int = 2000,
    seed: int = 42,
) -> MatchedControlComparison:
    """Compare filtered strategy returns vs unfiltered matched control returns."""
    nf = len(filtered_returns)
    nc = len(control_returns)
    if nf == 0 or nc == 0:
        return MatchedControlComparison(
            filtered_n=nf,
            control_n=nc,
            filtered_mean=(sum(filtered_returns) / nf) if nf else None,
            control_mean=(sum(control_returns) / nc) if nc else None,
            mean_diff=None,
            diff_bootstrap_ci=BootstrapCI(
                mean=None,
                lower=None,
                upper=None,
                confidence=confidence,
                one_sided_lower=one_sided_lower,
                n_resamples=n_resamples,
                seed=seed,
            ),
        )

    f_mean = sum(filtered_returns) / nf
    c_mean = sum(control_returns) / nc
    diff = f_mean - c_mean

    rng = random.Random(seed)
    f_vals = list(filtered_returns)
    c_vals = list(control_returns)
    boot_diffs: list[float] = []
    for _ in range(n_resamples):
        fm = sum(f_vals[rng.randrange(nf)] for _ in range(nf)) / nf
        cm = sum(c_vals[rng.randrange(nc)] for _ in range(nc)) / nc
        boot_diffs.append(fm - cm)
    boot_diffs.sort()

    alpha = 1.0 - confidence
    lower = percentile(boot_diffs, alpha if one_sided_lower else alpha / 2.0)
    upper = None if one_sided_lower else percentile(boot_diffs, 1.0 - alpha / 2.0)

    return MatchedControlComparison(
        filtered_n=nf,
        control_n=nc,
        filtered_mean=f_mean,
        control_mean=c_mean,
        mean_diff=diff,
        diff_bootstrap_ci=BootstrapCI(
            mean=diff,
            lower=lower,
            upper=upper,
            confidence=confidence,
            one_sided_lower=one_sided_lower,
            n_resamples=n_resamples,
            seed=seed,
        ),
    )


def evaluate_qualification(
    observations: Sequence[TradeObservation],
    *,
    extra_rejected_reasons: Sequence[RejectionReason] = (),
    forward_start_date: date | None = None,
    min_events: int = 100,
    confidence: float = 0.90,
    n_resamples: int = 2000,
    seed: int = 42,
) -> QualificationReport:
    """Apply pre-registered Plan v3 Section 6.3 & 6.5 qualification rules.

    Any observation captured strictly before ``forward_start_date`` is excluded from
    every qualification statistic and reported as ``burn_in_count`` only.
    """
    assert_single_strategy_version(observations)

    usable: list[TradeObservation] = []
    degraded: list[TradeObservation] = []
    rejected_reasons: list[RejectionReason] = list(extra_rejected_reasons)
    burn_in_count = 0

    for obs in observations:
        if forward_start_date is not None:
            obs_date = (
                obs.timestamp.astimezone(timezone.utc).date()
                if obs.timestamp.tzinfo is not None
                else obs.timestamp.date()
            )
            if obs_date < forward_start_date:
                burn_in_count += 1
                continue

        if obs.quality_status in {DataQualityStatus.VERIFIED, DataQualityStatus.INDICATIVE}:
            usable.append(obs)
        elif obs.quality_status == DataQualityStatus.DEGRADED:
            degraded.append(obs)
        else:
            rejected_reasons.append(
                obs.rejection_reason or RejectionReason.MISSING_BID_OR_ASK
            )

    full_returns = [o.scenario_returns[FillScenario.FULL] for o in usable]
    usable_ts = [o.timestamp for o in usable]

    primary_metrics = compute_experiment_metrics(
        full_returns,
        timestamps=usable_ts,
        rejected_reasons=rejected_reasons,
        degraded_count=len(degraded),
        burn_in_count=burn_in_count,
        confidence=confidence,
        one_sided_lower=True,
        n_resamples=n_resamples,
        seed=seed,
    )

    degraded_metrics: ExperimentMetrics | None = None
    if degraded:
        degraded_metrics = compute_experiment_metrics(
            [o.scenario_returns[FillScenario.FULL] for o in degraded],
            timestamps=[o.timestamp for o in degraded],
            confidence=confidence,
            one_sided_lower=True,
            n_resamples=n_resamples,
            seed=seed,
        )

    scenario_expectancies: dict[FillScenario, float | None] = {}
    for sc in (FillScenario.MID, FillScenario.P75, FillScenario.FULL, FillScenario.STRESS2X):
        vals = [o.scenario_returns[sc] for o in usable if sc in o.scenario_returns]
        scenario_expectancies[sc] = (sum(vals) / len(vals)) if vals else None

    full_mean = scenario_expectancies[FillScenario.FULL]
    stress_mean = scenario_expectancies[FillScenario.STRESS2X]
    mid_mean = scenario_expectancies[FillScenario.MID]
    p75_mean = scenario_expectancies[FillScenario.P75]

    positive_only_at_mid_or_p75 = (
        (mid_mean is not None and mid_mean > 0.0)
        or (p75_mean is not None and p75_mean > 0.0)
    ) and (full_mean is None or full_mean <= 0.0)

    has_indicative = any(
        o.quality_status == DataQualityStatus.INDICATIVE for o in usable
    )
    limitation = INDICATIVE_LIMITATION_NOTE if has_indicative else None

    if primary_metrics.sample_size < min_events:
        if positive_only_at_mid_or_p75:
            return QualificationReport(
                level=QualificationLevel.REJECTED,
                reasons=(
                    "positive_only_at_mid_or_p75",
                    f"insufficient_sample_size ({primary_metrics.sample_size} < {min_events})",
                ),
                primary_metrics=primary_metrics,
                scenario_expectancies=scenario_expectancies,
                degraded_metrics=degraded_metrics,
                data_quality_limitation=limitation,
                burn_in_count=burn_in_count,
                forward_start_date=forward_start_date,
            )
        return QualificationReport(
            level=QualificationLevel.INSUFFICIENT_DATA,
            reasons=(
                f"insufficient_sample_size ({primary_metrics.sample_size} < {min_events})",
            ),
            primary_metrics=primary_metrics,
            scenario_expectancies=scenario_expectancies,
            degraded_metrics=degraded_metrics,
            data_quality_limitation=limitation,
            burn_in_count=burn_in_count,
            forward_start_date=forward_start_date,
        )

    fail_reasons: list[str] = []
    if full_mean is None or full_mean <= 0.0:
        fail_reasons.append("full_expectancy_not_positive")
    if (
        primary_metrics.bootstrap_ci.lower is None
        or primary_metrics.bootstrap_ci.lower <= 0.0
    ):
        fail_reasons.append("full_bootstrap_lower_bound_not_positive")
    if stress_mean is None or stress_mean <= 0.0:
        fail_reasons.append("stress2x_expectancy_not_positive")
    if positive_only_at_mid_or_p75:
        fail_reasons.append("positive_only_at_mid_or_p75")

    if fail_reasons:
        return QualificationReport(
            level=QualificationLevel.REJECTED,
            reasons=tuple(fail_reasons),
            primary_metrics=primary_metrics,
            scenario_expectancies=scenario_expectancies,
            degraded_metrics=degraded_metrics,
            data_quality_limitation=limitation,
            burn_in_count=burn_in_count,
            forward_start_date=forward_start_date,
        )

    if has_indicative:
        return QualificationReport(
            level=QualificationLevel.PROVISIONAL,
            reasons=("passed_on_indicative_data_requires_verified_forward_confirmation",),
            primary_metrics=primary_metrics,
            scenario_expectancies=scenario_expectancies,
            degraded_metrics=degraded_metrics,
            data_quality_limitation=limitation,
            burn_in_count=burn_in_count,
            forward_start_date=forward_start_date,
        )

    return QualificationReport(
        level=QualificationLevel.QUALIFIED,
        reasons=("passed_full_and_stress2x_on_verified_data",),
        primary_metrics=primary_metrics,
        scenario_expectancies=scenario_expectancies,
        degraded_metrics=degraded_metrics,
        data_quality_limitation=None,
        burn_in_count=burn_in_count,
        forward_start_date=forward_start_date,
    )
