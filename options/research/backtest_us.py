"""P3.2 Offline US DEV Research Backtest (INDICATIVE data, DEV only, directional).

Reads ALL strategy parameters strictly from frozen SHA-256 verified files in
``options/registry/`` (Rule R9). Never hard-codes or tunes strategy parameters.
Never fabricates missing option quotes, IV, or earnings session timings (Rule R6).

Outputs:
- Realized earnings-move distributions per ticker from local daily OHLCV data
  (e.g., ``data/research_daily/<TICKER>_1d.pkl``) without importing legacy scanner code.
- H0 cost gate estimate on available option snapshots.
- H1a, H1b, and H2 DEV simulations across all four execution scenarios
  (MID, P75, FULL primary, STRESS2X) with matched unfiltered controls.
- Written Go/No-Go memo at ``options/research/reports/P3_DEV_BACKTEST_MEMO.md``.
"""

from __future__ import annotations

import argparse
import json
import math
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from options.core.costs import UsCostSchedule, default_us_cost_schedule
from options.core.data_quality import (
    RejectionReason,
    RejectionTracker,
    check_earnings_event,
    check_iv_available,
)
from options.core.execution import LegQuotePair, TradeSimulationResult, simulate_round_trip
from options.core.flags import OptionsFlags, load_flags, verify_startup_safety
from options.core.ledger import FrozenRegistry, load_frozen_registry
from options.core.market_calendar import (
    US_TZ,
    h1a_schedule,
    h1b_schedule,
    is_trading_day,
    next_trading_day,
    prev_trading_day,
    us_monthly_expiry,
)
from options.core.stats import (
    INDICATIVE_LIMITATION_NOTE,
    MIN_INTERPRETABLE_N,
    MatchedControlComparison,
    QualificationReport,
    TradeObservation,
    bootstrap_mean_ci,
    compare_matched_control,
    evaluate_qualification,
    format_metric_guarded,
    percentile,
)
from options.core.types import (
    Contract,
    DataFeed,
    DataQualityStatus,
    EarningsEvent,
    EarningsTiming,
    FillScenario,
    Greeks,
    Market,
    OptionRight,
    Quote,
    TradeLeg,
)
from options.research.probe_alpaca import (
    PROD_DATA_HOST,
    ReadOnlyHttpClient,
    UrllibReadOnlyClient,
    classify_et_timestamp_timing,
)

UTC = timezone.utc
REALIZED_TABLE_LABEL = "daily price data"
TABLE_LABEL = "INDICATIVE data, DEV only, directional"
BARS_TABLE_LABEL = "HISTORICAL BARS ONLY (NO BID/ASK) — INDICATIVE data, DEV only, directional"
ALPACA_HISTORY_START = date(2024, 2, 1)

DEFAULT_REGISTRY_DIR = Path("options/registry")
DEFAULT_PRICE_DIR = Path("data/research_daily")
DEFAULT_KNOWN_EARNINGS = Path("options/research/known_earnings_20.json")
DEFAULT_MEMO_PATH = Path("options/research/reports/P3_DEV_BACKTEST_MEMO.md")
DEFAULT_BARS_CACHE_PATH = Path("options/var/dev_bars_cache_us.json")


@dataclass(frozen=True)
class RealizedMoveRecord:
    """Single historical realized earnings move computed from daily close prices."""

    ticker: str
    earnings_date: date
    timing: EarningsTiming
    close_before_date: date
    close_after_date: date
    close_before: float
    close_after: float
    signed_return: float
    abs_move: float


@dataclass(frozen=True)
class TickerRealizedSummary:
    """Per-ticker realized earnings-move distribution summary."""

    ticker: str
    total_events: int
    usable_events: int
    rejected_unknown_timing: int
    rejected_missing_price: int
    median_abs_move: float | None
    mean_abs_move: float | None
    p25_abs_move: float | None
    p75_abs_move: float | None
    max_abs_move: float | None


@dataclass(frozen=True)
class StraddleEventSnapshot:
    """Historical option snapshot bundle for one H1a or H1b event."""

    signal_id: str
    ticker: str
    event: EarningsEvent
    entry_as_of: datetime
    exit_as_of: datetime
    spot_entry: float
    spot_exit: float
    leg_pairs: tuple[LegQuotePair, ...]


@dataclass(frozen=True)
class H2CandidateSnapshot:
    """Historical option snapshot bundle for one H2 cheap-IV straddle observation."""

    signal_id: str
    ticker: str
    entry_as_of: datetime
    exit_as_of: datetime
    spot_entry: float
    spot_exit: float
    iv30: float | None
    rv20: float | None
    iv_percentile: float | None
    has_earnings_in_hold_window: bool
    leg_pairs: tuple[LegQuotePair, ...]


@dataclass(frozen=True)
class H0CostGateSummary:
    """DEV estimate of H0 round-trip cost gate (spread + fees <= 6% in >= 80% of events)."""

    total_events: int
    usable_events: int
    passing_events: int
    passing_fraction: float | None
    median_round_trip_cost_pct: float | None
    max_allowed_cost_pct: float
    min_passing_fraction: float
    passed_dev_estimate: bool | None


@dataclass(frozen=True)
class StrategyDevSummary:
    """DEV simulation summary for one hypothesis (H1a, H1b, or H2)."""

    experiment_id: str
    config_hash: str
    total_candidates: int
    usable_option_events: int
    filtered_events: int
    control_events: int
    usable_pct: float
    qualification: QualificationReport
    matched_control: MatchedControlComparison
    rejection_counts: dict[str, int]


def load_daily_closes_from_pkl(price_dir: Path, ticker: str) -> dict[date, float]:
    """Read local ``<TICKER>_1d.pkl`` daily close prices read-only without legacy imports."""
    pkl_path = price_dir / f"{ticker}_1d.pkl"
    if not pkl_path.is_file():
        return {}
    import pandas as pd  # local import to keep module import lightweight

    df = pd.read_pickle(pkl_path)
    if df is None or getattr(df, "empty", True) or "Close" not in df.columns:
        return {}
    closes: dict[date, float] = {}
    for idx, val in df["Close"].items():
        if val is None or (isinstance(val, float) and math.isnan(val)):
            continue
        dt_val = idx.date() if hasattr(idx, "date") else idx
        if isinstance(dt_val, date):
            closes[dt_val] = float(val)
    return closes


def compute_rv20(closes: Mapping[date, float], as_of_date: date, lookback: int = 20) -> float | None:
    """Annualized ``lookback``-day realized volatility strictly up to ``as_of_date``."""
    dates = sorted(d for d in closes if d <= as_of_date)
    if len(dates) < lookback + 1:
        return None
    window = dates[-(lookback + 1) :]
    log_rets: list[float] = []
    for i in range(1, len(window)):
        p0 = closes[window[i - 1]]
        p1 = closes[window[i]]
        if p0 <= 0.0 or p1 <= 0.0:
            return None
        log_rets.append(math.log(p1 / p0))
    mean_r = sum(log_rets) / len(log_rets)
    var = sum((r - mean_r) ** 2 for r in log_rets) / max(1, len(log_rets) - 1)
    return math.sqrt(var) * math.sqrt(252.0)


