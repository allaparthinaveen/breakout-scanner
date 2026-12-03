"""Zero-network unit tests for N0 NSE broker bake-off harness, import/URL guards, and criteria."""

from __future__ import annotations

import ast
import io
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping

import pytest

from options.core.flags import load_flags
from options.core.market_calendar import NSE_TZ
from options.nse.research.guards import (
    GuardedNseDataHttpClient,
    NseMarketDataGuardError,
    assert_market_data_only_url,
    assert_no_forbidden_nse_imports,
)
from options.nse.research.probe_nse_broker import (
    NseBrokerCredentials,
    UpstoxDataAdapter,
    evaluate_nse_quote_accuracy_pairs,
    format_nse_pairs_summary,
    is_nse_market_hours,
    parse_nse_pair_line,
    render_n0_bakeoff_markdown,
    run_n0_bakeoff,
    run_nse_pair_interactive,
    run_nse_session_stability_test,
    score_nse_stability_report,
    should_escalate_past_upstox,
    summarize_nse_pairs_jsonl,
)
from options.research.probe_alpaca import HttpResponse

NSE_DIR = Path(__file__).resolve().parents[1] / "nse"
DOCS_DIR = Path(__file__).resolve().parents[1] / "docs"


# --- 1. Import guard & market-data-only endpoint guard tests ---


def test_nse_import_guard_ast_and_runtime() -> None:
    forbidden = (
        "breakout_scanner",
        "options.us",
        "options.alerts",
        "alpaca.trading",
        "alpaca_trade_api",
        "upstox_client",
        "kiteconnect",
        "growwapi",
    )
    py_files = sorted(NSE_DIR.rglob("*.py"))
    assert len(py_files) >= 3
    for py_file in py_files:
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not any(
                        alias.name == f or alias.name.startswith(f"{f}.") for f in forbidden
                    ), f"Forbidden import {alias.name!r} in {py_file}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not any(
                    node.module == f or node.module.startswith(f"{f}.") for f in forbidden
                ), f"Forbidden from-import {node.module!r} in {py_file}"

    # Runtime import guard catches execution SDKs and legacy scanner
    assert_no_forbidden_nse_imports({"json": object(), "options.core.flags": object()})
    for bad_mod in ("kiteconnect", "upstox_client.api.order_api", "growwapi", "breakout_scanner.engine"):
        with pytest.raises(NseMarketDataGuardError):
            assert_no_forbidden_nse_imports({bad_mod: object()})


def test_nse_url_guard_refuses_order_gtt_portfolio_and_allows_market_data() -> None:
    # Allowed read-only market-data URLs
    for ok_url in (
        "https://api.upstox.com/v2/market-quote/quotes",
        "https://api.upstox.com/v2/option/chain",
        "https://api.upstox.com/v3/feed/market-data-feed/authorize",
        "https://api.upstox.com/v2/historical-candle/NSE_FO%7C12345/1minute/2026-12-03/2026-11-28",
        "https://api.kite.trade/quote",
        "https://api.kite.trade/instruments/NFO",
        "https://api.groww.in/v1/live-data/quote",
    ):
        assert_market_data_only_url(ok_url)

    # Refused order, GTT, portfolio, holdings, positions, margins, funds, HTTP, unknown host
    for bad_url in (
        "https://api.upstox.com/v2/order/place",
        "https://api.upstox.com/v2/portfolio/short-term-positions",
        "https://api.upstox.com/v2/portfolio/long-term-holdings",
        "https://api.kite.trade/orders/regular",
        "https://api.kite.trade/gtt/triggers",
        "https://api.kite.trade/portfolio/positions",
        "https://api.kite.trade/user/margins",
        "https://api.groww.in/v1/order/create",
        "http://api.upstox.com/v2/market-quote/quotes",
        "https://evil.example.com/v2/market-quote/quotes",
    ):
        with pytest.raises(NseMarketDataGuardError):
            assert_market_data_only_url(bad_url)

    # Guarded client exposes only GET (no post/put/delete) and enforces URL guard
    guarded = GuardedNseDataHttpClient()
    assert not hasattr(guarded, "post")
    assert not hasattr(guarded, "delete")
    with pytest.raises(NseMarketDataGuardError):
        guarded.get("https://api.upstox.com/v2/order/place")


