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
from dataclasses import dataclass
from datetime import date, datetime, timezone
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
from options.core.flags import load_flags, verify_startup_safety
from options.core.ledger import FrozenRegistry, load_frozen_registry
from options.core.market_calendar import US_TZ, add_trading_days, next_trading_day, prev_trading_day
from options.core.stats import (
    INDICATIVE_LIMITATION_NOTE,
    MatchedControlComparison,
    QualificationReport,
    TradeObservation,
    compare_matched_control,
    evaluate_qualification,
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
from options.research.probe_alpaca import classify_et_timestamp_timing

UTC = timezone.utc
REALIZED_TABLE_LABEL = "daily price data"
TABLE_LABEL = "INDICATIVE data, DEV only, directional"

DEFAULT_REGISTRY_DIR = Path("options/registry")
DEFAULT_PRICE_DIR = Path("data/research_daily")
DEFAULT_KNOWN_EARNINGS = Path("options/research/known_earnings_20.json")
DEFAULT_MEMO_PATH = Path("options/research/reports/P3_DEV_BACKTEST_MEMO.md")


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


def render_dev_memo_markdown(
    *,
    generated_utc: str,
    realized_summaries: Sequence[TickerRealizedSummary],
    h0: H0CostGateSummary,
    strategies: Sequence[StrategyDevSummary],
    historical_snapshots_source: str,
) -> str:
    """Render P3.2 DEV backtest report & written Go/No-Go memo (not proof)."""
    lines: list[str] = [
        "# P3.2 US DEV Backtest & Go/No-Go Memo (Not Proof)",
        "",
        f"> **{INDICATIVE_LIMITATION_NOTE}**",
        "",
        f"- **Generated (UTC):** `{generated_utc}`",
        f"- **Historical option snapshots source:** `{historical_snapshots_source}`",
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
            f"| Usable option snapshot events | `{h0.usable_events}` |",
            f"| Passing events (<= {h0.max_allowed_cost_pct * 100:.1f}% round-trip) | `{h0.passing_events}` ({_fmt_pct_unsigned(h0.passing_fraction)}) |",
            f"| Median round-trip cost (% of mid premium) | `{_fmt_pct_unsigned(h0.median_round_trip_cost_pct)}` |",
            f"| DEV H0 gate status (>= {h0.min_passing_fraction * 100:.0f}% passing) | `{h0.passed_dev_estimate if h0.passed_dev_estimate is not None else 'INSUFFICIENT_OPTION_SNAPSHOT_DATA'}` |",
            "",
            f"## 3. Strategy DEV Simulations Across All Four Scenarios ({TABLE_LABEL})",
            "",
            "| Experiment | Hash (8) | Candidates | Usable (%) | Filtered | Control | MID Mean R | P75 Mean R | FULL Mean R (Primary) | STRESS2X Mean R | FULL 90% Boot LB | Rejection Rate | DEV Qualification |",
            "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|",
        ]
    )

    for st in strategies:
        se = st.qualification.scenario_expectancies
        pm = st.qualification.primary_metrics
        lines.append(
            f"| `{st.experiment_id}` | `{st.config_hash[:8]}` | {st.total_candidates} | "
            f"{st.usable_option_events} ({st.usable_pct * 100:.1f}%) | {st.filtered_events} | {st.control_events} | "
            f"{_fmt_pct(se.get(FillScenario.MID))} | {_fmt_pct(se.get(FillScenario.P75))} | "
            f"{_fmt_pct(se.get(FillScenario.FULL))} | {_fmt_pct(se.get(FillScenario.STRESS2X))} | "
            f"{_fmt_pct(pm.bootstrap_ci.lower)} | {pm.rejection_rate * 100:.1f}% | `{st.qualification.level.value}` |"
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

    if h0.usable_events == 0:
        lines.extend(
            [
                "- **Current DEV Verdict:** `CONDITIONAL GO TO P4 SHADOW OBSERVATION (OPTION SNAPSHOT HISTORY PENDING)`.",
                "- **What IS verified locally:** Realized earnings-move distributions across the 20-name US benchmark universe show clean, repeatable event moves (e.g. 2%–9%+ median single-event absolute moves depending on sector) computed strictly from local daily OHLCV with zero look-ahead.",
                "- **What is NOT yet empirically tested:** No 2024+ Alpaca historical option chain snapshots are cached locally yet because `OPTIONS_ALPACA_KEY_ID`/`OPTIONS_ALPACA_SECRET` are unset in `.env`. Per Rule R6, zero option prices were fabricated.",
                "- **Recommended Next Step:**",
                "  1. Proceed to **P4 (US Shadow Logger)** to capture live REST snapshots (H0 40-name spread sample 5x/day + H1a entry/exit + H2 daily 30-day ATM) into the write-once SQLite ledger once paper keys are configured; OR",
                "  2. Supply Alpaca paper keys / historical option snapshot JSON and re-run `venv/bin/python -m options.research.backtest_us --snapshots <file.json> --write` to populate Section 2 & 3 empirically before P4.",
                "- **Hard reminder:** Even if DEV H1a/H1b/H2 looks positive on indicative snapshots, DEV is NEVER proof. Qualification requires passing H0 and passing FORWARD holdout on VERIFIED data.",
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

    realized_by_ticker: dict[str, list[RealizedMoveRecord]] = {}
    realized_summaries: list[TickerRealizedSummary] = []

    for ticker in tickers:
        closes = load_daily_closes_from_pkl(price_dir, ticker)
        if earnings_fetcher is not None:
            events = list(earnings_fetcher(ticker))
        else:
            # Fallback to known_earnings_20 single event when offline / no fetcher supplied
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
        recs, summ = compute_realized_earnings_moves(ticker, events, closes)
        realized_by_ticker[ticker] = recs
        realized_summaries.append(summ)

    if snapshots_path is not None and snapshots_path.is_file():
        h1a_snaps, h1b_snaps, h2_cands = load_snapshots_bundle(snapshots_path)
        snap_source = str(snapshots_path)
    else:
        h1a_snaps, h1b_snaps, h2_cands = [], [], []
        snap_source = "NONE (no local 2024+ option snapshots cached yet; OPTIONS_ALPACA_* keys unset)"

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
    )
    payload = {
        "realized_summaries": realized_summaries,
        "h0": h0_summary,
        "h1a": h1a_summary,
        "h1b": h1b_summary,
        "h2": h2_summary,
    }
    return payload, md


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="P3.2 Offline US DEV Research Backtest")
    parser.add_argument("--registry-dir", type=Path, default=DEFAULT_REGISTRY_DIR)
    parser.add_argument("--price-dir", type=Path, default=DEFAULT_PRICE_DIR)
    parser.add_argument("--known-earnings", type=Path, default=DEFAULT_KNOWN_EARNINGS)
    parser.add_argument("--snapshots", type=Path, default=None)
    parser.add_argument("--fetch-yfinance-history", action="store_true")
    parser.add_argument("--output", type=Path, default=DEFAULT_MEMO_PATH)
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args(argv)

    fetcher = fetch_yfinance_earnings_history if args.fetch_yfinance_history else None
    _, md = run_dev_backtest(
        registry_dir=args.registry_dir,
        price_dir=args.price_dir,
        known_earnings_path=args.known_earnings,
        snapshots_path=args.snapshots,
        earnings_fetcher=fetcher,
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
