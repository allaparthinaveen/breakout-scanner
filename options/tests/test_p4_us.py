"""Zero-network unit tests for P4 US shadow REST engine, SIGNATURE.json, volume gate, and storage."""

from __future__ import annotations

import ast
import json
import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping

import pytest

from options.core.data_quality import EarningsFetchRecord
from options.core.flags import load_flags
from options.core.ledger import RegistryIntegrityError
from options.core.market_calendar import US_TZ
from options.core.rate_limiter import SlidingWindowRateLimiter
from options.core.types import EarningsTiming, Market
from options.research.probe_alpaca import HttpResponse
from options.us.engine import UsShadowEngine
from options.us.earnings import deduplicate_dual_class_tickers
from options.us.run import main as run_cli_main
from options.us.signature import (
    DEFAULT_SIGNATURE_PATH,
    compute_file_sha256,
    compute_json_canonical_sha256,
    verify_us_v2_signature,
)
from options.us.store import UsShadowStore
from options.us.volume_gate import evaluate_leg_volume_gate, evaluate_straddle_volume_gate

UTC = timezone.utc
REPO_ROOT = Path(__file__).resolve().parents[2]
US_PKG_DIR = Path(__file__).resolve().parents[1] / "us"


# --- 1. SIGNATURE.json & universe canonical-hash method verification ---


def test_universe_canonical_hash_method_and_signature_verification(tmp_path: Path) -> None:
    # Documented canonical-hash method is invariant to whitespace / key ordering
    u_sp = REPO_ROOT / "options/research/universe_us_sp500_ndx100.json"
    u_40 = REPO_ROOT / "options/research/universe_probe_40.json"

    assert (
        compute_json_canonical_sha256(u_sp)
        == "80e706a814daa6e454f92bc1578c728ef01214e01e073cdcf9214193d0ffc790"
    )
    assert (
        compute_json_canonical_sha256(u_40)
        == "c1369290f564728f3d3e906df3bf387d40de74f65765ec7db198667cdd426941"
    )

    # Re-serialized with different indentation & reversed key order must produce identical canonical hash
    raw_obj = json.loads(u_40.read_text(encoding="utf-8"))
    reordered = tmp_path / "reordered.json"
    reordered.write_text(json.dumps(dict(reversed(list(raw_obj.items()))), indent=4), encoding="utf-8")
    assert compute_json_canonical_sha256(reordered) == compute_json_canonical_sha256(u_40)
    assert compute_file_sha256(reordered) != compute_file_sha256(u_40)

    # Verify real SIGNATURE.json on disk
    pkg = verify_us_v2_signature(DEFAULT_SIGNATURE_PATH, repo_root=REPO_ROOT)
    assert pkg.signer == "Mr N"
    assert pkg.h0_registry.experiment_id == "H0-US-v2"
    assert pkg.h1a_registry.experiment_id == "H1a-US-v2"
    assert pkg.h1b_registry.experiment_id == "H1b-US-v2"
    assert len(pkg.universe_tickers) == 518
    assert set(pkg.not_covered_ids) == {"H0-NSE-v1", "H1a-NSE-v1", "H2-US-v1", "H3-US-v1"}

    # Tampered signature file fails loudly
    bad_sig = tmp_path / "SIGNATURE.json"
    sig_obj = json.loads((REPO_ROOT / DEFAULT_SIGNATURE_PATH).read_text(encoding="utf-8"))
    sig_obj["covered_files"][0]["raw_file_sha256"] = "0" * 64
    bad_sig.write_text(json.dumps(sig_obj), encoding="utf-8")
    with pytest.raises(RegistryIntegrityError):
        verify_us_v2_signature(bad_sig, repo_root=REPO_ROOT)

    # Missing signature fails loudly
    with pytest.raises(RegistryIntegrityError):
        verify_us_v2_signature(tmp_path / "MISSING_SIGNATURE.json", repo_root=REPO_ROOT)


# --- 2. FINAL date-verified volume liquidity gate ---