# --- 2. NSE market-hours & default-OFF flag gate ---


def test_nse_market_hours_and_default_off_blocking(tmp_path: Path) -> None:
    assert is_nse_market_hours(datetime(2026, 12, 3, 10, 0, tzinfo=NSE_TZ)) is True   # Thu 10:00 IST
    assert is_nse_market_hours(datetime(2026, 12, 3, 9, 14, tzinfo=NSE_TZ)) is False  # before open
    assert is_nse_market_hours(datetime(2026, 12, 3, 15, 31, tzinfo=NSE_TZ)) is False # after close
    assert is_nse_market_hours(datetime(2026, 12, 6, 11, 0, tzinfo=NSE_TZ)) is False  # Sunday

    called: list[str] = []

    class NeverCallStub:
        def get(self, url: str, **kwargs: Any) -> HttpResponse:
            called.append(url)
            return HttpResponse(url=url, status=200, json_body={})

    # Default flags OFF -> blocked with zero HTTP calls
    flags_off = load_flags(env={})
    res_off = run_n0_bakeoff(
        flags=flags_off,
        creds=NseBrokerCredentials(upstox_access_token="tok"),
        http_client=NeverCallStub(),
        now_ist=datetime(2026, 12, 3, 10, 30, tzinfo=NSE_TZ),
        raw_dir=tmp_path / "raw",
    )
    assert called == []
    assert res_off["brokers"]["upstox"]["criteria"]["1_realtime_quotes"]["status"] == "BLOCKED"
    assert res_off["escalated_past_upstox"] is False

    # Enabled, but off-hours -> blocked with zero HTTP calls
    flags_on = load_flags(env={"OPTIONS_NSE_ENABLED": "true"})
    res_oh = run_n0_bakeoff(
        flags=flags_on,
        creds=NseBrokerCredentials(upstox_access_token="tok"),
        http_client=NeverCallStub(),
        now_ist=datetime(2026, 12, 3, 16, 15, tzinfo=NSE_TZ),
        raw_dir=tmp_path / "raw",
    )
    assert called == []
    assert res_oh["brokers"]["upstox"]["in_nse_market_hours"] is False
    assert res_oh["brokers"]["upstox"]["criteria"]["1_realtime_quotes"]["status"] == "BLOCKED"


# --- 3. Upstox-first escalation, field diagnostics (ABSENT vs PARSE_FAILED), raw redaction ---


class _BrokerStub:
    def __init__(self, *, upstox_fail_hist: bool = False) -> None:
        self.urls: list[str] = []
        self.upstox_fail_hist = upstox_fail_hist

    def get(
        self,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        params: Mapping[str, str] | None = None,
        timeout_sec: float = 15.0,
    ) -> HttpResponse:
        self.urls.append(url)
        if "api.upstox.com/v2/market-quote/quotes" in url:
            return HttpResponse(
                url=url,
                status=200,
                json_body={
                    "data": {
                        "NSE_FO|NIFTY_SAMPLE": {
                            "instrument_token": "NSE_FO|NIFTY_SAMPLE",
                            "timestamp": "2026-12-03T10:30:00+05:30",
                            "oi": 150000,
                            "volume": 42000,
                            "depth": {
                                "buy": [{"price": 120.50, "quantity": 75}],
                                "sell": [{"price": 121.00, "quantity": 150}],
                            },
                        },
                        "NSE_FO|RELIANCE_SAMPLE": {
                            "instrument_token": "NSE_FO|RELIANCE_SAMPLE",
                            "timestamp": "2026-12-03T10:30:01+05:30",
                            "oi": 80000,
                            "volume": 12000,
                            "iv": "bad_float",  # triggers PARSE_FAILED!
                            "depth": {
                                "buy": [{"price": 32.10, "quantity": 250}],
                                "sell": [{"price": 32.45, "quantity": 500}],
                            },
                        },
                    }
                },
            )
        if "api.upstox.com/v2/option/chain" in url:
            return HttpResponse(
                url=url,
                status=200,
                json_body={
                    "data": [
                        {
                            "call_options": {
                                "instrument_key": "NSE_FO|NIFTY_CE",
                                "market_data": {
                                    "bid_price": 120.5,
                                    "ask_price": 121.0,
                                    "bid_qty": 75,
                                    "ask_qty": 75,
                                    "oi": 150000,
                                    "volume": 40000,
                                    "ltt": "2026-12-03T10:30:00+05:30",
                                },
                                "option_greeks": {"iv": 14.2, "delta": 0.51, "gamma": 0.001, "theta": -12.0, "vega": 8.5},
                            }
                        }
                    ]
                },
            )
        if "api.upstox.com/v3/feed/market-data-feed/authorize" in url:
            return HttpResponse(
                url=url,
                status=200,
                json_body={"data": {"authorized_redirect_uri": "wss://feed.upstox.com/live"}},
            )
        if "api.upstox.com/v2/historical-candle" in url:
            if self.upstox_fail_hist:
                return HttpResponse(url=url, status=404, json_body={}, error="HTTP 404")
            return HttpResponse(
                url=url,
                status=200,
                json_body={"data": {"candles": [["2026-12-03T09:15:00+05:30", 120, 122, 119, 121, 500, 150000]]}},
            )
        if "api.upstox.com/v2/expired-instruments/expiries" in url:
            if self.upstox_fail_hist:
                return HttpResponse(url=url, status=404, json_body={}, error="HTTP 404")
            return HttpResponse(url=url, status=200, json_body={"data": ["2026-11-26"]})
        # Groww / Zerodha fallback endpoints
        return HttpResponse(url=url, status=200, json_body={})


