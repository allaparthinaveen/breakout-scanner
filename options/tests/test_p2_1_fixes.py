"""Offline fixture tests for P2.1 fixes: n<30 guard, Addendum A, rate limiter, confirmed earnings."""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Mapping

import pytest

from options.core.costs import default_us_cost_schedule
from options.core.data_quality import (
    EarningsFetchRecord,
    RejectionReason,
    validate_confirmed_earnings,
)
from options.core.ledger import load_frozen_registry
from options.core.market_calendar import US_TZ
from options.core.rate_limiter import (
    RateLimitedHttpClient,
    SlidingWindowRateLimiter,
    batch_symbols,
    fetch_snapshots_batched,
)
from options.core.stats import (
    NOT_INTERPRETABLE_LABEL,
    compute_experiment_metrics,
    format_metric_guarded,
)
from options.core.types import EarningsTiming, Market
from options.research.backtest_us import (
    BarOnlyEventInput,
    evaluate_bar_only_dev,
    evaluate_h0_cost_gate,
    render_dev_memo_markdown,
)
from options.research.probe_alpaca import HttpResponse

UTC = timezone.utc
REGISTRY_DIR = Path(__file__).resolve().parents[1] / "registry"
MEMO_PATH = Path(__file__).resolve().parents[1] / "research" / "reports" / "P3_DEV_BACKTEST_MEMO.md"


# --- Item 1: n < 30 report guard ---


def test_stats_n_under_30_guard_always_shows_count() -> None:
    fmt = lambda v: f"{v * 100.0:+.2f}%"  # noqa: E731
    assert format_metric_guarded(0.25, n=0, formatter=fmt) == NOT_INTERPRETABLE_LABEL
    assert format_metric_guarded(0.25, n=4, formatter=fmt) == NOT_INTERPRETABLE_LABEL
    assert format_metric_guarded(0.25, n=29, formatter=fmt) == NOT_INTERPRETABLE_LABEL
    assert format_metric_guarded(0.25, n=30, formatter=fmt) == "+25.00%"
    assert format_metric_guarded(None, n=30, formatter=fmt) == "N/A"

    small = compute_experiment_metrics([0.2, 0.3, -0.1, 0.4], n_resamples=200, seed=1)
    assert small.is_interpretable is False
    summary_small = small.render_summary()
    assert summary_small["sample_size"] == 4
    assert summary_small["expectancy"] == NOT_INTERPRETABLE_LABEL
    assert summary_small["win_rate"] == NOT_INTERPRETABLE_LABEL
    assert summary_small["bootstrap_ci_lower"] == NOT_INTERPRETABLE_LABEL

    large = compute_experiment_metrics([0.10] * 30, n_resamples=200, seed=1)
    assert large.is_interpretable is True
    summary_large = large.render_summary()
    assert summary_large["sample_size"] == 30
    assert summary_large["expectancy"] == "+10.00%"


def test_backtest_report_renders_n_under_30_not_interpretable_and_preserves_counts() -> None:
    h0_reg = load_frozen_registry(REGISTRY_DIR / "H0-US-v1.json")
    h1a_reg = load_frozen_registry(REGISTRY_DIR / "H1a-US-v1.json")
    us_costs = default_us_cost_schedule()

    item = BarOnlyEventInput(
        signal_id="h1a-bar-1",
        ticker="AAPL",
        strategy_id="H1a",
        earnings_date=date(2025, 1, 30),
        expiry=date(2025, 2, 7),
        strike=200.0,
        call_symbol="AAPL250207C00200000",
        put_symbol="AAPL250207P00200000",
        spot_entry=200.0,
        spot_exit=220.0,
        call_entry_close=5.0,
        put_entry_close=4.0,
        call_exit_close=20.0,
        put_exit_close=0.5,
    )
    bar_summ = evaluate_bar_only_dev(
        [item] * 4,
        total_2024plus_events=4,
        realized_by_ticker={},
        registry=h1a_reg,
        cost_schedule=us_costs,
    )
    h0 = evaluate_h0_cost_gate([], h0_registry=h0_reg, cost_schedule=us_costs)
    md = render_dev_memo_markdown(
        generated_utc="2026-11-29T00:00:00+00:00",
        realized_summaries=[],
        h0=h0,
        strategies=[],
        historical_snapshots_source="NONE",
        bar_only_summaries=[bar_summ],
    )
    assert NOT_INTERPRETABLE_LABEL in md
    assert "| 4 |" in md


# --- Item 2: P3.2 memo Addendum A ---