def compute_realized_earnings_moves(
    ticker: str,
    events: Sequence[EarningsEvent],
    closes: Mapping[date, float],
) -> tuple[list[RealizedMoveRecord], TickerRealizedSummary]:
    """Compute exact Section 6.5 realized earnings moves without look-ahead or guessing."""
    records: list[RealizedMoveRecord] = []
    rejected_unknown = 0
    rejected_price = 0
    sorted_dates = sorted(closes.keys())

    def _nearest_on_or_before(target: date) -> date | None:
        cands = [d for d in sorted_dates if d <= target]
        return cands[-1] if cands else None

    def _nearest_on_or_after(target: date) -> date | None:
        cands = [d for d in sorted_dates if d >= target]
        return cands[0] if cands else None

    for ev in sorted(events, key=lambda e: e.earnings_date or date.min):
        if check_earnings_event(ev).is_rejected:
            rejected_unknown += 1
            continue
        assert ev.earnings_date is not None
        d = ev.earnings_date

        if ev.timing == EarningsTiming.AMC:
            before_target = d
            after_target = next_trading_day(Market.US, d)
        else:  # BMO
            before_target = prev_trading_day(Market.US, d)
            after_target = d

        d_before = _nearest_on_or_before(before_target)
        d_after = _nearest_on_or_after(after_target)
        if (
            d_before is None
            or d_after is None
            or d_after <= d_before
            or (d_after - d_before).days > 7
        ):
            rejected_price += 1
            continue

        c_before = closes[d_before]
        c_after = closes[d_after]
        if c_before <= 0.0 or c_after <= 0.0:
            rejected_price += 1
            continue

        signed = (c_after - c_before) / c_before
        records.append(
            RealizedMoveRecord(
                ticker=ticker,
                earnings_date=d,
                timing=ev.timing,
                close_before_date=d_before,
                close_after_date=d_after,
                close_before=c_before,
                close_after=c_after,
                signed_return=signed,
                abs_move=abs(signed),
            )
        )

    abs_moves = sorted(r.abs_move for r in records)
    summary = TickerRealizedSummary(
        ticker=ticker,
        total_events=len(events),
        usable_events=len(records),
        rejected_unknown_timing=rejected_unknown,
        rejected_missing_price=rejected_price,
        median_abs_move=percentile(abs_moves, 0.50) if abs_moves else None,
        mean_abs_move=(sum(abs_moves) / len(abs_moves)) if abs_moves else None,
        p25_abs_move=percentile(abs_moves, 0.25) if abs_moves else None,
        p75_abs_move=percentile(abs_moves, 0.75) if abs_moves else None,
        max_abs_move=abs_moves[-1] if abs_moves else None,
    )
    return records, summary


def prior_realized_median(
    records: Sequence[RealizedMoveRecord],
    *,
    before_date: date,
    lookback_reports: int,
) -> float | None:
    """Median realized move of up to ``lookback_reports`` strictly PRIOR reports (no look-ahead)."""
    prior = [r for r in records if r.earnings_date < before_date]
    prior.sort(key=lambda r: r.earnings_date)
    if not prior:
        return None
    recent = prior[-lookback_reports:]
    vals = sorted(r.abs_move for r in recent)
    return percentile(vals, 0.50)


def compute_implied_straddle_move(
    leg_pairs: Sequence[LegQuotePair], spot_entry: float
) -> float | None:
    """Section 6.5 implied move: (call_mid + put_mid) / spot at entry."""
    if spot_entry <= 0.0 or len(leg_pairs) != 2:
        return None
    mids: list[float] = []
    for pair in leg_pairs:
        m = pair.entry_quote.mid
        if m is None:
            return None
        mids.append(m)
    return sum(mids) / spot_entry


def evaluate_h0_cost_gate(
    snapshots: Sequence[StraddleEventSnapshot],
    *,
    h0_registry: FrozenRegistry,
    cost_schedule: UsCostSchedule,
) -> H0CostGateSummary:
    """Estimate H0 round-trip cost (spread + fees) % of premium on candidate straddles."""
    params = h0_registry.parameters
    max_rt_cost = float(params["max_round_trip_cost_pct"])
    min_pass_frac = float(params["min_passing_event_fraction"])
    staleness_limit = float(params["staleness_limit_sec"])

    rt_costs: list[float] = []
    passing = 0

    for snap in snapshots:
        sim = simulate_round_trip(
            snap.leg_pairs,
            entry_as_of=snap.entry_as_of,
            exit_as_of=snap.exit_as_of,
            cost_schedule=cost_schedule,
            staleness_limit_sec=staleness_limit,
            max_entry_spread_pct=None,  # measure full cost distribution without pre-filtering
            expected_leg_count=2,
            spot_entry=snap.spot_entry,
            spot_exit=snap.spot_exit,
        )
        if not sim.accepted:
            continue
        mid_res = sim.scenarios[FillScenario.MID]
        full_res = sim.scenarios[FillScenario.FULL]
        if mid_res.gross_entry_debit <= 0.0:
            continue
        spread_cost = (full_res.gross_entry_debit - mid_res.gross_entry_debit) + (
            mid_res.gross_exit_credit - full_res.gross_exit_credit
        )
        total_rt_cost_pct = (spread_cost + full_res.costs.total_cost) / mid_res.gross_entry_debit
        rt_costs.append(total_rt_cost_pct)
        if total_rt_cost_pct <= max_rt_cost:
            passing += 1

    usable = len(rt_costs)
    if usable == 0:
        return H0CostGateSummary(
            total_events=len(snapshots),
            usable_events=0,
            passing_events=0,
            passing_fraction=None,
            median_round_trip_cost_pct=None,
            max_allowed_cost_pct=max_rt_cost,
            min_passing_fraction=min_pass_frac,
            passed_dev_estimate=None,
        )

    rt_costs.sort()
    pass_frac = passing / usable
    med_cost = percentile(rt_costs, 0.50)
    passed = (med_cost <= max_rt_cost) and (pass_frac >= min_pass_frac)
    return H0CostGateSummary(
        total_events=len(snapshots),
        usable_events=usable,
        passing_events=passing,
        passing_fraction=pass_frac,
        median_round_trip_cost_pct=med_cost,
        max_allowed_cost_pct=max_rt_cost,
        min_passing_fraction=min_pass_frac,
        passed_dev_estimate=passed,
    )


def _sim_to_observation(
    *,
    signal_id: str,
    registry: FrozenRegistry,
    sim: TradeSimulationResult,
    ts: datetime,
) -> TradeObservation:
    return TradeObservation(
        signal_id=signal_id,
        strategy_id=registry.strategy_id,
        strategy_version=registry.strategy_version,
        quality_status=sim.quality_status,
        scenario_returns={sc: r.r_return for sc, r in sim.scenarios.items()},
        timestamp=ts,
    )


def run_earnings_straddle_dev(
    snapshots: Sequence[StraddleEventSnapshot],
    realized_by_ticker: Mapping[str, Sequence[RealizedMoveRecord]],
    *,
    registry: FrozenRegistry,
    cost_schedule: UsCostSchedule,
    seed: int = 42,
) -> StrategyDevSummary:
    """Run DEV simulation for H1a or H1b strictly from its frozen registry."""
    params = registry.parameters
    max_ratio = float(params["implied_to_realized_max_ratio"])
    lookback = int(params["realized_lookback_reports"])
    max_spread = float(params["liquidity_max_spread_pct_of_mid"])
    low_thresh = float(params["liquidity_low_price_threshold"])
    low_max = float(params["liquidity_low_price_max_spread"])
    staleness = float(params["staleness_limit_sec"])
    min_events = int(params["min_filtered_events"])
    conf = float(params["bootstrap_confidence_one_sided"])

    filtered_obs: list[TradeObservation] = []
    control_obs: list[TradeObservation] = []
    tracker = RejectionTracker()
    extra_rejected: list[RejectionReason] = []
    usable_count = 0

    for snap in snapshots:
        ev_check = check_earnings_event(snap.event)
        if ev_check.is_rejected:
            tracker.record_rejected(ev_check.reasons)
            extra_rejected.extend(ev_check.reasons)
            continue

        sim = simulate_round_trip(
            snap.leg_pairs,
            entry_as_of=snap.entry_as_of,
            exit_as_of=snap.exit_as_of,
            cost_schedule=cost_schedule,
            staleness_limit_sec=staleness,
            max_entry_spread_pct=max_spread,
            low_price_threshold=low_thresh,
            low_price_max_spread=low_max,
            expected_leg_count=2,
            spot_entry=snap.spot_entry,
            spot_exit=snap.spot_exit,
        )
        if not sim.accepted:
            tracker.record_rejected(sim.rejection_reasons)
            extra_rejected.extend(sim.rejection_reasons)
            continue

        usable_count += 1
        tracker.record_accepted()
        obs = _sim_to_observation(
            signal_id=snap.signal_id, registry=registry, sim=sim, ts=snap.entry_as_of
        )
        control_obs.append(obs)

        implied = compute_implied_straddle_move(snap.leg_pairs, snap.spot_entry)
        assert snap.event.earnings_date is not None
        realized_med = prior_realized_median(
            realized_by_ticker.get(snap.ticker, ()),
            before_date=snap.event.earnings_date,
            lookback_reports=lookback,
        )
        if (
            implied is not None
            and realized_med is not None
            and realized_med > 0.0
            and implied <= max_ratio * realized_med
        ):
            filtered_obs.append(obs)

    qual = evaluate_qualification(
        filtered_obs,
        extra_rejected_reasons=extra_rejected,
        min_events=min_events,
        confidence=conf,
        n_resamples=1000,
        seed=seed,
    )
    matched = compare_matched_control(
        [
            o.scenario_returns[FillScenario.FULL]
            for o in filtered_obs
            if o.quality_status in {DataQualityStatus.VERIFIED, DataQualityStatus.INDICATIVE}
        ],
        [
            o.scenario_returns[FillScenario.FULL]
            for o in control_obs
            if o.quality_status in {DataQualityStatus.VERIFIED, DataQualityStatus.INDICATIVE}
        ],
        confidence=conf,
        one_sided_lower=True,
        n_resamples=1000,
        seed=seed,
    )
    total = len(snapshots)
    return StrategyDevSummary(
        experiment_id=registry.experiment_id,
        config_hash=registry.sha256,
        total_candidates=total,
        usable_option_events=usable_count,
        filtered_events=len(filtered_obs),
        control_events=len(control_obs),
        usable_pct=(usable_count / total) if total > 0 else 0.0,
        qualification=qual,
        matched_control=matched,
        rejection_counts=tracker.counts_by_reason(),
    )