def test_upstox_first_no_escalation_when_passing_and_escalates_on_fail(tmp_path: Path) -> None:
    flags_on = load_flags(env={"OPTIONS_NSE_ENABLED": "true"})
    creds = NseBrokerCredentials(
        upstox_access_token="SECRET_UPSTOX_TOK",
        groww_access_token="SECRET_GROWW_TOK",
        zerodha_api_key="ZKEY",
        zerodha_access_token="ZTOK",
    )
    ist_open = datetime(2026, 12, 3, 10, 30, tzinfo=NSE_TZ)

    # Case A: Upstox passes Criteria 1-4 -> do NOT escalate to Groww/Zerodha
    stub_ok = _BrokerStub(upstox_fail_hist=False)
    res_ok = run_n0_bakeoff(
        flags=flags_on,
        creds=creds,
        http_client=stub_ok,
        now_ist=ist_open,
        raw_dir=tmp_path / "raw_ok",
    )
    assert res_ok["escalated_past_upstox"] is False
    assert all("api.upstox.com" in u for u in stub_ok.urls)
    up_ok = res_ok["brokers"]["upstox"]
    assert up_ok["criteria"]["1_realtime_quotes"]["status"] == "PASS"
    assert up_ok["criteria"]["2_option_chain"]["status"] == "PASS"
    assert up_ok["criteria"]["4_historical_and_expired"]["status"] == "PASS"
    # Verify explicit ABSENT_IN_RESPONSE vs PARSE_FAILED distinction on iv
    assert up_ok["field_diagnostics_quotes"]["iv"]["ABSENT_IN_RESPONSE"] == 1
    assert up_ok["field_diagnostics_quotes"]["iv"]["PARSE_FAILED"] == 1

    # Verify redacted raw dumps never leak secret token
    assert len(up_ok["raw_files_saved"]) >= 4
    for rf in up_ok["raw_files_saved"]:
        raw_text = Path(rf).read_text(encoding="utf-8")
        assert "SECRET_UPSTOX_TOK" not in raw_text

    # Case B: Upstox fails Criterion 4 (historical) -> escalates to Groww & Zerodha
    stub_fail = _BrokerStub(upstox_fail_hist=True)
    res_fail = run_n0_bakeoff(
        flags=flags_on,
        creds=creds,
        http_client=stub_fail,
        now_ist=ist_open,
        raw_dir=tmp_path / "raw_fail",
    )
    assert should_escalate_past_upstox(res_fail["brokers"]["upstox"]) is True
    assert res_fail["escalated_past_upstox"] is True
    assert any("api.groww.in" in u for u in stub_fail.urls)
    assert any("api.kite.trade" in u for u in stub_fail.urls)

    md = render_n0_bakeoff_markdown(res_fail)
    assert "## Side-by-Side Comparison Table" in md
    assert "## One-Line Verdict per Criterion" in md
    assert "## Recommendation" in md