def test_final_volume_gate_date_verification_and_thresholds() -> None:
    sess = date(2027, 1, 5)  # Tuesday; prev trading day = Mon 2027-01-04

    good_snap = {
        "dailyBar": {"t": "2027-01-05T05:00:00Z", "v": 200, "n": 10},
        "prevDailyBar": {"t": "2027-01-04T05:00:00Z", "v": 200, "n": 12},
    }
    res_ok = evaluate_leg_volume_gate(
        "AAPL270115C00350000",
        good_snap,
        entry_session_date=sess,
        min_prev_session_vol=200,
        min_curr_session_vol=200,
        min_curr_session_trades=10,
    )
    assert res_ok.passed is True
    assert res_ok.curr_session_vol == 200
    assert res_ok.prev_session_vol == 200
    assert res_ok.curr_session_trades == 10

    # Stale dailyBar (contract hasn't traded today -> Alpaca places S-1 in dailyBar) => curr_vol=0 -> REJECT
    stale_daily = {
        "dailyBar": {"t": "2027-01-04T05:00:00Z", "v": 900, "n": 80},
        "prevDailyBar": {"t": "2026-12-31T05:00:00Z", "v": 800, "n": 70},
    }
    res_stale = evaluate_leg_volume_gate(
        "AAPL270115C00350000",
        stale_daily,
        entry_session_date=sess,
        min_prev_session_vol=200,
        min_curr_session_vol=200,
        min_curr_session_trades=10,
    )
    assert res_stale.passed is False
    assert res_stale.curr_session_vol == 0
    assert res_stale.prev_session_vol == 900

    # Single 500-contract block print (n=1 < 10) -> REJECT
    block_snap = {
        "dailyBar": {"t": "2027-01-05T05:00:00Z", "v": 500, "n": 1},
        "prevDailyBar": {"t": "2027-01-04T05:00:00Z", "v": 500, "n": 20},
    }
    res_block = evaluate_leg_volume_gate(
        "AAPL270115P00350000",
        block_snap,
        entry_session_date=sess,
        min_prev_session_vol=200,
        min_curr_session_vol=200,
        min_curr_session_trades=10,
    )
    assert res_block.passed is False
    assert "curr_trades_1_lt_10" in res_block.rejection_reasons

    # Straddle requires BOTH legs to pass
    straddle_fail = evaluate_straddle_volume_gate(
        call_symbol="AAPL270115C00350000",
        call_snapshot=good_snap,
        put_symbol="AAPL270115P00350000",
        put_snapshot=block_snap,
        entry_session_date=sess,
        min_prev_session_vol=200,
        min_curr_session_vol=200,
        min_curr_session_trades=10,
    )
    assert straddle_fail.passed is False


# --- 3. Dual-class deduplication & write-once store triggers + H0 verdicts ---


