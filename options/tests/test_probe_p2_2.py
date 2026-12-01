"""Zero-network fixture unit tests for P2.2 live market-hours probe script."""

from __future__ import annotations

import csv
import json
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Mapping

import pytest

from options.core.flags import load_flags
from options.core.market_calendar import US_TZ
from options.core.types import EarningsTiming
from options.research.probe_alpaca import HttpResponse
from options.research.probe_p2_2_live import (
    DEFAULT_UNIVERSE_40_PATH,
    classify_broker_spread_gate,
    evaluate_broker_quotes_p2_2,
    evaluate_earnings_spot_check,
    extract_pre_post_atm_pairs,
    extract_raw_key_names,
    is_us_probe_window,
    load_universe_40,
    parse_occ_symbol,
    pick_10_broker_symbols,
    probe_max_symbols_per_snapshot_call,
    render_p2_2_markdown_section,
    run_item5_upcoming_earnings_csv,
    run_p2_2_probe,
    select_atm_straddles,
    summarize_universe_40_snapshots,
    update_probe_doc_with_p2_2,
)

UTC = timezone.utc


def test_universe_40_counts_and_uniqueness() -> None:
    buckets = load_universe_40(DEFAULT_UNIVERSE_40_PATH)
    assert set(buckets.keys()) == {"mega_cap", "mid_cap", "small_cap"}
    assert len(buckets["mega_cap"]) == 15
    assert len(buckets["mid_cap"]) == 15
    assert len(buckets["small_cap"]) == 10
    all_tickers = [t for ts in buckets.values() for t in ts]
    assert len(all_tickers) == 40
    assert len(set(all_tickers)) == 40


def test_us_probe_window_enforces_mon_fri_0945_to_1545_et() -> None:
    # Sunday -> False
    assert is_us_probe_window(datetime(2026, 11, 29, 11, 0, tzinfo=US_TZ)) is False
    # Monday before 09:45 ET -> False
    assert is_us_probe_window(datetime(2026, 11, 30, 9, 44, tzinfo=US_TZ)) is False
    # Monday 10:30 ET and 15:55 ET -> True
    assert is_us_probe_window(datetime(2026, 11, 30, 10, 30, tzinfo=US_TZ)) is True
    assert is_us_probe_window(datetime(2026, 11, 30, 15, 55, tzinfo=US_TZ)) is True
    # Monday after 15:58 ET -> False
    assert is_us_probe_window(datetime(2026, 11, 30, 15, 59, tzinfo=US_TZ)) is False
    # Thanksgiving holiday -> False
    assert is_us_probe_window(datetime(2026, 11, 26, 11, 0, tzinfo=US_TZ)) is False


def test_select_atm_straddles_picks_nearest_5plus_and_30_dte() -> None:
    assert parse_occ_symbol("AAPL261204C00230000") == ("AAPL", date(2026, 12, 4), "C", 230.0)
    snaps = {
        # 2 DTE (< 5, excluded)
        "AAPL261202C00230000": {},
        "AAPL261202P00230000": {},
        # 7 DTE (nearest 5+DTE)
        "AAPL261207C00225000": {},
        "AAPL261207P00225000": {},
        "AAPL261207C00230000": {},
        "AAPL261207P00230000": {},
        # 31 DTE (closest to 30 DTE)
        "AAPL261231C00230000": {},
        "AAPL261231P00230000": {},
    }
    sel = select_atm_straddles(snaps, spot=229.4, as_of_date=date(2026, 11, 30))
    assert sel["5plus_dte"] == ("AAPL261207C00230000", "AAPL261207P00230000")
    assert sel["30_dte"] == ("AAPL261231C00230000", "AAPL261231P00230000")