# --- 4. Criterion 8 paired-reading 90-second rule & N0 docs check ---


def test_nse_paired_accuracy_90s_rule_and_docs_exist() -> None:
    # 7 valid + 2 stale (>90s) -> INCONCLUSIVE_REPEAT (<8 valid pairs)
    rows = [
        {"symbol": f"S{i}", "app_bid": 100.0, "app_ask": 101.0, "api_bid": 100.0, "api_ask": 101.0, "gap_sec": 5.0}
        for i in range(7)
    ] + [
        {"symbol": "STALE1", "app_bid": 100.0, "app_ask": 101.0, "api_bid": 95.0, "api_ask": 105.0, "gap_sec": 95.0},
        {"symbol": "STALE2", "app_bid": 100.0, "app_ask": 101.0, "api_bid": 95.0, "api_ask": 105.0, "gap_sec": 120.0},
    ]
    short = evaluate_nse_quote_accuracy_pairs(rows)
    assert short["valid_pairs"] == 7
    assert short["excluded_pairs"] == 2
    assert short["verdict"] == "INCONCLUSIVE_REPEAT"

    # 8 valid pairs -> MEASURED
    rows.append(
        {"symbol": "S7", "app_bid": 100.0, "app_ask": 101.0, "api_bid": 99.90, "api_ask": 101.10, "gap_sec": 10.0}
    )
    ok = evaluate_nse_quote_accuracy_pairs(rows)
    assert ok["valid_pairs"] == 8
    assert ok["verdict"] == "MEASURED"
    assert ok["median_spread_ratio"] == pytest.approx(1.0)
    assert ok["share_outside_by_gt_1_tick"] == pytest.approx(1 / 8)

    spec_text = (DOCS_DIR / "N0_SPEC.md").read_text(encoding="utf-8")
    for phrase in ("OPTIONS_NSE_ENABLED", "09:15–15:30 IST", "static-IP", "90-second", "Upstox"):
        assert phrase in spec_text

    bakeoff_text = (DOCS_DIR / "N0_BROKER_BAKEOFF.md").read_text(encoding="utf-8")
    assert "Side-by-Side Comparison Table" in bakeoff_text
    assert "One-Line Verdict per Criterion" in bakeoff_text
    assert "Recommendation" in bakeoff_text


# --- 5. Active contract discovery, interactive pairing CLI, and Criterion 7 stability runner ---