def test_dual_class_dedupe_write_once_triggers_and_h0_verdicts(tmp_path: Path) -> None:
    pkg = verify_us_v2_signature(DEFAULT_SIGNATURE_PATH, repo_root=REPO_ROOT)
    deduped = deduplicate_dual_class_tickers(pkg.universe_tickers)
    assert len(pkg.universe_tickers) == 518
    assert len(deduped) == 515
    assert "GOOGL" in deduped and "GOOG" not in deduped
    assert "FOXA" in deduped and "FOX" not in deduped
    assert "NWSA" in deduped and "NWS" not in deduped

    db_path = tmp_path / "ledger_us.sqlite"
    with UsShadowStore(db_path) as store:
        # Insert 1 burn-in row (before 2027-01-04), 2 stale rows, 30 valid gated rows (25 pass, 5 fail = 83.3%)
        assert store.record_h0_event_idempotent(
            {
                "event_id": "h0-burnin-1",
                "experiment_id": "H0-US-v2",
                "config_hash": pkg.h0_registry.sha256,
                "underlying": "AAPL",
                "earnings_date": "2026-12-22",
                "entry_session_date": "2026-12-22",
                "is_burn_in": True,
                "passed_volume_gate": True,
                "stale_quote_excluded": False,
                "entry_spread_pct": 0.03,
                "round_trip_cost_pct": 0.031,
                "passed_cost_gate": True,
                "earnings_revalidation": {"is_confirmed": True},
                "volume_gate": {"passed": True},
                "created_ts": "2026-12-22T20:55:00+00:00",
            }
        )
        # Idempotent replay returns False (no duplicate)
        assert not store.record_h0_event_idempotent(
            {
                "event_id": "h0-burnin-1",
                "experiment_id": "H0-US-v2",
                "config_hash": pkg.h0_registry.sha256,
                "underlying": "AAPL",
                "earnings_date": "2026-12-22",
                "entry_session_date": "2026-12-22",
                "is_burn_in": True,
                "passed_volume_gate": True,
                "stale_quote_excluded": False,
                "entry_spread_pct": 0.03,
                "round_trip_cost_pct": 0.031,
                "passed_cost_gate": True,
                "earnings_revalidation": {"is_confirmed": True},
                "volume_gate": {"passed": True},
                "created_ts": "2026-12-22T20:55:00+00:00",
            }
        )

        # Write-once triggers block UPDATE & DELETE on h0_events, panel_40_samples, iv30_daily_history
        store.record_panel40_sample_idempotent(
            {
                "sample_id": "p40-1",
                "sample_ts_utc": "2027-01-05T15:00:00+00:00",
                "bucket": "mega_cap",
                "underlying": "AAPL",
                "symbol": "AAPL270115C00350000",
                "expiry": "2027-01-15",
                "dte": 10,
                "bid": 5.0,
                "ask": 5.1,
                "mid": 5.05,
                "spread_pct": 0.0198,
                "is_burn_in": False,
            }
        )
        store.record_iv30_daily_idempotent(
            {
                "capture_id": "iv30-1",
                "capture_date": "2027-01-05",
                "capture_ts_utc": "2027-01-05T20:50:00+00:00",
                "bucket": "mega_cap",
                "underlying": "AAPL",
                "call_iv": 0.25,
                "put_iv": None,
                "atm_iv_mid": None,
                "is_burn_in": False,
            }
        )
        for tbl in ("h0_events", "panel_40_samples", "iv30_daily_history"):
            with pytest.raises(sqlite3.IntegrityError):
                store._conn.execute(f"DELETE FROM {tbl}")

        # Add 2 stale-quote exclusions + 25 valid gated events (< 30 -> INSUFFICIENT_DATA)
        for i in range(2):
            store.record_h0_event_idempotent(
                {
                    "event_id": f"h0-stale-{i}",
                    "experiment_id": "H0-US-v2",
                    "config_hash": pkg.h0_registry.sha256,
                    "underlying": f"ST{i}",
                    "earnings_date": "2027-01-15",
                    "entry_session_date": "2027-01-15",
                    "is_burn_in": False,
                    "passed_volume_gate": True,
                    "stale_quote_excluded": True,
                    "entry_spread_pct": None,
                    "round_trip_cost_pct": None,
                    "passed_cost_gate": False,
                    "earnings_revalidation": {"is_confirmed": True},
                    "volume_gate": {"passed": True},
                    "rejection_reason": "stale_quote",
                    "created_ts": "2027-01-15T20:55:00+00:00",
                }
            )
        for i in range(25):
            store.record_h0_event_idempotent(
                {
                    "event_id": f"h0-fwd-{i}",
                    "experiment_id": "H0-US-v2",
                    "config_hash": pkg.h0_registry.sha256,
                    "underlying": f"T{i}",
                    "earnings_date": "2027-01-20",
                    "entry_session_date": "2027-01-20",
                    "is_burn_in": False,
                    "passed_volume_gate": True,
                    "stale_quote_excluded": False,
                    "entry_spread_pct": 0.04,
                    "round_trip_cost_pct": 0.042,
                    "passed_cost_gate": True,
                    "earnings_revalidation": {"is_confirmed": True},
                    "volume_gate": {"passed": True},
                    "created_ts": "2027-01-20T20:55:00+00:00",
                }
            )

        # Feed not validated -> BLOCKED_FEED_VALIDATION
        s_unval = store.summarize_h0_events(feed_validation_completed=False)
        assert s_unval["verdict"] == "BLOCKED_FEED_VALIDATION"
        assert s_unval["burn_in_count"] == 1
        assert s_unval["stale_quote_exclusion_count"] == 2
        assert s_unval["stale_quote_exclusion_rate"] == pytest.approx(2 / 27)

        # Feed ratio > 1.5x -> INCONCLUSIVE (NEVER FAIL!)
        s_inc = store.summarize_h0_events(
            feed_validation_completed=True, feed_validation_median_ratio=1.75
        )
        assert s_inc["verdict"] == "INCONCLUSIVE"

        # Validated <= 1.5x, but only 25 < 30 gated -> INSUFFICIENT_DATA
        s_short = store.summarize_h0_events(
            feed_validation_completed=True, feed_validation_median_ratio=1.20
        )
        assert s_short["verdict"] == "INSUFFICIENT_DATA"

        # Add 5 more gated events that FAIL cost gate (25/30 = 83.3% >= 80%) + 5 ungated failing -> gated passes, all_events lower
        for i in range(25, 30):
            store.record_h0_event_idempotent(
                {
                    "event_id": f"h0-fwd-{i}",
                    "experiment_id": "H0-US-v2",
                    "config_hash": pkg.h0_registry.sha256,
                    "underlying": f"T{i}",
                    "earnings_date": "2027-01-21",
                    "entry_session_date": "2027-01-21",
                    "is_burn_in": False,
                    "passed_volume_gate": True,
                    "stale_quote_excluded": False,
                    "entry_spread_pct": 0.09,
                    "round_trip_cost_pct": 0.092,
                    "passed_cost_gate": False,
                    "earnings_revalidation": {"is_confirmed": True},
                    "volume_gate": {"passed": True},
                    "created_ts": "2027-01-21T20:55:00+00:00",
                }
            )
        for i in range(5):
            store.record_h0_event_idempotent(
                {
                    "event_id": f"h0-ungated-{i}",
                    "experiment_id": "H0-US-v2",
                    "config_hash": pkg.h0_registry.sha256,
                    "underlying": f"U{i}",
                    "earnings_date": "2027-01-21",
                    "entry_session_date": "2027-01-21",
                    "is_burn_in": False,
                    "passed_volume_gate": False,
                    "stale_quote_excluded": False,
                    "entry_spread_pct": 0.20,
                    "round_trip_cost_pct": 0.21,
                    "passed_cost_gate": False,
                    "earnings_revalidation": {"is_confirmed": True},
                    "volume_gate": {"passed": False},
                    "created_ts": "2027-01-21T20:55:00+00:00",
                }
            )
        s_pass = store.summarize_h0_events(
            feed_validation_completed=True, feed_validation_median_ratio=1.20
        )
        assert s_pass["valid_gated_events_count"] == 30
        assert s_pass["gated_pass_rate"] == pytest.approx(25 / 30)
        assert s_pass["all_events_pass_rate"] == pytest.approx(25 / 35)
        assert s_pass["verdict"] == "PASS_DIRECTIONAL_PROVISIONAL"