def test_broker_quotes_p2_2_median_ratio_and_outside_gt_1_tick() -> None:
    broker = [
        # mid=5.05 -> tick=0.05; indicative bid/ask off by 0.02 (within 1 tick), spread 0.14 vs 0.10 (1.4x)
        {"symbol": "A", "broker_bid": 5.00, "broker_ask": 5.10, "broker_ts_et": "2026-11-30T10:30:00-05:00"},
        # mid=1.05 -> tick=0.01; indicative off by 0.05 (> 1 tick!), spread 0.20 vs 0.10 (2.0x)
        {"symbol": "B", "broker_bid": 1.00, "broker_ask": 1.10, "broker_ts_et": "2026-11-30T10:30:00-05:00"},
    ]
    indicative = {
        "A": {"bid": 4.98, "ask": 5.12},
        "B": {"bid": 0.95, "ask": 1.15},
    }
    res = evaluate_broker_quotes_p2_2(broker, indicative)
    assert res["status"] == "PASS"
    assert res["median_spread_ratio"] == pytest.approx(1.7)
    assert res["share_outside_by_gt_1_tick"] == pytest.approx(0.5)


def test_universe_40_summary_and_raw_key_extraction() -> None:
    snaps_aapl = {
        "AAPL261207C00230000": {
            "latestQuote": {"bp": 4.90, "ap": 5.10, "bs": 10, "as": 10, "t": "2026-11-30T15:29:50Z"},
            "impliedVolatility": 0.28,
            "greeks": {"delta": 0.50, "vega": 0.14},
            # openInterest intentionally absent
        },
        "AAPL261207P00230000": {
            "latestQuote": {"bp": 4.50, "ap": 5.50, "bs": 5, "as": 5, "t": "2026-11-30T15:29:40Z"},
            "impliedVolatility": None,
            "greeks": {},
        },
    }
    keys = extract_raw_key_names(snaps_aapl)
    assert "impliedVolatility" in keys["top_level_keys"]
    assert "openInterest" not in keys["top_level_keys"]
    assert "bp" in keys["latest_quote_keys"]

    summ = summarize_universe_40_snapshots(
        buckets={"mega_cap": ["AAPL"], "small_cap": ["ACHR"]},
        selected_snapshots_by_ticker={"AAPL": snaps_aapl},
        as_of_utc=datetime(2026, 11, 30, 15, 30, 0, tzinfo=UTC),
    )
    assert summ["label"] == "RESEARCH ONLY — NOT PASS/FAIL"
    assert summ["contracts_total"] == 2
    # Call spread = 0.20/5.00 = 4% (<=6%); Put spread = 1.00/5.00 = 20% (>6%) -> 50% <= 6%
    assert summ["buckets"]["mega_cap"]["share_spread_le_6pct"] == pytest.approx(0.5)
    assert summ["buckets"]["mega_cap"]["quote_age_sec_p50"] == pytest.approx(15.0)
    assert summ["overall_field_diagnostics"]["open_interest"]["ABSENT_IN_RESPONSE"] == 2
    assert summ["overall_field_diagnostics"]["iv"]["PARSE_FAILED"] == 1


def test_probe_max_symbols_per_snapshot_call() -> None:
    class BatchStub:
        def get(
            self,
            url: str,
            *,
            headers: Mapping[str, str] | None = None,
            params: Mapping[str, str] | None = None,
            timeout_sec: float = 15.0,
        ) -> HttpResponse:
            syms = (params or {}).get("symbols", "").split(",")
            if len(syms) <= 50:
                return HttpResponse(url=url, status=200, json_body={"snapshots": {s: {} for s in syms}})
            return HttpResponse(url=url, status=400, error="HTTP 400: too many symbols")

    flags = load_flags(env={"OPTIONS_ALPACA_KEY_ID": "PK1", "OPTIONS_ALPACA_SECRET": "SEC1"})
    res = probe_max_symbols_per_snapshot_call(
        BatchStub(), flags, [f"SYM{i}" for i in range(120)], sizes_to_try=(10, 50, 100)
    )
    assert res["max_symbols_http_200"] == 50