def test_upstox_contract_discovery_interactive_pairing_and_stability_runner(tmp_path: Path) -> None:
    # 1. Auto-discovery of real active NIFTY & RELIANCE keys via /v2/option/contract
    class _DiscoveryStub:
        def __init__(self) -> None:
            self.quote_calls = 0

        def get(
            self,
            url: str,
            *,
            headers: Mapping[str, str] | None = None,
            params: Mapping[str, str] | None = None,
            timeout_sec: float = 15.0,
        ) -> HttpResponse:
            if "/v2/option/contract" in url:
                u = (params or {}).get("instrument_key", "")
                if "Nifty" in u:
                    return HttpResponse(
                        url=url,
                        status=200,
                        json_body={
                            "data": [
                                {"instrument_type": "CE", "expiry": "2026-12-10", "strike_price": 24000, "instrument_key": "NSE_FO|40001"},
                                {"instrument_type": "CE", "expiry": "2026-12-10", "strike_price": 24500, "instrument_key": "NSE_FO|40002"},
                                {"instrument_type": "CE", "expiry": "2026-12-10", "strike_price": 25000, "instrument_key": "NSE_FO|40003"},
                            ]
                        },
                    )
                return HttpResponse(
                    url=url,
                    status=200,
                    json_body={
                        "data": [
                            {"instrument_type": "CE", "expiry": "2026-12-31", "strike_price": 1300, "instrument_key": "NSE_FO|50001"},
                        ]
                    },
                )
            if "/v2/market-quote/quotes" in url:
                self.quote_calls += 1
                # Simulate transient disconnect on poll #2 during stability run, then recover on poll #3
                if self.quote_calls == 3:
                    return HttpResponse(url=url, status=503, json_body={}, error="HTTP 503 transient drop")
                return HttpResponse(
                    url=url,
                    status=200,
                    json_body={
                        "data": {
                            "NSE_FO|40002": {
                                "instrument_token": "NSE_FO|40002",
                                "timestamp": "2026-12-03T10:30:00+05:30",
                                "depth": {
                                    "buy": [{"price": 120.50, "quantity": 75}],
                                    "sell": [{"price": 121.00, "quantity": 150}],
                                },
                            }
                        }
                    },
                )
            return HttpResponse(url=url, status=200, json_body={})

    stub = _DiscoveryStub()
    creds = NseBrokerCredentials(upstox_access_token="UP_TOK")
    flags_on = load_flags(env={"OPTIONS_NSE_ENABLED": "true"})

    adapter = UpstoxDataAdapter(GuardedNseDataHttpClient(stub))
    idx_k, stk_k, exp_d = adapter.discover_active_option_contracts(
        creds, as_of_date=date(2026, 12, 3)
    )
    assert idx_k == "NSE_FO|40002"
    assert stk_k == "NSE_FO|50001"
    assert exp_d == date(2026, 12, 10)

    # 2. Criterion 8 interactive pairing rejects malformed lines & logs valid pairs
    assert parse_nse_pair_line("NSE_FO|40002 120.50 121.00") == ("NSE_FO|40002", 120.50, 121.00)
    with pytest.raises(ValueError):
        parse_nse_pair_line("NSE_FO|40002 121.00 120.50")  # bid > ask

    pairs_file = tmp_path / "nse_pairs_upstox.jsonl"
    t0 = datetime(2026, 12, 3, 5, 0, 0, tzinfo=timezone.utc)  # 10:30 IST
    ticks = iter([t0, t0, t0 + timedelta(seconds=0.5)])
    out_buf = io.StringIO()
    recs = run_nse_pair_interactive(
        broker="upstox",
        pairs_path=pairs_file,
        flags=flags_on,
        creds=creds,
        http_client=stub,
        input_stream=io.StringIO("BAD 121 120\nNSE_FO|40002 120.50 121.00\nq\n"),
        output_stream=out_buf,
        now_fn=lambda: next(ticks),
    )
    assert len(recs) == 1
    assert recs[0]["valid"] is True
    assert recs[0]["spread_ratio"] == pytest.approx(1.0)
    assert "REJECTED:" in out_buf.getvalue()
    summ = summarize_nse_pairs_jsonl(pairs_file)
    assert summ["valid_pairs"] == 1
    assert summ["verdict"] == "INCONCLUSIVE_REPEAT"
    assert "NSE Broker API vs App Paired Accuracy" in format_nse_pairs_summary(summ)

    # 3. Criterion 7 stability runner detects drop on poll #2 and recovery on poll #3
    clock_state = {"dt": datetime(2026, 12, 3, 4, 30, 0, tzinfo=timezone.utc)}  # 10:00 IST

    def _sleep(sec: float) -> None:
        clock_state["dt"] = clock_state["dt"] + timedelta(seconds=sec)

    stab_out = tmp_path / "nse_stability_upstox.json"
    stab = run_nse_session_stability_test(
        broker="upstox",
        symbol="NSE_FO|40002",
        interval_sec=60.0,
        max_polls=3,
        out_path=stab_out,
        flags=flags_on,
        creds=creds,
        http_client=stub,
        now_fn=lambda: clock_state["dt"],
        sleeper=_sleep,
    )
    assert stab_out.is_file()
    assert stab["total_checks"] == 3
    assert stab["disconnect_events"] == 1
    assert stab["recovered_events"] == 1
    assert stab["unrecovered_drops"] == 0
    assert stab["max_gap_sec"] == pytest.approx(60.0)

    # Full-session scoring check
    st_pass, _ = score_nse_stability_report(
        {"total_checks": 375, "successful_checks": 374, "disconnect_events": 1, "recovered_events": 1, "unrecovered_drops": 0, "max_gap_sec": 60.0, "full_session_covered": True}
    )
    assert st_pass == "PASS"
    st_fail, _ = score_nse_stability_report(
        {"total_checks": 100, "successful_checks": 98, "disconnect_events": 1, "recovered_events": 0, "unrecovered_drops": 1, "max_gap_sec": 300.0, "full_session_covered": False}
    )
    assert st_fail == "FAIL"