def test_p3_2_memo_contains_appended_addendum_a() -> None:
    text = MEMO_PATH.read_text(encoding="utf-8")
    assert "## Addendum A" in text
    assert "horizon mismatch" in text.lower()
    assert NOT_INTERPRETABLE_LABEL in text
    assert "trade-bar" in text.lower()
    assert "hindsight-biased" in text.lower()


# --- Item 5: Rate limiter with fake clock ---


class FakeClock:
    def __init__(self, start_mono: float = 1000.0, start_wall: float = 1700000000.0) -> None:
        self.mono = start_mono
        self.wall = start_wall
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.mono

    def time(self) -> float:
        return self.wall

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.mono += seconds
        self.wall += seconds


class StubHttpClient:
    def __init__(self, responses: list[HttpResponse]) -> None:
        self._responses = list(responses)
        self.calls: list[tuple[str, dict[str, str]]] = []

    def get(
        self,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        params: Mapping[str, str] | None = None,
        timeout_sec: float = 15.0,
    ) -> HttpResponse:
        self.calls.append((url, dict(params or {})))
        if self._responses:
            return self._responses.pop(0)
        return HttpResponse(url=url, status=200, json_body={"snapshots": {}})


def test_rate_limiter_enforces_150_cap_and_sliding_window_with_fake_clock() -> None:
    with pytest.raises(ValueError, match="150"):
        SlidingWindowRateLimiter(max_calls_per_minute=151)

    clk = FakeClock()
    limiter = SlidingWindowRateLimiter(
        max_calls_per_minute=3,
        window_seconds=60.0,
        clock=clk.monotonic,
        wall_clock=clk.time,
        sleeper=clk.sleep,
    )
    assert limiter.acquire() == 0.0
    clk.mono += 10.0
    assert limiter.acquire() == 0.0
    clk.mono += 10.0
    assert limiter.acquire() == 0.0
    # 4th call at t=1020 must wait 40s until t=1060 when the 1st call expires
    slept = limiter.acquire()
    assert slept == pytest.approx(40.0)
    assert clk.sleeps == [40.0]


def test_rate_limited_client_honours_429_retry_after_exp_backoff_and_headers() -> None:
    clk = FakeClock(start_mono=100.0, start_wall=2000.0)
    limiter = SlidingWindowRateLimiter(
        max_calls_per_minute=150,
        clock=clk.monotonic,
        wall_clock=clk.time,
        sleeper=clk.sleep,
    )
    stub = StubHttpClient(
        [
            HttpResponse(url="u", status=429, headers={"retry-after": "5"}),
            HttpResponse(url="u", status=429, headers={}),  # exp backoff attempt=1 -> 2.0s
            HttpResponse(
                url="u",
                status=200,
                headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": "2020"},
                json_body={"ok": True},
            ),
            HttpResponse(url="u", status=200, json_body={"ok": True}),
        ]
    )
    client = RateLimitedHttpClient(
        stub,
        limiter=limiter,
        max_retries_429=3,
        base_backoff_sec=1.0,
        sleeper=clk.sleep,
    )
    resp1 = client.get("https://data.alpaca.markets/test")
    assert resp1.status == 200
    assert client.retries_429 == 2
    # Retry 1 slept 5.0s (Retry-After), retry 2 slept 2.0s (exp backoff 1*2^1)
    assert clk.sleeps == [5.0, 2.0]

    # Next call sees x-ratelimit-remaining=0 with reset at wall=2020 (current wall=2007 -> waits 13s)
    resp2 = client.get("https://data.alpaca.markets/test")
    assert resp2.status == 200
    assert clk.sleeps[-1] == pytest.approx(13.0)


def test_batch_symbols_and_fetch_snapshots_batched() -> None:
    assert batch_symbols(["A", "B", "A", "C", "D"], batch_size=2) == [["A", "B"], ["C", "D"]]

    stub = StubHttpClient(
        [
            HttpResponse(url="u", status=200, json_body={"snapshots": {"A": {"v": 1}, "B": {"v": 2}}}),
            HttpResponse(url="u", status=200, json_body={"snapshots": {"C": {"v": 3}}}),
        ]
    )
    merged, resps = fetch_snapshots_batched(
        stub,
        base_url="https://data.alpaca.markets/v1beta1/options/snapshots",
        symbols=["A", "B", "C"],
        headers={"APCA-API-KEY-ID": "k"},
        batch_size=2,
    )
    assert len(resps) == 2
    assert set(merged.keys()) == {"A", "B", "C"}
    assert stub.calls[0][1]["symbols"] == "A,B"
    assert stub.calls[1][1]["symbols"] == "C"


