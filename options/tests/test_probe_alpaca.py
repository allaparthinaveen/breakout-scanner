"""Fixture-only unit tests for P2 options/research/probe_alpaca.py (no network)."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

import pytest

from options.core.flags import OptionsConfigError, OptionsFlags, load_flags
from options.core.market_calendar import US_TZ
from options.core.types import EarningsTiming
from options.research.probe_alpaca import (
    HttpResponse,
    PROD_DATA_HOST,
    SANDBOX_DATA_HOST,
    classify_et_timestamp_timing,
    compare_broker_quotes,
    inspect_snapshot_fields,
    probe_yfinance_earnings,
    render_probe_markdown,
    run_probe,
)

FIXTURE_PATH = Path(__file__).resolve().parent / "fixtures" / "alpaca_probe_fixtures.json"
KNOWN_EARNINGS_PATH = Path(__file__).resolve().parents[1] / "research" / "known_earnings_20.json"
UTC = timezone.utc


class FakeReadOnlyHttpClient:
    """Deterministic fixture-backed ReadOnlyHttpClient (zero network)."""

    def __init__(self, fixtures: Mapping[str, Any], *, fail_429_after: int | None = None) -> None:
        self.fixtures = fixtures
        self.fail_429_after = fail_429_after
        self.calls: list[tuple[str, dict[str, str]]] = []

    def get(
        self,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        params: Mapping[str, str] | None = None,
        timeout_sec: float = 15.0,
    ) -> HttpResponse:
        p = dict(params or {})
        self.calls.append((url, p))

        if self.fail_429_after is not None and len(self.calls) >= self.fail_429_after:
            return HttpResponse(
                url=url,
                status=429,
                headers={"x-ratelimit-limit": "200", "x-ratelimit-remaining": "0"},
                json_body={"message": "too many requests"},
                text_snippet='{"message": "too many requests"}',
                error="HTTP 429: Too Many Requests",
            )

        if "/v2/account" in url:
            f = self.fixtures["account_paper"]
            return HttpResponse(url=url, status=f["status"], json_body=f["body"])

        if url.startswith(SANDBOX_DATA_HOST):
            f = self.fixtures["sandbox_snapshots_indicative"]
            return HttpResponse(url=url, status=f["status"], json_body=f["body"])

        if url.startswith(PROD_DATA_HOST) and "/snapshots/" in url:
            if p.get("feed") == "opra":
                f = self.fixtures["prod_snapshots_opra_forbidden"]
                return HttpResponse(
                    url=url,
                    status=f["status"],
                    json_body=f["body"],
                    text_snippet=json.dumps(f["body"]),
                    error="HTTP 403: Forbidden",
                )
            f = self.fixtures["prod_snapshots_indicative"]
            return HttpResponse(
                url=url,
                status=f["status"],
                headers=dict(f.get("headers", {})),
                json_body=f["body"],
            )

        if "/quotes/latest" in url:
            if p.get("feed") == "opra":
                return HttpResponse(url=url, status=403, error="HTTP 403: Forbidden")
            f = self.fixtures["latest_quotes_indicative"]
            return HttpResponse(url=url, status=f["status"], json_body=f["body"])

        if "/bars" in url and p.get("symbols") == "AAPL240315C00180000":
            f = self.fixtures["bars_2024"]
            return HttpResponse(url=url, status=f["status"], json_body=f["body"])

        # Simulate 15-min restriction on recent bars/quotes/trades
        if p.get("end") is None and ("/bars" in url or "/quotes" in url or "/trades" in url):
            return HttpResponse(
                url=url,
                status=403,
                json_body={"message": "subscription does not permit querying recent data"},
                text_snippet="subscription does not permit querying recent data",
                error="HTTP 403: Forbidden",
            )

        return HttpResponse(url=url, status=200, json_body={})


def test_five_dimensions_and_report_render_with_fixtures() -> None:
    fixtures = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    client = FakeReadOnlyHttpClient(fixtures)
    flags = load_flags(
        env={
            "OPTIONS_ALPACA_KEY_ID": "PKTEST123",
            "OPTIONS_ALPACA_SECRET": "SECRET123",
            "OPTIONS_ALPACA_ENV": "paper",
        }
    )

    def fake_yf(ticker: str) -> list[datetime]:
        if ticker == "AAPL":
            return [datetime(2025, 1, 30, 16, 30, tzinfo=US_TZ)]
        if ticker == "JPM":
            return [datetime(2025, 1, 15, 7, 0, tzinfo=US_TZ)]
        if ticker == "MSFT":
            return [datetime(2025, 1, 29, 0, 0, tzinfo=US_TZ)]  # Midnight -> UNKNOWN timing
        return []

    report = run_probe(
        flags=flags,
        http_client=client,
        yfinance_fetcher=fake_yf,
        broker_quotes=fixtures["broker_quotes_sample"],
        known_earnings_path=KNOWN_EARNINGS_PATH,
        burst_calls=3,
        now_utc=datetime(2026, 5, 5, 20, 0, tzinfo=UTC),
    )

    assert report["credentials_present"] is True
    assert report["dim1_account_env"]["account_number_prefix"] == "PA"
    assert report["dim2_api_auth"]["authenticated"] is True
    assert report["dim3_market_data_host"]["prod_contracts"] == 2
    assert report["dim3_market_data_host"]["sandbox_contracts"] == 1
    assert report["dim3_market_data_host"]["overlapping_symbols"] == []
    assert report["dim4_subscription"]["feeds"]["indicative"]["http_status"] == 200
    assert report["dim4_subscription"]["feeds"]["opra"]["http_status"] == 403

    # Field inventory preserves missing None fields without fabricating
    fc = report["dim5_feed_quality"]["feeds"]["indicative"]["inventory"]["field_counts"]
    assert fc["bid"] == 2
    assert fc["bid_size"] == 1  # second contract had bid_size=null
    assert fc["iv"] == 1        # second contract had iv=null
    assert fc["open_interest"] == 1

    # 2024 historical depth
    bars_2024 = [
        c for c in report["history_depth"]["checks"] if c["era"] == "2024-Q1" and c["endpoint"] == "bars"
    ]
    assert bars_2024[0]["records_returned"] == 1

    # Broker quote comparison: indicative spread 0.20 vs broker spread 0.10 -> 2.0x
    bc = report["broker_comparison"]
    assert bc["contracts_compared"] == 3
    assert bc["matched_indicative"] == 2
    assert bc["mean_spread_ratio"] == pytest.approx(2.0)

    # yfinance benchmark counts (20 mega-cap 2025 + 10 pre-2024 + 5 non-mega-cap = 35)
    yf = report["yfinance_earnings"]
    assert yf["total_events"] == 35
    assert yf["date_exact"] == 3
    assert yf["timing_exact"] == 2      # AAPL AMC + JPM BMO
    assert yf["timing_unknown"] == 33   # MSFT midnight + 32 missing

    md = render_probe_markdown(report)
    assert "1. Account Environment" in md
    assert "3. Market-Data Host (Production vs Sandbox)" in md
    assert "6. 15-Minute Historical Restriction" in md
    assert "9. Indicative vs Real Broker Quotes" in md
    assert "10. Earnings-Date Source" in md


def test_missing_credentials_marks_not_run_never_fabricates() -> None:
    flags = load_flags(env={})
    report = run_probe(flags=flags, run_yfinance=False)

    assert report["credentials_present"] is False
    assert "dim1_account_env" not in report
    md = render_probe_markdown(report)
    assert "NOT_RUN" in md
    assert "AWAITING_USER_INPUT" in md


def test_classify_et_timestamp_timing_rules() -> None:
    assert classify_et_timestamp_timing(datetime(2025, 1, 15, 7, 0, tzinfo=US_TZ)) == EarningsTiming.BMO
    assert classify_et_timestamp_timing(datetime(2025, 1, 30, 16, 30, tzinfo=US_TZ)) == EarningsTiming.AMC
    assert classify_et_timestamp_timing(datetime(2025, 1, 29, 0, 0, tzinfo=US_TZ)) == EarningsTiming.UNKNOWN
    assert classify_et_timestamp_timing(datetime(2025, 1, 29, 12, 0, tzinfo=US_TZ)) == EarningsTiming.UNKNOWN
    assert classify_et_timestamp_timing(datetime(2025, 1, 29, 16, 30)) == EarningsTiming.UNKNOWN  # naive


def test_broker_comparison_handles_missing_indicative_without_crashing() -> None:
    res = compare_broker_quotes(
        [{"symbol": "XYZ", "broker_bid": 2.0, "broker_ask": 2.2}],
        {},
    )
    assert res["matched_indicative"] == 0
    assert res["mean_abs_mid_diff"] is None
    assert res["rows"][0].indicative_bid is None


def test_probe_refuses_live_mode_and_non_paper_env() -> None:
    with pytest.raises(OptionsConfigError):
        OptionsFlags(mode="live")
    with pytest.raises(OptionsConfigError):
        OptionsFlags(alpaca_env="live")


def test_yfinance_error_handling_records_error_cleanly() -> None:
    def boom(_ticker: str) -> list[datetime]:
        raise RuntimeError("offline")

    res = probe_yfinance_earnings(
        [{"ticker": "AAPL", "expected_date": "2025-01-30", "expected_timing": "AMC"}],
        fetcher=boom,
    )
    assert res["errors"] == 1
    assert res["rows"][0]["date_match"] == "ERROR"


def test_inspect_snapshot_fields_handles_empty() -> None:
    inv = inspect_snapshot_fields({})
    assert inv["contracts_returned"] == 0
    assert all(v == 0 for v in inv["field_counts"].values())


def test_known_earnings_benchmark_cohorts_and_provenance() -> None:
    data = json.loads(KNOWN_EARNINGS_PATH.read_text(encoding="utf-8"))
    events = data["events"]
    assert len(events) == 35
    pre_2024 = [e for e in events if e["expected_date"] < "2024-01-01"]
    non_mega = [e for e in events if e.get("cohort") == "non_mega_cap"]
    assert len(pre_2024) == 10
    assert len(non_mega) == 5
    assert all(bool(e.get("source")) for e in events)