# --- 4. End-to-end P4 shadow lifecycle (morning -> entry -> exit -> panel40 -> iv30) ---


class _FixtureAlpacaClient:
    def __init__(self, *, quote_ts_iso: str, daily_date_iso: str, prev_date_iso: str, iv_30: float | None = 0.28) -> None:
        self.urls: list[str] = []
        self.quote_ts_iso = quote_ts_iso
        self.daily_date_iso = daily_date_iso
        self.prev_date_iso = prev_date_iso
        self.iv_30 = iv_30

    def get(
        self,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        params: Mapping[str, str] | None = None,
        timeout_sec: float = 15.0,
    ) -> HttpResponse:
        self.urls.append(url)
        if "/v2/stocks/" in url:
            return HttpResponse(url=url, status=200, json_body={"trade": {"p": 200.0}})
        if "/v1beta1/options/snapshots/" in url:
            sym_t = url.rsplit("/", 1)[-1]
            c5 = f"{sym_t}270115C00200000"
            p5 = f"{sym_t}270115P00200000"
            c30 = f"{sym_t}270205C00200000"
            p30 = f"{sym_t}270205P00200000"
            snaps = {
                c5: {
                    "latestQuote": {"bp": 4.90, "ap": 5.10, "bs": 20, "as": 20, "t": self.quote_ts_iso},
                    "dailyBar": {"t": f"{self.daily_date_iso}T05:00:00Z", "v": 300, "n": 25},
                    "prevDailyBar": {"t": f"{self.prev_date_iso}T05:00:00Z", "v": 250, "n": 20},
                    "impliedVolatility": 0.42,
                    "greeks": {"delta": 0.51, "gamma": 0.03, "theta": -0.10, "vega": 0.12},
                },
                p5: {
                    "latestQuote": {"bp": 4.90, "ap": 5.10, "bs": 20, "as": 20, "t": self.quote_ts_iso},
                    "dailyBar": {"t": f"{self.daily_date_iso}T05:00:00Z", "v": 280, "n": 18},
                    "prevDailyBar": {"t": f"{self.prev_date_iso}T05:00:00Z", "v": 240, "n": 15},
                    "impliedVolatility": 0.43,
                    "greeks": {"delta": -0.49, "gamma": 0.03, "theta": -0.10, "vega": 0.12},
                },
                c30: {
                    "latestQuote": {"bp": 8.00, "ap": 8.20, "bs": 15, "as": 15, "t": self.quote_ts_iso},
                    "impliedVolatility": self.iv_30,
                },
                p30: {
                    "latestQuote": {"bp": 8.00, "ap": 8.20, "bs": 15, "as": 15, "t": self.quote_ts_iso},
                    "impliedVolatility": self.iv_30,
                },
            }
            return HttpResponse(url=url, status=200, json_body={"snapshots": snaps})
        # Multi-symbol exit snapshot batch
        syms = (params or {}).get("symbols", "").split(",")
        snaps = {}
        for s in syms:
            if not s:
                continue
            snaps[s] = {
                "latestQuote": {"bp": 5.40, "ap": 5.60, "bs": 25, "as": 25, "t": self.quote_ts_iso},
                "impliedVolatility": 0.30,
                "greeks": {"delta": 0.50, "gamma": 0.02, "theta": -0.08, "vega": 0.10},
            }
        return HttpResponse(url=url, status=200, json_body={"snapshots": snaps})