def test_upcoming_earnings_csv_and_spot_check_by_bucket(tmp_path: Path) -> None:
    out_csv = tmp_path / "upcoming.csv"

    def fake_fetch(ticker: str) -> list[dict[str, Any]]:
        if ticker == "AAPL":
            return [{"earnings_date": date(2026, 12, 3), "timing": EarningsTiming.AMC, "source": "yfinance", "confirmed_or_estimated": "not_exposed"}]
        if ticker == "ACHR":
            return [{"earnings_date": date(2026, 12, 5), "timing": EarningsTiming.BMO, "source": "yfinance", "confirmed_or_estimated": "not_exposed"}]
        return []

    res = run_item5_upcoming_earnings_csv(
        {"mega_cap": ["AAPL"], "small_cap": ["ACHR"]},
        as_of_date=date(2026, 11, 30),
        out_csv=out_csv,
        fetcher=fake_fetch,
    )
    assert res["upcoming_events_found"] == 2
    assert out_csv.is_file()

    # Before user fills IR columns -> BLOCKED
    assert evaluate_earnings_spot_check(out_csv)["status"] == "BLOCKED"

    # Simulate user filling IR spot-check columns
    rows = list(csv.DictReader(out_csv.open("r", encoding="utf-8")))
    rows[0]["ir_verified_date"] = "2026-12-03"
    rows[0]["ir_verified_timing"] = "AMC"
    rows[1]["ir_verified_date"] = "2026-12-05"
    rows[1]["ir_verified_timing"] = "AMC"  # mismatch vs BMO
    with out_csv.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)

    scored = evaluate_earnings_spot_check(out_csv)
    assert scored["status"] == "PASS"
    assert scored["date_match_rate"] == pytest.approx(1.0)
    assert scored["timing_match_rate"] == pytest.approx(0.5)
    assert scored["by_bucket"]["mega_cap"]["timing_match_rate"] == pytest.approx(1.0)
    assert scored["by_bucket"]["small_cap"]["timing_match_rate"] == pytest.approx(0.0)


def test_off_hours_run_marks_market_hours_items_blocked_and_updates_doc(tmp_path: Path) -> None:
    doc = tmp_path / "ALPACA_PROBE.md"
    doc.write_text(
        "# Probe\n\n## 10. Earnings-Date Source (`yfinance` vs 35 Known Reports)\n\nold\n",
        encoding="utf-8",
    )
    flags = load_flags(env={"OPTIONS_ALPACA_KEY_ID": "PK1", "OPTIONS_ALPACA_SECRET": "SEC1"})
    sunday_et = datetime(2026, 11, 29, 11, 0, tzinfo=US_TZ)

    report = run_p2_2_probe(
        flags=flags,
        earnings_fetcher=lambda _t: [],
        upcoming_csv_path=tmp_path / "upcoming.csv",
        now_et=sunday_et,
    )
    assert report["in_market_hours"] is False
    assert all(row["status"] == "BLOCKED" for row in report["status_matrix"])

    md = render_p2_2_markdown_section(report)
    update_probe_doc_with_p2_2(doc, md)
    updated = doc.read_text(encoding="utf-8")
    assert "historical, expected list not independent" in updated
    assert "## P2.2 Live Market-Hours Probe Completion" in updated
    assert "`BLOCKED`" in updated


def test_per_call_quote_age_pre_post_pairs_and_10_symbol_picker() -> None:
    snaps = {
        # Pre-event expiry: 2 DTE (Dec 2)
        "AAPL261202C00230000": {"impliedVolatility": 0.25, "latestQuote": {"bp": 2.0, "ap": 2.1, "t": "2026-11-30T15:31:55Z"}},
        "AAPL261202P00230000": {"impliedVolatility": 0.26, "latestQuote": {"bp": 2.0, "ap": 2.1, "t": "2026-11-30T15:31:55Z"}},
        # Post-event expiry: 7 DTE (Dec 7)
        "AAPL261207C00230000": {"impliedVolatility": 0.40, "latestQuote": {"bp": 4.0, "ap": 4.2, "t": "2026-11-30T15:31:50Z"}},
        "AAPL261207P00230000": {"impliedVolatility": 0.41, "latestQuote": {"bp": 4.0, "ap": 4.2, "t": "2026-11-30T15:31:52Z"}},
    }
    pairs = extract_pre_post_atm_pairs(snaps, spot=230.0, as_of_date=date(2026, 11, 30))
    assert len(pairs) == 2
    assert pairs[0]["iv_pre"] == pytest.approx(0.25)
    assert pairs[0]["iv_post"] == pytest.approx(0.40)

    # Without pre-event expiry -> iv_pre is None (not fabricated)
    post_only = {k: v for k, v in snaps.items() if "261207" in k}
    pairs_no_pre = extract_pre_post_atm_pairs(post_only, spot=230.0, as_of_date=date(2026, 11, 30))
    assert len(pairs_no_pre) == 2
    assert pairs_no_pre[0]["iv_pre"] is None
    assert pairs_no_pre[0]["iv_post"] == pytest.approx(0.40)

    # Per-call request timestamp computes real age (10s and 8s -> median 9s), even if global as_of_utc was earlier
    summ = summarize_universe_40_snapshots(
        buckets={"mega_cap": ["AAPL"]},
        selected_snapshots_by_ticker={"AAPL": post_only},
        as_of_utc=datetime(2026, 11, 30, 15, 30, 0, tzinfo=UTC),  # earlier start time
        fetched_at_by_ticker={"AAPL": datetime(2026, 11, 30, 15, 32, 0, tzinfo=UTC)},
    )
    assert summ["buckets"]["mega_cap"]["quote_age_sec_p50"] == pytest.approx(9.0)

    # 10-symbol picker selects 4 mega, 3 mid, 3 small
    buckets = {
        "mega_cap": ["M1", "M2", "M3", "M4", "M5"],
        "mid_cap": ["D1", "D2", "D3", "D4"],
        "small_cap": ["S1", "S2", "S3", "S4"],
    }
    fp = {t: (f"{t}C", f"{t}P") for ts in buckets.values() for t in ts}
    picked = pick_10_broker_symbols(buckets, fp)
    assert len(picked) == 10
    assert sum(1 for r in picked if r["bucket"] == "mega_cap") == 4
    assert sum(1 for r in picked if r["bucket"] == "mid_cap") == 3
    assert sum(1 for r in picked if r["bucket"] == "small_cap") == 3