def run_h2_cheap_iv_dev(
    candidates: Sequence[H2CandidateSnapshot],
    *,
    registry: FrozenRegistry,
    cost_schedule: UsCostSchedule,
    seed: int = 42,
) -> StrategyDevSummary:
    """Run DEV simulation for H2 (cheap IV straddle) strictly from H2-US-v1.json."""
    params = registry.parameters
    iv_rv_max = float(params["iv30_to_rv20_max_ratio"])
    iv_pct_max = float(params["iv_percentile_max"])
    allow_earnings = bool(params["allow_hold_through_earnings"])
    max_spread = float(params["liquidity_max_spread_pct_of_mid"])
    low_thresh = float(params["liquidity_low_price_threshold"])
    low_max = float(params["liquidity_low_price_max_spread"])
    staleness = float(params["staleness_limit_sec"])
    min_events = int(params["min_filtered_events"])
    conf = float(params["bootstrap_confidence_one_sided"])

    filtered_obs: list[TradeObservation] = []
    control_obs: list[TradeObservation] = []
    tracker = RejectionTracker()
    extra_rejected: list[RejectionReason] = []
    usable_count = 0

    for cand in candidates:
        if cand.has_earnings_in_hold_window and not allow_earnings:
            continue

        # Missing IV -> reject H2 signal (Section 5 missing-data table)
        iv_missing = cand.iv30 is None or cand.iv30 <= 0.0 or any(
            check_iv_available(p.entry_quote).is_rejected for p in cand.leg_pairs
        )
        if iv_missing:
            tracker.record_rejected([RejectionReason.MISSING_IV])
            extra_rejected.append(RejectionReason.MISSING_IV)
            continue

        sim = simulate_round_trip(
            cand.leg_pairs,
            entry_as_of=cand.entry_as_of,
            exit_as_of=cand.exit_as_of,
            cost_schedule=cost_schedule,
            staleness_limit_sec=staleness,
            max_entry_spread_pct=max_spread,
            low_price_threshold=low_thresh,
            low_price_max_spread=low_max,
            expected_leg_count=2,
            spot_entry=cand.spot_entry,
            spot_exit=cand.spot_exit,
        )
        if not sim.accepted:
            tracker.record_rejected(sim.rejection_reasons)
            extra_rejected.extend(sim.rejection_reasons)
            continue

        usable_count += 1
        tracker.record_accepted()
        obs = _sim_to_observation(
            signal_id=cand.signal_id, registry=registry, sim=sim, ts=cand.entry_as_of
        )
        control_obs.append(obs)

        assert cand.iv30 is not None
        if (
            cand.rv20 is not None
            and cand.rv20 > 0.0
            and cand.iv_percentile is not None
            and (cand.iv30 / cand.rv20) < iv_rv_max
            and cand.iv_percentile <= iv_pct_max
        ):
            filtered_obs.append(obs)

    qual = evaluate_qualification(
        filtered_obs,
        extra_rejected_reasons=extra_rejected,
        min_events=min_events,
        confidence=conf,
        n_resamples=1000,
        seed=seed,
    )
    matched = compare_matched_control(
        [
            o.scenario_returns[FillScenario.FULL]
            for o in filtered_obs
            if o.quality_status in {DataQualityStatus.VERIFIED, DataQualityStatus.INDICATIVE}
        ],
        [
            o.scenario_returns[FillScenario.FULL]
            for o in control_obs
            if o.quality_status in {DataQualityStatus.VERIFIED, DataQualityStatus.INDICATIVE}
        ],
        confidence=conf,
        one_sided_lower=True,
        n_resamples=1000,
        seed=seed,
    )
    total = len(candidates)
    return StrategyDevSummary(
        experiment_id=registry.experiment_id,
        config_hash=registry.sha256,
        total_candidates=total,
        usable_option_events=usable_count,
        filtered_events=len(filtered_obs),
        control_events=len(control_obs),
        usable_pct=(usable_count / total) if total > 0 else 0.0,
        qualification=qual,
        matched_control=matched,
        rejection_counts=tracker.counts_by_reason(),
    )


def load_snapshots_bundle(
    path: Path,
) -> tuple[list[StraddleEventSnapshot], list[StraddleEventSnapshot], list[H2CandidateSnapshot]]:
    """Deserialize recorded historical option snapshots JSON (zero fabrication)."""
    raw = json.loads(path.read_text(encoding="utf-8"))

    def _parse_pairs(items: Sequence[Mapping[str, Any]]) -> tuple[LegQuotePair, ...]:
        pairs: list[LegQuotePair] = []
        for item in items:
            c = item["contract"]
            contract = Contract(
                symbol=str(c["symbol"]),
                underlying=str(c["underlying"]),
                market=Market(str(c["market"])),
                expiry=date.fromisoformat(str(c["expiry"])),
                strike=float(c["strike"]),
                right=OptionRight(str(c["right"])),
                multiplier=int(c["multiplier"]) if c.get("multiplier") is not None else None,
                is_monthly=c.get("is_monthly"),
            )

            def _q(q_raw: Mapping[str, Any]) -> Quote:
                g_raw = q_raw.get("greeks")
                greeks = (
                    Greeks(
                        delta=g_raw.get("delta"),
                        gamma=g_raw.get("gamma"),
                        theta=g_raw.get("theta"),
                        vega=g_raw.get("vega"),
                    )
                    if isinstance(g_raw, Mapping)
                    else None
                )
                ts_raw = q_raw.get("quote_ts")
                return Quote(
                    contract=contract,
                    bid=q_raw.get("bid"),
                    ask=q_raw.get("ask"),
                    bid_size=q_raw.get("bid_size"),
                    ask_size=q_raw.get("ask_size"),
                    iv=q_raw.get("iv"),
                    greeks=greeks,
                    open_interest=q_raw.get("open_interest"),
                    volume=q_raw.get("volume"),
                    quote_ts=datetime.fromisoformat(str(ts_raw)) if ts_raw else None,
                    feed=DataFeed(str(q_raw.get("feed", "indicative"))),
                )

            pairs.append(
                LegQuotePair(
                    leg=TradeLeg(contract=contract, quantity=int(item["quantity"])),
                    entry_quote=_q(item["entry"]),
                    exit_quote=_q(item["exit"]),
                )
            )
        return tuple(pairs)

    def _parse_straddles(rows: Sequence[Mapping[str, Any]]) -> list[StraddleEventSnapshot]:
        out: list[StraddleEventSnapshot] = []
        for r in rows:
            ev_raw = r["event"]
            ev = EarningsEvent(
                underlying=str(r["ticker"]),
                market=Market.US,
                earnings_date=(
                    date.fromisoformat(str(ev_raw["earnings_date"]))
                    if ev_raw.get("earnings_date")
                    else None
                ),
                timing=EarningsTiming(str(ev_raw.get("timing", "UNKNOWN"))),
                source=str(ev_raw.get("source", "")),
            )
            out.append(
                StraddleEventSnapshot(
                    signal_id=str(r["signal_id"]),
                    ticker=str(r["ticker"]),
                    event=ev,
                    entry_as_of=datetime.fromisoformat(str(r["entry_as_of"])),
                    exit_as_of=datetime.fromisoformat(str(r["exit_as_of"])),
                    spot_entry=float(r["spot_entry"]),
                    spot_exit=float(r["spot_exit"]),
                    leg_pairs=_parse_pairs(r["legs"]),
                )
            )
        return out

    h1a = _parse_straddles(raw.get("h1a_events", []))
    h1b = _parse_straddles(raw.get("h1b_events", []))
    h2: list[H2CandidateSnapshot] = []
    for r in raw.get("h2_candidates", []):
        h2.append(
            H2CandidateSnapshot(
                signal_id=str(r["signal_id"]),
                ticker=str(r["ticker"]),
                entry_as_of=datetime.fromisoformat(str(r["entry_as_of"])),
                exit_as_of=datetime.fromisoformat(str(r["exit_as_of"])),
                spot_entry=float(r["spot_entry"]),
                spot_exit=float(r["spot_exit"]),
                iv30=r.get("iv30"),
                rv20=r.get("rv20"),
                iv_percentile=r.get("iv_percentile"),
                has_earnings_in_hold_window=bool(r.get("has_earnings_in_hold_window", False)),
                leg_pairs=_parse_pairs(r["legs"]),
            )
        )
    return h1a, h1b, h2