def test_p4_end_to_end_shadow_engine_flags_off_revalidation_ledger_panel_and_iv30(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "ledger_us.sqlite"

    # 1. Default flags OFF -> live capture refused, while verify/h0-report work offline
    flags_off = load_flags(env={"OPTIONS_ALPACA_KEY_ID": "PK1", "OPTIONS_ALPACA_SECRET": "SEC1"})
    with UsShadowEngine(flags=flags_off, repo_root=REPO_ROOT, db_path=db_path) as eng:
        with pytest.raises(RuntimeError, match="disabled by default"):
            eng.run_morning_earnings_check(tickers=["AAPL"])
        rep = eng.render_h0_report()
        assert rep["verdict"] == "BLOCKED_FEED_VALIDATION"

    # 2. Enabled shadow run on 2027-01-05 (post-forward_start_date)
    flags_on = load_flags(
        env={
            "OPTIONS_ENABLED": "true",
            "OPTIONS_US_ENABLED": "true",
            "OPTIONS_MODE": "shadow",
            "OPTIONS_ALPACA_ENV": "paper",
            "OPTIONS_ALPACA_KEY_ID": "PK1",
            "OPTIONS_ALPACA_SECRET": "SEC1",
        }
    )
    now_utc_fresh = datetime.now(UTC)
    fresh_quote_ts = (now_utc_fresh - timedelta(seconds=5)).isoformat().replace("+00:00", "Z")
    stub = _FixtureAlpacaClient(
        quote_ts_iso=fresh_quote_ts,
        daily_date_iso="2027-01-05",
        prev_date_iso="2027-01-04",
        iv_30=None,  # Verify missing IV stays None in iv30_daily_history (Rule R6)
    )

    morning_dt = datetime(2027, 1, 5, 9, 30, tzinfo=US_TZ)
    entry_dt = datetime(2027, 1, 5, 15, 45, tzinfo=US_TZ)
    exit_dt = datetime(2027, 1, 6, 9, 45, tzinfo=US_TZ)

    # AAPL confirms cleanly (AMC on 2027-01-05); MSFT drifts timing between morning & pre-entry -> REJECTED
    call_phase = {"phase": "morning"}

    def fake_earnings(ticker: str) -> list[EarningsFetchRecord]:
        if ticker == "AAPL":
            ts = morning_dt if call_phase["phase"] == "morning" else entry_dt
            return [
                EarningsFetchRecord(
                    underlying="AAPL",
                    market=Market.US,
                    earnings_date=date(2027, 1, 5),
                    timing=EarningsTiming.AMC,
                    source="yfinance",
                    fetched_ts=ts.astimezone(UTC),
                )
            ]
        if ticker == "MSFT":
            if call_phase["phase"] == "morning":
                return [
                    EarningsFetchRecord(
                        underlying="MSFT",
                        market=Market.US,
                        earnings_date=date(2027, 1, 5),
                        timing=EarningsTiming.AMC,
                        source="yfinance",
                        fetched_ts=morning_dt.astimezone(UTC),
                    )
                ]
            return [
                EarningsFetchRecord(
                    underlying="MSFT",
                    market=Market.US,
                    earnings_date=date(2027, 1, 6),  # drifted!
                    timing=EarningsTiming.BMO,
                    source="yfinance",
                    fetched_ts=entry_dt.astimezone(UTC),
                )
            ]
        return []

    fake_clock = {"t": 1000.0}

    def _sleep(sec: float) -> None:
        fake_clock["t"] += sec

    limiter = SlidingWindowRateLimiter(
        max_calls_per_minute=150,
        clock=lambda: fake_clock["t"],
        sleeper=_sleep,
    )

    with UsShadowEngine(
        flags=flags_on,
        repo_root=REPO_ROOT,
        db_path=db_path,
        http_client=stub,
        rate_limiter=limiter,
        earnings_fetcher=fake_earnings,
    ) as eng:
        m_res = eng.run_morning_earnings_check(now_et=morning_dt, tickers=["AAPL", "MSFT"])
        assert m_res["morning_fetches_saved"] == 2

        call_phase["phase"] = "entry"
        e_res = eng.run_entry_capture(now_et=entry_dt, tickers=["AAPL", "MSFT"])
        assert e_res["h0_events_logged"] == 2  # AAPL valid + MSFT revalidation-rejected
        assert e_res["positions_opened"] == 1  # AAPL opened
        assert e_res["rejected_logged"] == 1   # MSFT rejected in ledger_rows

        # Exit capture on 2027-01-06 closes AAPL across all 4 fill scenarios
        x_res = eng.run_exit_capture(now_et=exit_dt)
        assert x_res["closed"] == 1

        rows = eng.store.ledger.fetch_experiment_rows("H1a-US-v2")
        assert len(rows) == 2
        by_u = {r.underlying: r for r in rows}
        assert by_u["MSFT"].data_quality_status == "REJECTED"
        assert "earnings_revalidation_mismatch" in (by_u["MSFT"].rejection_reason or "")
        assert by_u["AAPL"].scenario_fills is not None
        assert set(by_u["AAPL"].scenario_fills.keys()) == {"MID", "P75", "FULL", "STRESS2X"}
        assert by_u["AAPL"].simulated_costs["data_role"] == "DEV"
        assert by_u["AAPL"].simulated_costs["implied_move_method"] == "horizon_matched_price"

        # Panel 40 (information-only) + Daily IV30 (missing IV stays None!)
        p40_res = eng.run_panel_40_sample(now_et=entry_dt, sample_slot="slot_1")
        assert p40_res["role"] == "information_only_not_part_of_h0_verdict"
        assert p40_res["samples_logged"] > 0

        iv_res = eng.run_daily_iv30_capture(now_et=entry_dt)
        assert iv_res["iv30_rows_logged"] == 40
        cur = eng.store._conn.execute("SELECT call_iv, atm_iv_mid FROM iv30_daily_history LIMIT 1")
        iv_row = cur.fetchone()
        assert iv_row["call_iv"] is None and iv_row["atm_iv_mid"] is None

    # Every HTTP request went strictly to data.alpaca.markets (R5)
    assert stub.urls and all(u.startswith("https://data.alpaca.markets/") for u in stub.urls)

    # CLI --task verify succeeds cleanly
    assert run_cli_main(["--task", "verify", "--db-path", str(db_path)]) == 0


# --- 5. Strict P4 isolation AST check (no legacy, no alerts, no WebSocket, no trading host) ---


def test_p4_us_package_has_no_forbidden_imports() -> None:
    forbidden_prefixes = (
        "breakout_scanner",
        "options.nse",
        "options.alerts",
        "alpaca.trading",
        "alpaca_trade_api",
        "websockets",
        "websocket",
    )
    for py_file in sorted(US_PKG_DIR.glob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not any(
                        alias.name == f or alias.name.startswith(f"{f}.")
                        for f in forbidden_prefixes
                    ), f"Forbidden import {alias.name!r} in {py_file.name}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not any(
                    node.module == f or node.module.startswith(f"{f}.")
                    for f in forbidden_prefixes
                ), f"Forbidden from-import {node.module!r} in {py_file.name}"