# --- Item 6: Earnings confirmed rule ---


def test_confirmed_earnings_rule_passes_only_with_matching_morning_and_pre_entry() -> None:
    session_day = date(2026, 5, 5)
    cutoff = datetime(2026, 5, 5, 15, 55, tzinfo=US_TZ)
    morning = EarningsFetchRecord(
        underlying="AAPL",
        market=Market.US,
        earnings_date=date(2026, 5, 5),
        timing=EarningsTiming.AMC,
        source="yfinance",
        fetched_ts=datetime(2026, 5, 5, 8, 30, tzinfo=US_TZ),
    )
    pre_entry = EarningsFetchRecord(
        underlying="AAPL",
        market=Market.US,
        earnings_date=date(2026, 5, 5),
        timing=EarningsTiming.AMC,
        source="yfinance",
        fetched_ts=datetime(2026, 5, 5, 15, 45, tzinfo=US_TZ),
    )

    ok = validate_confirmed_earnings(
        morning, pre_entry, entry_session_date=session_day, entry_cutoff_dt=cutoff
    )
    assert ok.is_confirmed is True
    assert ok.source == "yfinance"
    assert ok.morning_fetched_ts == morning.fetched_ts
    assert ok.pre_entry_fetched_ts == pre_entry.fetched_ts
    row = ok.to_dict()
    assert row["source"] == "yfinance"
    assert row["morning_fetched_ts"] is not None
    assert row["pre_entry_fetched_ts"] is not None

    # Missing morning fetch -> REJECT
    no_m = validate_confirmed_earnings(
        None, pre_entry, entry_session_date=session_day, entry_cutoff_dt=cutoff
    )
    assert no_m.is_confirmed is False
    assert RejectionReason.MISSING_EARNINGS_REVALIDATION in no_m.rejection_reasons

    # Date drift between morning & pre-entry -> REJECT
    drifted = EarningsFetchRecord(
        underlying="AAPL",
        market=Market.US,
        earnings_date=date(2026, 5, 6),
        timing=EarningsTiming.AMC,
        source="yfinance",
        fetched_ts=datetime(2026, 5, 5, 15, 45, tzinfo=US_TZ),
    )
    res_drift = validate_confirmed_earnings(
        morning, drifted, entry_session_date=session_day, entry_cutoff_dt=cutoff
    )
    assert res_drift.is_confirmed is False
    assert RejectionReason.EARNINGS_REVALIDATION_MISMATCH in res_drift.rejection_reasons

    # UNKNOWN timing -> REJECT
    unk = EarningsFetchRecord(
        underlying="AAPL",
        market=Market.US,
        earnings_date=date(2026, 5, 5),
        timing=EarningsTiming.UNKNOWN,
        source="yfinance",
        fetched_ts=datetime(2026, 5, 5, 15, 45, tzinfo=US_TZ),
    )
    res_unk = validate_confirmed_earnings(
        morning, unk, entry_session_date=session_day, entry_cutoff_dt=cutoff
    )
    assert res_unk.is_confirmed is False
    assert RejectionReason.MISSING_EARNINGS_DATE_OR_TIMING in res_unk.rejection_reasons

    # Unnamed source -> REJECT
    unnamed = EarningsFetchRecord(
        underlying="AAPL",
        market=Market.US,
        earnings_date=date(2026, 5, 5),
        timing=EarningsTiming.AMC,
        source="   ",
        fetched_ts=datetime(2026, 5, 5, 15, 45, tzinfo=US_TZ),
    )
    res_src = validate_confirmed_earnings(
        morning, unnamed, entry_session_date=session_day, entry_cutoff_dt=cutoff
    )
    assert res_src.is_confirmed is False
    assert RejectionReason.MISSING_EARNINGS_SOURCE in res_src.rejection_reasons

    # Morning fetch taken in afternoon -> REJECT
    late_morning = EarningsFetchRecord(
        underlying="AAPL",
        market=Market.US,
        earnings_date=date(2026, 5, 5),
        timing=EarningsTiming.AMC,
        source="yfinance",
        fetched_ts=datetime(2026, 5, 5, 13, 0, tzinfo=US_TZ),
    )
    res_late = validate_confirmed_earnings(
        late_morning, pre_entry, entry_session_date=session_day, entry_cutoff_dt=cutoff
    )
    assert res_late.is_confirmed is False
    assert RejectionReason.MISSING_EARNINGS_REVALIDATION in res_late.rejection_reasons