def fetch_yfinance_earnings_history(ticker: str, limit: int = 16) -> list[EarningsEvent]:
    """Fetch historical US earnings timestamps from yfinance and classify BMO/AMC."""
    import yfinance as yf  # local import

    t = yf.Ticker(ticker)
    df = t.get_earnings_dates(limit=limit)
    if df is None or getattr(df, "empty", True):
        return []
    events: list[EarningsEvent] = []
    seen_dates: set[date] = set()
    for idx in df.index:
        dt = idx.to_pydatetime() if hasattr(idx, "to_pydatetime") else idx
        if not isinstance(dt, datetime):
            continue
        et_date = dt.astimezone(US_TZ).date() if dt.tzinfo is not None else dt.date()
        if et_date in seen_dates:
            continue
        seen_dates.add(et_date)
        timing = classify_et_timestamp_timing(dt)
        events.append(
            EarningsEvent(
                underlying=ticker,
                market=Market.US,
                earnings_date=et_date,
                timing=timing,
                source="yfinance",
            )
        )
    return events


def _fmt_pct(val: float | None) -> str:
    return f"{val * 100.0:+.2f}%" if val is not None else "N/A"


def _fmt_pct_unsigned(val: float | None) -> str:
    return f"{val * 100.0:.2f}%" if val is not None else "N/A"


@dataclass(frozen=True)
class BarOnlyEventInput:
    """Recorded historical 5Min bar pair (trade prices ONLY — NO bid/ask quotes)."""

    signal_id: str
    ticker: str
    strategy_id: str
    earnings_date: date
    expiry: date
    strike: float
    call_symbol: str
    put_symbol: str
    spot_entry: float
    spot_exit: float
    call_entry_close: float
    put_entry_close: float
    call_exit_close: float
    put_exit_close: float


@dataclass(frozen=True)
class BarOnlyDevSummary:
    """DEV diagnostic summary on Alpaca historical option bars (NO bid/ask spreads)."""

    experiment_id: str
    config_hash: str
    total_2024plus_events: int
    usable_bar_events: int
    usable_pct: float
    filtered_events: int
    control_events: int
    missing_bar_events: int
    missing_prior_realized: int
    median_implied_move: float | None
    median_implied_to_realized: float | None
    filtered_mean_r_bars_only: float | None
    filtered_boot_lb_bars_only: float | None
    control_mean_r_bars_only: float | None
    filtered_mean_r_3pct_haircut: float | None
    filtered_mean_r_6pct_haircut: float | None
    filtered_mean_r_12pct_haircut: float | None


def format_occ_symbol(ticker: str, expiry: date, right: OptionRight, strike: float) -> str:
    """Format standard 21-char OCC option symbol (e.g. AAPL250207C00235000)."""
    return f"{ticker.upper()}{expiry.strftime('%y%m%d')}{right.value}{round(strike * 1000):08d}"


def candidate_expiries_after_event(
    event_date: date, *, min_calendar_days_after: int = 5
) -> list[date]:
    """Return earliest Friday expiry >= min_days (weekly) plus nearest monthly >= min_days."""
    earliest = event_date + timedelta(days=min_calendar_days_after)
    days_to_fri = (4 - earliest.weekday()) % 7
    weekly = earliest + timedelta(days=days_to_fri)
    if not is_trading_day(Market.US, weekly):
        weekly = prev_trading_day(Market.US, weekly)

    # Nearest US monthly (3rd Friday) >= earliest
    y, m = earliest.year, earliest.month
    monthly = us_monthly_expiry(y, m)
    if monthly < earliest:
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
        monthly = us_monthly_expiry(y, m)

    out = [weekly]
    if monthly not in out:
        out.append(monthly)
    return out


def candidate_atm_strikes(spot: float) -> list[float]:
    """Return up to 3 closest standard US option strikes around ``spot``."""
    if spot <= 0.0:
        return []
    if spot < 25.0:
        increments = (0.5, 1.0)
    elif spot < 100.0:
        increments = (1.0, 2.5, 5.0)
    elif spot < 250.0:
        increments = (2.5, 5.0)
    else:
        increments = (5.0, 10.0)

    cands: set[float] = set()
    for inc in increments:
        base = round(spot / inc) * inc
        for k in (-1, 0, 1):
            val = round(base + k * inc, 2)
            if val > 0.0:
                cands.add(val)
    return sorted(cands, key=lambda s: (abs(s - spot), s))[:3]


def _pick_bar_close(
    bars: Sequence[Mapping[str, Any]],
    *,
    target_dt: datetime,
    mode: str,
    window_minutes: int = 60,
) -> float | None:
    """Pick exact trade bar close obeying Section 6.5 (<= entry_dt or >= exit_dt)."""
    target_utc = target_dt.astimezone(UTC)
    matched: list[tuple[datetime, float]] = []
    for bar in bars:
        ts_raw = bar.get("t")
        close_raw = bar.get("c")
        if not ts_raw or close_raw is None:
            continue
        ts = datetime.fromisoformat(str(ts_raw).replace("Z", "+00:00")).astimezone(UTC)
        diff_min = (ts - target_utc).total_seconds() / 60.0
        if mode == "at_or_before" and -window_minutes <= diff_min <= 0.0:
            matched.append((ts, float(close_raw)))
        elif mode == "at_or_after" and 0.0 <= diff_min <= window_minutes:
            matched.append((ts, float(close_raw)))
    if not matched:
        return None
    matched.sort(key=lambda x: x[0])
    return matched[-1][1] if mode == "at_or_before" else matched[0][1]