def test_broker_spread_ratio_1_5x_mechanical_decision_rule() -> None:
    # <= 1.5x on >= 8 valid pairs -> conservative proxy accepted (PROVISIONAL cap stays)
    ok_boundary = classify_broker_spread_gate(median_spread_ratio=1.50, valid_pairs=8)
    assert ok_boundary["decision"] == "INDICATIVE_ACCEPTED_AS_CONSERVATIVE_PROXY"

    ok_low = classify_broker_spread_gate(median_spread_ratio=1.20, valid_pairs=10)
    assert ok_low["decision"] == "INDICATIVE_ACCEPTED_AS_CONSERVATIVE_PROXY"

    # > 1.5x on >= 8 valid pairs -> rejected for H0 & FULL, price OPRA
    rej = classify_broker_spread_gate(median_spread_ratio=1.51, valid_pairs=9)
    assert rej["decision"] == "INDICATIVE_REJECTED_FOR_COSTS"
    assert "OPRA" in rej["reason"]

    # Fewer than 8 valid pairs -> INCONCLUSIVE_REPEAT (never pass/fail)
    short = classify_broker_spread_gate(median_spread_ratio=1.10, valid_pairs=7)
    assert short["decision"] == "INCONCLUSIVE_REPEAT"
    assert "inconclusive, repeat" in short["reason"]
    assert classify_broker_spread_gate(median_spread_ratio=None, valid_pairs=10)["decision"] == "INCONCLUSIVE_REPEAT"

    # Pairs > 90 seconds apart are excluded cleanly without adjusting
    b_rows = [
        {"symbol": "FRESH", "broker_bid": 4.00, "broker_ask": 4.10, "broker_ts_et": "2026-12-01T10:00:00-05:00"},
        {"symbol": "STALE", "broker_bid": 4.00, "broker_ask": 4.10, "broker_ts_et": "2026-12-01T10:00:00-05:00"},
    ]
    ind = {
        "FRESH": {"bid": 3.98, "ask": 4.12, "alpaca_ts_et": "2026-12-01T10:01:00-05:00"},  # 60s <= 90s -> valid
        "STALE": {"bid": 3.50, "ask": 4.50, "alpaca_ts_et": "2026-12-01T10:02:00-05:00"},  # 120s > 90s -> excluded
    }
    res = evaluate_broker_quotes_p2_2(b_rows, ind)
    assert res["valid_pairs"] == 1
    assert res["excluded_stale_pairs"] == 1
    assert res["median_spread_ratio"] == pytest.approx(1.4)  # only FRESH used; STALE excluded
    assert res["spread_ratio_decision"]["decision"] == "INCONCLUSIVE_REPEAT"