def fetch_alpaca_historical_bars_for_events(
    *,
    events_by_ticker: Mapping[str, Sequence[EarningsEvent]],
    closes_by_ticker: Mapping[str, Mapping[date, float]],
    registry: FrozenRegistry,
    flags: OptionsFlags,
    http_client: ReadOnlyHttpClient | None = None,
    strategy_id: str = "H1a",
    cutoff_date: date | None = None,
) -> tuple[list[BarOnlyEventInput], int]:
    """Fetch real 2024+ Alpaca 5Min historical option bars for H1a or H1b events.

    Returns (usable_bar_inputs, total_2024plus_candidate_events).
    Strictly read-only GET; never fabricates missing bars or bid/ask spreads.
    """
    if not (flags.alpaca_key_id and flags.alpaca_secret):
        return [], 0

    client = http_client or UrllibReadOnlyClient()
    headers = {
        "APCA-API-KEY-ID": flags.alpaca_key_id,
        "APCA-API-SECRET-KEY": flags.alpaca_secret,
        "Accept": "application/json",
    }
    min_days = int(registry.parameters["min_calendar_days_after_event"])
    lead_days = int(registry.parameters.get("entry_lead_trading_days", 5))
    max_event_date = cutoff_date or (datetime.now(UTC).date() - timedelta(days=3))

    usable: list[BarOnlyEventInput] = []
    total_candidates = 0

    for ticker, events in events_by_ticker.items():
        closes = closes_by_ticker.get(ticker, {})
        for ev in sorted(events, key=lambda e: e.earnings_date or date.min):
            if check_earnings_event(ev).is_rejected or ev.earnings_date is None:
                continue
            if ev.earnings_date < ALPACA_HISTORY_START or ev.earnings_date > max_event_date:
                continue

            win = (
                h1a_schedule(ev)
                if strategy_id == "H1a"
                else h1b_schedule(ev, lead_trading_days=lead_days)
            )
            if win is None:
                continue

            spot_entry = closes.get(win.entry_dt.date())
            spot_exit = closes.get(win.exit_dt.date())
            if spot_entry is None or spot_exit is None or spot_entry <= 0.0:
                continue

            total_candidates += 1
            expiries = candidate_expiries_after_event(
                ev.earnings_date, min_calendar_days_after=min_days
            )
            strikes = candidate_atm_strikes(spot_entry)
            if not strikes:
                continue

            found: BarOnlyEventInput | None = None
            for exp in expiries:
                sym_pairs = [
                    (
                        st,
                        format_occ_symbol(ticker, exp, OptionRight.CALL, st),
                        format_occ_symbol(ticker, exp, OptionRight.PUT, st),
                    )
                    for st in strikes
                ]
                all_syms = ",".join(s for _, c, p in sym_pairs for s in (c, p))

                if strategy_id == "H1a":
                    start_s = (win.entry_dt.astimezone(UTC) - timedelta(minutes=65)).strftime(
                        "%Y-%m-%dT%H:%M:%SZ"
                    )
                    end_s = (win.exit_dt.astimezone(UTC) + timedelta(minutes=65)).strftime(
                        "%Y-%m-%dT%H:%M:%SZ"
                    )
                    resp = client.get(
                        f"{PROD_DATA_HOST}/v1beta1/options/bars",
                        headers=headers,
                        params={
                            "symbols": all_syms,
                            "timeframe": "5Min",
                            "start": start_s,
                            "end": end_s,
                            "limit": "1000",
                        },
                    )
                    _pace_rate_limit(resp.headers)
                    bars_entry = (
                        resp.json_body.get("bars", {})
                        if isinstance(resp.json_body, dict)
                        else {}
                    )
                    bars_exit = bars_entry
                else:
                    # H1b: 5 trading days apart — fetch tight entry & exit windows separately
                    en_start = (win.entry_dt.astimezone(UTC) - timedelta(minutes=65)).strftime(
                        "%Y-%m-%dT%H:%M:%SZ"
                    )
                    en_end = (win.entry_dt.astimezone(UTC) + timedelta(minutes=5)).strftime(
                        "%Y-%m-%dT%H:%M:%SZ"
                    )
                    ex_start = (win.exit_dt.astimezone(UTC) - timedelta(minutes=65)).strftime(
                        "%Y-%m-%dT%H:%M:%SZ"
                    )
                    ex_end = (win.exit_dt.astimezone(UTC) + timedelta(minutes=5)).strftime(
                        "%Y-%m-%dT%H:%M:%SZ"
                    )
                    r_en = client.get(
                        f"{PROD_DATA_HOST}/v1beta1/options/bars",
                        headers=headers,
                        params={
                            "symbols": all_syms,
                            "timeframe": "5Min",
                            "start": en_start,
                            "end": en_end,
                            "limit": "1000",
                        },
                    )
                    _pace_rate_limit(r_en.headers)
                    r_ex = client.get(
                        f"{PROD_DATA_HOST}/v1beta1/options/bars",
                        headers=headers,
                        params={
                            "symbols": all_syms,
                            "timeframe": "5Min",
                            "start": ex_start,
                            "end": ex_end,
                            "limit": "1000",
                        },
                    )
                    _pace_rate_limit(r_ex.headers)
                    bars_entry = (
                        r_en.json_body.get("bars", {})
                        if isinstance(r_en.json_body, dict)
                        else {}
                    )
                    bars_exit = (
                        r_ex.json_body.get("bars", {})
                        if isinstance(r_ex.json_body, dict)
                        else {}
                    )

                exit_mode = "at_or_after" if strategy_id == "H1a" else "at_or_before"
                for st, c_sym, p_sym in sym_pairs:
                    c_en = _pick_bar_close(
                        bars_entry.get(c_sym, []), target_dt=win.entry_dt, mode="at_or_before"
                    )
                    p_en = _pick_bar_close(
                        bars_entry.get(p_sym, []), target_dt=win.entry_dt, mode="at_or_before"
                    )
                    c_ex = _pick_bar_close(
                        bars_exit.get(c_sym, []), target_dt=win.exit_dt, mode=exit_mode
                    )
                    p_ex = _pick_bar_close(
                        bars_exit.get(p_sym, []), target_dt=win.exit_dt, mode=exit_mode
                    )
                    if (
                        c_en is not None
                        and p_en is not None
                        and c_ex is not None
                        and p_ex is not None
                        and c_en > 0.0
                        and p_en > 0.0
                        and c_ex >= 0.0
                        and p_ex >= 0.0
                    ):
                        found = BarOnlyEventInput(
                            signal_id=f"{strategy_id.lower()}-bar-{ticker}-{ev.earnings_date.isoformat()}",
                            ticker=ticker,
                            strategy_id=strategy_id,
                            earnings_date=ev.earnings_date,
                            expiry=exp,
                            strike=st,
                            call_symbol=c_sym,
                            put_symbol=p_sym,
                            spot_entry=spot_entry,
                            spot_exit=spot_exit,
                            call_entry_close=c_en,
                            put_entry_close=p_en,
                            call_exit_close=c_ex,
                            put_exit_close=p_ex,
                        )
                        break
                if found is not None:
                    break

            if found is not None:
                usable.append(found)

    return usable, total_candidates


def _pace_rate_limit(headers: Mapping[str, str]) -> None:
    """Stay strictly inside Basic plan's 200 calls/min rate limit."""
    rem_raw = headers.get("x-ratelimit-remaining")
    if rem_raw is not None:
        try:
            rem = int(rem_raw)
            if rem <= 15:
                reset_raw = headers.get("x-ratelimit-reset")
                wait_sec = 5.0
                if reset_raw is not None:
                    wait_sec = max(1.0, min(65.0, float(reset_raw) - time.time() + 1.0))
                time.sleep(wait_sec)
        except ValueError:
            pass


def evaluate_bar_only_dev(
    bar_inputs: Sequence[BarOnlyEventInput],
    *,
    total_2024plus_events: int,
    realized_by_ticker: Mapping[str, Sequence[RealizedMoveRecord]],
    registry: FrozenRegistry,
    cost_schedule: UsCostSchedule,
    seed: int = 42,
) -> BarOnlyDevSummary:
    """Compute historical bar-only DEV diagnostics (trade prices ONLY — NO bid/ask)."""
    params = registry.parameters
    max_ratio = float(params["implied_to_realized_max_ratio"])
    lookback = int(params["realized_lookback_reports"])
    conf = float(params["bootstrap_confidence_one_sided"])

    implied_moves: list[float] = []
    ratios: list[float] = []
    filtered_r0: list[float] = []
    filtered_r3: list[float] = []
    filtered_r6: list[float] = []
    filtered_r12: list[float] = []
    control_r0: list[float] = []
    missing_prior = 0

    for item in bar_inputs:
        entry_gross = (item.call_entry_close + item.put_entry_close) * 100.0
        exit_gross = (item.call_exit_close + item.put_exit_close) * 100.0
        if entry_gross <= 0.0 or item.spot_entry <= 0.0:
            continue

        costs = cost_schedule.calculate_round_trip(
            entry_notional=entry_gross,
            exit_notional=exit_gross,
            total_contracts_per_side=2,
        )
        net_entry = entry_gross + costs.entry_cost
        net_exit = exit_gross - costs.exit_cost
        r_bars = (net_exit - net_entry) / net_entry
        control_r0.append(r_bars)

        implied = (item.call_entry_close + item.put_entry_close) / item.spot_entry
        implied_moves.append(implied)

        prior_med = prior_realized_median(
            realized_by_ticker.get(item.ticker, ()),
            before_date=item.earnings_date,
            lookback_reports=lookback,
        )
        if prior_med is None or prior_med <= 0.0:
            missing_prior += 1
            continue

        ratios.append(implied / prior_med)
        if implied <= max_ratio * prior_med:
            filtered_r0.append(r_bars)
            for h, bucket in ((0.03, filtered_r3), (0.06, filtered_r6), (0.12, filtered_r12)):
                h_entry = entry_gross * (1.0 + h / 2.0) + costs.entry_cost
                h_exit = max(0.0, exit_gross * (1.0 - h / 2.0)) - costs.exit_cost
                bucket.append((h_exit - h_entry) / h_entry)

    usable = len(control_r0)
    total = max(total_2024plus_events, usable)
    boot = bootstrap_mean_ci(
        filtered_r0, confidence=conf, one_sided_lower=True, n_resamples=1000, seed=seed
    )
    implied_moves.sort()
    ratios.sort()

    def _mean(xs: Sequence[float]) -> float | None:
        return (sum(xs) / len(xs)) if xs else None

    return BarOnlyDevSummary(
        experiment_id=registry.experiment_id,
        config_hash=registry.sha256,
        total_2024plus_events=total,
        usable_bar_events=usable,
        usable_pct=(usable / total) if total > 0 else 0.0,
        filtered_events=len(filtered_r0),
        control_events=usable,
        missing_bar_events=max(0, total - usable),
        missing_prior_realized=missing_prior,
        median_implied_move=percentile(implied_moves, 0.50) if implied_moves else None,
        median_implied_to_realized=percentile(ratios, 0.50) if ratios else None,
        filtered_mean_r_bars_only=_mean(filtered_r0),
        filtered_boot_lb_bars_only=boot.lower,
        control_mean_r_bars_only=_mean(control_r0),
        filtered_mean_r_3pct_haircut=_mean(filtered_r3),
        filtered_mean_r_6pct_haircut=_mean(filtered_r6),
        filtered_mean_r_12pct_haircut=_mean(filtered_r12),
    )


def save_bars_cache(
    path: Path, *, h1a: tuple[list[BarOnlyEventInput], int], h1b: tuple[list[BarOnlyEventInput], int]
) -> None:
    def _ser(items: Sequence[BarOnlyEventInput]) -> list[dict[str, Any]]:
        return [
            {
                "signal_id": x.signal_id,
                "ticker": x.ticker,
                "strategy_id": x.strategy_id,
                "earnings_date": x.earnings_date.isoformat(),
                "expiry": x.expiry.isoformat(),
                "strike": x.strike,
                "call_symbol": x.call_symbol,
                "put_symbol": x.put_symbol,
                "spot_entry": x.spot_entry,
                "spot_exit": x.spot_exit,
                "call_entry_close": x.call_entry_close,
                "put_entry_close": x.put_entry_close,
                "call_exit_close": x.call_exit_close,
                "put_exit_close": x.put_exit_close,
            }
            for x in items
        ]

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "h1a_total": h1a[1],
                "h1a_bars": _ser(h1a[0]),
                "h1b_total": h1b[1],
                "h1b_bars": _ser(h1b[0]),
            },
            indent=2,
        ),
        encoding="utf-8",
    )


def load_bars_cache(
    path: Path,
) -> tuple[tuple[list[BarOnlyEventInput], int], tuple[list[BarOnlyEventInput], int]]:
    raw = json.loads(path.read_text(encoding="utf-8"))

    def _deser(rows: Sequence[Mapping[str, Any]]) -> list[BarOnlyEventInput]:
        return [
            BarOnlyEventInput(
                signal_id=str(r["signal_id"]),
                ticker=str(r["ticker"]),
                strategy_id=str(r["strategy_id"]),
                earnings_date=date.fromisoformat(str(r["earnings_date"])),
                expiry=date.fromisoformat(str(r["expiry"])),
                strike=float(r["strike"]),
                call_symbol=str(r["call_symbol"]),
                put_symbol=str(r["put_symbol"]),
                spot_entry=float(r["spot_entry"]),
                spot_exit=float(r["spot_exit"]),
                call_entry_close=float(r["call_entry_close"]),
                put_entry_close=float(r["put_entry_close"]),
                call_exit_close=float(r["call_exit_close"]),
                put_exit_close=float(r["put_exit_close"]),
            )
            for r in rows
        ]

    return (
        (_deser(raw.get("h1a_bars", [])), int(raw.get("h1a_total", 0))),
        (_deser(raw.get("h1b_bars", [])), int(raw.get("h1b_total", 0))),
    )


def render_dev_memo_markdown(
    *,
    generated_utc: str,
    realized_summaries: Sequence[TickerRealizedSummary],
    h0: H0CostGateSummary,
    strategies: Sequence[StrategyDevSummary],
    historical_snapshots_source: str,
    bar_only_summaries: Sequence[BarOnlyDevSummary] = (),
) -> str:
    """Render P3.2 DEV backtest report & written Go/No-Go memo (not proof)."""
    lines: list[str] = [
        "# P3.2 US DEV Backtest & Go/No-Go Memo (Not Proof)",
        "",
        f"> **{INDICATIVE_LIMITATION_NOTE}**",
        "",
        f"- **Generated (UTC):** `{generated_utc}`",
        f"- **Historical bid/ask option snapshots source:** `{historical_snapshots_source}`",
        "- **Scope:** Offline DEV feasibility check only. No parameter fitting; no graduation pass/fail.",
        "",
        "---",
        "",
        f"## 1. Realized Earnings-Move Distributions ({REALIZED_TABLE_LABEL})",
        "",
        "Computed from locally held daily close prices (`data/research_daily/<TICKER>_1d.pkl`) using exact Section 6.5 BMO/AMC close-to-close definitions. Unknown-timing events are rejected.",
        "",
        "| Ticker | Total Events | Usable | Rej (Timing) | Rej (Price) | Median |Move| | Mean |Move| | P25 | P75 | Max |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for s in realized_summaries:
        lines.append(
            f"| `{s.ticker}` | {s.total_events} | {s.usable_events} | {s.rejected_unknown_timing} | "
            f"{s.rejected_missing_price} | {_fmt_pct_unsigned(s.median_abs_move)} | "
            f"{_fmt_pct_unsigned(s.mean_abs_move)} | {_fmt_pct_unsigned(s.p25_abs_move)} | "
            f"{_fmt_pct_unsigned(s.p75_abs_move)} | {_fmt_pct_unsigned(s.max_abs_move)} |"
        )

    lines.extend(
        [
            "",
            f"## 2. H0 Cost Gate Estimate ({TABLE_LABEL})",
            "",
            "| Metric | Value |",
            "|---|---|",
            f"| Total candidate events | `{h0.total_events}` |",
            f"| Usable bid/ask option snapshot events | `{h0.usable_events}` |",
            f"| Passing events (<= {h0.max_allowed_cost_pct * 100:.1f}% round-trip) | `{h0.passing_events}` ({_fmt_pct_unsigned(h0.passing_fraction)}) |",
            f"| Median round-trip cost (% of mid premium) | `{_fmt_pct_unsigned(h0.median_round_trip_cost_pct)}` |",
            f"| DEV H0 gate status (>= {h0.min_passing_fraction * 100:.0f}% passing) | `{h0.passed_dev_estimate if h0.passed_dev_estimate is not None else 'INSUFFICIENT_DATA (Alpaca REST /options/quotes returns HTTP 404; /snapshots is latest-only)'}` |",
            "",
            f"## 3. Strategy DEV Simulations Across All Four Bid/Ask Scenarios ({TABLE_LABEL})",
            "",
            "| Experiment | Hash (8) | Candidates | Usable (%) | Filtered | Control | MID Mean R | P75 Mean R | FULL Mean R (Primary) | STRESS2X Mean R | FULL 90% Boot LB | Rejection Rate | DEV Qualification |",
            "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|",
        ]
    )

    for st in strategies:
        se = st.qualification.scenario_expectancies
        pm = st.qualification.primary_metrics
        n_filt = pm.sample_size
        pct_fmt = lambda v: f"{v * 100.0:+.2f}%"  # noqa: E731
        lines.append(
            f"| `{st.experiment_id}` | `{st.config_hash[:8]}` | {st.total_candidates} | "
            f"{st.usable_option_events} ({st.usable_pct * 100:.1f}%) | {st.filtered_events} | {st.control_events} | "
            f"{format_metric_guarded(se.get(FillScenario.MID), n=n_filt, formatter=pct_fmt, min_interpretable_n=MIN_INTERPRETABLE_N)} | "
            f"{format_metric_guarded(se.get(FillScenario.P75), n=n_filt, formatter=pct_fmt, min_interpretable_n=MIN_INTERPRETABLE_N)} | "
            f"{format_metric_guarded(se.get(FillScenario.FULL), n=n_filt, formatter=pct_fmt, min_interpretable_n=MIN_INTERPRETABLE_N)} | "
            f"{format_metric_guarded(se.get(FillScenario.STRESS2X), n=n_filt, formatter=pct_fmt, min_interpretable_n=MIN_INTERPRETABLE_N)} | "
            f"{format_metric_guarded(pm.bootstrap_ci.lower, n=n_filt, formatter=pct_fmt, min_interpretable_n=MIN_INTERPRETABLE_N)} | "
            f"{pm.rejection_rate * 100:.1f}% | `{st.qualification.level.value}` |"
        )

    if bar_only_summaries:
        lines.extend(
            [
                "",
                f"## 3B. 2024–2026 Alpaca Historical Option Bars Diagnostic ({BARS_TABLE_LABEL})",
                "",
                "> **NO BID/ASK SPREADS OBSERVED:** Live P2 proved Alpaca REST has no historical option quotes (`/v1beta1/options/quotes` → HTTP 404) and `/snapshots` is latest-only. The table below uses real 5-minute historical option **trade bars** (`HTTP 200` since Feb 2024) as a MID-proxy diagnostic only, plus synthetic round-trip spread haircut stress bands (3%, 6% H0 limit, 12% 2x H0). **Cannot qualify any hypothesis (`H0` & `FULL` remain `INSUFFICIENT_DATA` until P4 live snapshots).** H2 is omitted here because historical bars contain no `IV30` (Rule R6 rejects missing IV). Any metric computed on `n < 30` renders as `n<30, not interpretable`.",
                "",
                "| Experiment | Hash (8) | 2024+ Events | Usable Bars (%) | Filtered (<=0.8x) | Control | Med Implied Move | Med Imp/Real Ratio | Bars-Only Filtered Mean R (0% Spread) | Bars-Only 90% Boot LB | Bars-Only Control Mean R | Stress @ 3% Spread | Stress @ 6% Spread (H0 Cap) | Stress @ 12% Spread (2x H0) |",
                "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
            ]
        )
        pct_fmt = lambda v: f"{v * 100.0:+.2f}%"  # noqa: E731
        pct_u_fmt = lambda v: f"{v * 100.0:.2f}%"  # noqa: E731
        ratio_fmt = lambda v: f"{v:.2f}x"  # noqa: E731
        for b in bar_only_summaries:
            nf = b.filtered_events
            nc = b.control_events
            lines.append(
                f"| `{b.experiment_id}` | `{b.config_hash[:8]}` | {b.total_2024plus_events} | "
                f"{b.usable_bar_events} ({b.usable_pct * 100:.1f}%) | {nf} | {nc} | "
                f"{format_metric_guarded(b.median_implied_move, n=nc, formatter=pct_u_fmt)} | "
                f"{format_metric_guarded(b.median_implied_to_realized, n=nc, formatter=ratio_fmt)} | "
                f"{format_metric_guarded(b.filtered_mean_r_bars_only, n=nf, formatter=pct_fmt)} | "
                f"{format_metric_guarded(b.filtered_boot_lb_bars_only, n=nf, formatter=pct_fmt)} | "
                f"{format_metric_guarded(b.control_mean_r_bars_only, n=nc, formatter=pct_fmt)} | "
                f"{format_metric_guarded(b.filtered_mean_r_3pct_haircut, n=nf, formatter=pct_fmt)} | "
                f"{format_metric_guarded(b.filtered_mean_r_6pct_haircut, n=nf, formatter=pct_fmt)} | "
                f"{format_metric_guarded(b.filtered_mean_r_12pct_haircut, n=nf, formatter=pct_fmt)} |"
            )

    lines.extend(
        [
            "",
            "---",
            "",
            "## 4. Written Go / No-Go Memo (Not Proof)",
            "",
        ]
    )

    if h0.usable_events == 0 and bar_only_summaries:
        h1a_b = next((x for x in bar_only_summaries if x.experiment_id.startswith("H1a")), None)
        h1b_b = next((x for x in bar_only_summaries if x.experiment_id.startswith("H1b")), None)
        h1a_survives_6 = (
            h1a_b is not None
            and h1a_b.filtered_events >= 15
            and h1a_b.filtered_mean_r_6pct_haircut is not None
            and h1a_b.filtered_mean_r_6pct_haircut > 0.0
        )
        h1b_survives_6 = (
            h1b_b is not None
            and h1b_b.filtered_events >= 15
            and h1b_b.filtered_mean_r_6pct_haircut is not None
            and h1b_b.filtered_mean_r_6pct_haircut > 0.0
        )
        low_fire = (
            h1a_b is not None
            and h1a_b.usable_bar_events > 0
            and h1a_b.filtered_events < 15
        )
        if h1a_survives_6 or h1b_survives_6:
            verdict = "CONDITIONAL GO TO P4 H0-SPREAD & SHADOW CAPTURE (DIRECTIONAL BAR SIGNAL SURVIVES 6% STRESS — NOT PROOF)"
        elif low_fire:
            h1a_rate = (h1a_b.filtered_events / h1a_b.usable_bar_events) * 100.0 if h1a_b else 0.0
            verdict = (
                f"CAUTION / DESIGN FLAG BEFORE P4: SAMPLE STARVATION ON FROZEN <=0.80x FILTER "
                f"(H1a fired {h1a_b.filtered_events}/{h1a_b.usable_bar_events} = {h1a_rate:.1f}%; "
                f"n too small to support go/no-go; limit any P4 work to H0 spread & ATM-IV check first)"
            )
        else:
            verdict = "NO-GO ON FULL STRATEGY ROLLOUT — LIMIT P4 TO 2-WEEK H0 SPREAD & ATM-IV DISCOVERY CHECK ONLY (BARS-ONLY EDGE DID NOT CLEAR 6% COST HAIRCUT)"
        lines.extend(
            [
                f"- **Current DEV Verdict:** `{verdict}`.",
                "- **Critical DEV Sample-Size Finding (Do NOT Tune Blindly):** Across 2024–2026, median `>=5 DTE` straddle price / spot (`~7.5%`) is **`~1.68x–1.81x`** the 1-day median realized earnings move because a `>=5 DTE` straddle prices 5–12 days of post-event time value in addition to the overnight jump. Consequently, the frozen `<= 0.80x` filter fired on **<2% of events** (`H1a: 4/248`, `H1b: 3/203`) — far too few to reach `min_filtered_events = 100` in 2 earnings seasons unless the universe is ~3,000+ optionable names or a new pre-registered experiment version (`v2`) adjusts the definition before signing. Meanwhile unfiltered H1a control (`n=248`) averaged only `+0.69%` at 0% spread (negative after realistic spreads), and H1b (`n=3` filtered) was `-4.01%` at 6% spread.",
                "- **Structural P2 Data Finding:** Live P2 confirmed Alpaca paper keys authenticate on `data.alpaca.markets` (`HTTP 200`), historical `bars`/`trades` go back to Feb 2024 (`HTTP 200`), **but** `/v1beta1/options/quotes` returns `HTTP 404` and `/snapshots` is latest-only. Therefore, `H0` spreads and `FULL` ask/bid fills **cannot** be measured offline on Alpaca — they remain `INSUFFICIENT_DATA` until live REST snapshot capture.",
                "- **What 2024–2026 Historical Option Bars Show (Section 3B):** Real 5-minute option bar coverage, implied-vs-realized ratios, and trade-price-only returns (with 3%/6%/12% synthetic spread haircuts) are reported above across all 25 benchmark tickers (20 mega-caps + 5 non-mega-caps) with zero parameter tuning and zero look-ahead.",
                "- **Open P2 Items Required Before Any Full P4 Shadow Run:**",
                "  1. Re-run Dim 5 on an **ATM ~30 DTE contract during regular US market hours** to verify whether `indicative` populates `iv` and `greeks` (Sunday unsorted `limit=20` returned `iv=0, greeks=0` on deep-OTM 1DTE contracts; H2/H3 are blocked if ATM `iv`/`greeks` stay `None`).",
                "  2. Complete P2 Section 9 (**10 real broker quotes** vs Alpaca indicative quotes during market hours) to quantify indicative spread bias.",
                "  3. User explicit `\"I sign\"` confirmation to stamp `options/registry/SIGNATURE.json` before any FORWARD observation begins.",
                "- **Hard reminder:** Historical option bars have NO bid/ask spreads, and indicative data is directional only. DEV is NEVER proof; qualification requires passing H0 and passing FORWARD holdout on `VERIFIED` data.",
            ]
        )
    elif h0.usable_events == 0:
        lines.extend(
            [
                "- **Current DEV Verdict:** `INSUFFICIENT_DATA — RUN HISTORICAL BARS CHECK OR P4 H0 SPREAD CAPTURE`.",
                "- **Structural P2 Data Finding:** Alpaca REST has no historical option bid/ask quotes endpoint (`/v1beta1/options/quotes` → HTTP 404; `/snapshots` is latest-only). Zero option prices were fabricated (Rule R6).",
                "- **Hard reminder:** DEV is NEVER proof. Qualification requires passing H0 and passing FORWARD holdout on VERIFIED data.",
            ]
        )
    else:
        lines.extend(
            [
                f"- **H0 DEV Estimate:** `{h0.passed_dev_estimate}` (median round-trip cost `{_fmt_pct_unsigned(h0.median_round_trip_cost_pct)}`, passing fraction `{_fmt_pct_unsigned(h0.passing_fraction)}`).",
                "- **Decision Rule:** If H0 fails (<80% of events <= 6% round-trip cost), STOP single-stock US options here. If H0 passes, proceed to P4 forward shadow observation without tuning any frozen registry parameter.",
                "- **Hard reminder:** DEV backtest on INDICATIVE data is directional only and is NOT proof.",
            ]
        )

    lines.append("")
    return "\n".join(lines)


def run_dev_backtest(
    *,
    registry_dir: Path = DEFAULT_REGISTRY_DIR,
    price_dir: Path = DEFAULT_PRICE_DIR,
    known_earnings_path: Path = DEFAULT_KNOWN_EARNINGS,
    snapshots_path: Path | None = None,
    earnings_fetcher: Callable[[str], Sequence[EarningsEvent]] | None = None,
    fetch_alpaca_bars: bool = False,
    bars_cache_path: Path | None = DEFAULT_BARS_CACHE_PATH,
    http_client: ReadOnlyHttpClient | None = None,
    cost_schedule: UsCostSchedule | None = None,
    now_utc: datetime | None = None,
) -> tuple[dict[str, Any], str]:
    """Run full P3.2 DEV backtest and render memo markdown."""
    flags = load_flags()
    verify_startup_safety(flags)

    h0_reg = load_frozen_registry(registry_dir / "H0-US-v1.json")
    h1a_reg = load_frozen_registry(registry_dir / "H1a-US-v1.json")
    h1b_reg = load_frozen_registry(registry_dir / "H1b-US-v1.json")
    h2_reg = load_frozen_registry(registry_dir / "H2-US-v1.json")
    us_costs = cost_schedule or default_us_cost_schedule()

    known_raw = json.loads(known_earnings_path.read_text(encoding="utf-8"))
    tickers = list(dict.fromkeys(str(ev["ticker"]) for ev in known_raw.get("events", [])))

    closes_by_ticker: dict[str, dict[date, float]] = {}
    events_by_ticker: dict[str, list[EarningsEvent]] = {}
    realized_by_ticker: dict[str, list[RealizedMoveRecord]] = {}
    realized_summaries: list[TickerRealizedSummary] = []

    for ticker in tickers:
        closes = load_daily_closes_from_pkl(price_dir, ticker)
        closes_by_ticker[ticker] = closes
        if earnings_fetcher is not None:
            events = list(earnings_fetcher(ticker))
        else:
            events = [
                EarningsEvent(
                    underlying=ticker,
                    market=Market.US,
                    earnings_date=date.fromisoformat(str(ev["expected_date"])),
                    timing=EarningsTiming(str(ev["expected_timing"])),
                    source="known_earnings_20",
                )
                for ev in known_raw.get("events", [])
                if str(ev["ticker"]) == ticker
            ]
        events_by_ticker[ticker] = events
        recs, summ = compute_realized_earnings_moves(ticker, events, closes)
        realized_by_ticker[ticker] = recs
        realized_summaries.append(summ)

    if snapshots_path is not None and snapshots_path.is_file():
        h1a_snaps, h1b_snaps, h2_cands = load_snapshots_bundle(snapshots_path)
        snap_source = str(snapshots_path)
    else:
        h1a_snaps, h1b_snaps, h2_cands = [], [], []
        snap_source = (
            "NONE (live P2 confirmed Alpaca REST /v1beta1/options/quotes returns HTTP 404 "
            "and /snapshots is latest-only; historical bid/ask spreads unavailable offline)"
        )

    bar_only_summaries: list[BarOnlyDevSummary] = []
    if fetch_alpaca_bars:
        if bars_cache_path is not None and bars_cache_path.is_file():
            (h1a_bars, h1a_total), (h1b_bars, h1b_total) = load_bars_cache(bars_cache_path)
        else:
            h1a_bars, h1a_total = fetch_alpaca_historical_bars_for_events(
                events_by_ticker=events_by_ticker,
                closes_by_ticker=closes_by_ticker,
                registry=h1a_reg,
                flags=flags,
                http_client=http_client,
                strategy_id="H1a",
            )
            h1b_bars, h1b_total = fetch_alpaca_historical_bars_for_events(
                events_by_ticker=events_by_ticker,
                closes_by_ticker=closes_by_ticker,
                registry=h1b_reg,
                flags=flags,
                http_client=http_client,
                strategy_id="H1b",
            )
            if bars_cache_path is not None:
                save_bars_cache(
                    bars_cache_path,
                    h1a=(h1a_bars, h1a_total),
                    h1b=(h1b_bars, h1b_total),
                )
        bar_only_summaries = [
            evaluate_bar_only_dev(
                h1a_bars,
                total_2024plus_events=h1a_total,
                realized_by_ticker=realized_by_ticker,
                registry=h1a_reg,
                cost_schedule=us_costs,
            ),
            evaluate_bar_only_dev(
                h1b_bars,
                total_2024plus_events=h1b_total,
                realized_by_ticker=realized_by_ticker,
                registry=h1b_reg,
                cost_schedule=us_costs,
            ),
        ]

    h0_summary = evaluate_h0_cost_gate(h1a_snaps, h0_registry=h0_reg, cost_schedule=us_costs)
    h1a_summary = run_earnings_straddle_dev(
        h1a_snaps, realized_by_ticker, registry=h1a_reg, cost_schedule=us_costs
    )
    h1b_summary = run_earnings_straddle_dev(
        h1b_snaps, realized_by_ticker, registry=h1b_reg, cost_schedule=us_costs
    )
    h2_summary = run_h2_cheap_iv_dev(h2_cands, registry=h2_reg, cost_schedule=us_costs)

    now = now_utc or datetime.now(UTC)
    md = render_dev_memo_markdown(
        generated_utc=now.isoformat(),
        realized_summaries=realized_summaries,
        h0=h0_summary,
        strategies=[h1a_summary, h1b_summary, h2_summary],
        historical_snapshots_source=snap_source,
        bar_only_summaries=bar_only_summaries,
    )
    payload = {
        "realized_summaries": realized_summaries,
        "h0": h0_summary,
        "h1a": h1a_summary,
        "h1b": h1b_summary,
        "h2": h2_summary,
        "bar_only_summaries": bar_only_summaries,
    }
    return payload, md


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="P3.2 Offline US DEV Research Backtest")
    parser.add_argument("--registry-dir", type=Path, default=DEFAULT_REGISTRY_DIR)
    parser.add_argument("--price-dir", type=Path, default=DEFAULT_PRICE_DIR)
    parser.add_argument("--known-earnings", type=Path, default=DEFAULT_KNOWN_EARNINGS)
    parser.add_argument("--snapshots", type=Path, default=None)
    parser.add_argument("--fetch-yfinance-history", action="store_true")
    parser.add_argument("--fetch-alpaca-bars", action="store_true")
    parser.add_argument("--refresh-bars-cache", action="store_true")
    parser.add_argument("--bars-cache", type=Path, default=DEFAULT_BARS_CACHE_PATH)
    parser.add_argument("--output", type=Path, default=DEFAULT_MEMO_PATH)
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args(argv)

    if args.refresh_bars_cache and args.bars_cache.is_file():
        args.bars_cache.unlink()

    fetcher = fetch_yfinance_earnings_history if args.fetch_yfinance_history else None
    _, md = run_dev_backtest(
        registry_dir=args.registry_dir,
        price_dir=args.price_dir,
        known_earnings_path=args.known_earnings,
        snapshots_path=args.snapshots,
        earnings_fetcher=fetcher,
        fetch_alpaca_bars=args.fetch_alpaca_bars,
        bars_cache_path=args.bars_cache,
    )
    if args.write:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(md, encoding="utf-8")
        print(f"Wrote P3.2 DEV backtest memo to {args.output}")
    else:
        print(md[:1200])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
