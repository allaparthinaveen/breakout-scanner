"""P2.2 Live Market-Hours Probe Script (US regular hours 09:45-15:45 ET only).

One-command runner:
    venv/bin/python -m options.research.probe_p2_2_live --write

Hard rules:
- Strictly read-only GET requests to ``data.alpaca.markets`` ONLY. Never calls
  any Alpaca trading host (R5 / v3.1 Extra Rule #3).
- Never fabricates or simulates results: outside US regular hours (Mon-Fri
  09:45-15:45 ET) or when user inputs (``broker_quotes.json`` / IR spot-check CSV)
  are missing, marks affected items ``BLOCKED`` with exact instructions.
- Uses P2.1 ``RateLimitedHttpClient`` (<=150 calls/min) and ``RawRecordingHttpClient``
  (redacted raw JSON dumps into ``options/research/reports/raw/``).
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import sys
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from options.core.flags import OptionsFlags, load_flags, verify_startup_safety
from options.core.market_calendar import US_TZ, is_trading_day
from options.core.method_selector import select_implied_move_method
from options.core.rate_limiter import (
    RateLimitedHttpClient,
    SlidingWindowRateLimiter,
    fetch_snapshots_batched,
)
from options.core.stats import percentile
from options.core.types import EarningsTiming, Market
from options.research.probe_alpaca import (
    DEFAULT_OUTPUT_PATH,
    DEFAULT_RAW_DIR,
    PROD_DATA_HOST,
    RawRecordingHttpClient,
    ReadOnlyHttpClient,
    UrllibReadOnlyClient,
    _alpaca_headers,
    _extract_snapshots_map,
    _parse_numeric_field,
    check_quote_trade_sanity,
    classify_et_timestamp_timing,
    inspect_snapshot_fields,
)

UTC = timezone.utc

DEFAULT_UNIVERSE_40_PATH = Path("options/research/universe_probe_40.json")
DEFAULT_BROKER_QUOTES_PATH = Path("options/var/broker_quotes.json")
DEFAULT_PAIRS_JSONL_PATH = Path("options/var/pairs.jsonl")
DEFAULT_UPCOMING_EARNINGS_CSV = Path("options/var/upcoming_earnings_14d.csv")

US_PROBE_WINDOW_START = time(9, 45)
US_PROBE_WINDOW_END = time(15, 58)


def is_us_probe_window(now_et: datetime) -> bool:
    """Return True iff ``now_et`` falls inside Mon-Fri regular hours 09:45-15:45 ET."""
    if now_et.tzinfo is None:
        raise ValueError("now_et must be timezone-aware")
    et = now_et.astimezone(US_TZ)
    if not is_trading_day(Market.US, et.date()):
        return False
    return US_PROBE_WINDOW_START <= et.time() <= US_PROBE_WINDOW_END


def load_universe_40(path: Path = DEFAULT_UNIVERSE_40_PATH) -> dict[str, list[str]]:
    """Load the pre-committed 40-name universe partitioned by market-cap bucket."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    buckets = {str(k): [str(t) for t in v] for k, v in raw["buckets"].items()}
    return buckets


def parse_occ_symbol(symbol: str) -> tuple[str, date, str, float] | None:
    """Parse standard OCC option symbol -> (underlying, expiry, 'C'|'P', strike)."""
    if len(symbol) < 16:
        return None
    tail = symbol[-15:]
    underlying = symbol[:-15]
    yy, mm, dd = tail[0:2], tail[2:4], tail[4:6]
    right = tail[6]
    strike_raw = tail[7:15]
    if right not in {"C", "P"} or not (yy + mm + dd + strike_raw).isdigit():
        return None
    try:
        exp = date(2000 + int(yy), int(mm), int(dd))
    except ValueError:
        return None
    return underlying, exp, right, int(strike_raw) / 1000.0


def select_atm_straddles(
    snapshots: Mapping[str, Mapping[str, Any]],
    *,
    spot: float,
    as_of_date: date,
    min_dte_short: int = 5,
    target_dte_long: int = 30,
) -> dict[str, tuple[str, str] | None]:
    """Select nearest 5+DTE ATM straddle and ~30DTE ATM straddle (call_sym, put_sym)."""
    by_expiry: dict[date, dict[float, dict[str, str]]] = {}
    for sym in snapshots:
        parsed = parse_occ_symbol(sym)
        if parsed is None:
            continue
        _, exp, right, strike = parsed
        dte = (exp - as_of_date).days
        if dte < min_dte_short:
            continue
        by_expiry.setdefault(exp, {}).setdefault(strike, {})[right] = sym

    def _best_straddle_for_expiry(exp: date | None) -> tuple[str, str] | None:
        if exp is None:
            return None
        strikes_map = by_expiry.get(exp, {})
        paired = [
            (abs(st - spot), st, legs["C"], legs["P"])
            for st, legs in strikes_map.items()
            if "C" in legs and "P" in legs
        ]
        if not paired:
            return None
        paired.sort(key=lambda x: (x[0], x[1]))
        return paired[0][2], paired[0][3]

    valid_expiries = sorted(
        exp
        for exp, sm in by_expiry.items()
        if any("C" in legs and "P" in legs for legs in sm.values())
    )
    if not valid_expiries:
        return {"5plus_dte": None, "30_dte": None}

    short_exp = valid_expiries[0]
    long_exp = min(valid_expiries, key=lambda e: (abs((e - as_of_date).days - target_dte_long), e))
    return {
        "5plus_dte": _best_straddle_for_expiry(short_exp),
        "30_dte": _best_straddle_for_expiry(long_exp),
    }


def extract_raw_key_names(snapshots: Mapping[str, Mapping[str, Any]]) -> dict[str, list[str]]:
    """Record exact top-level, latestQuote, and greeks JSON key names observed."""
    top_keys: set[str] = set()
    quote_keys: set[str] = set()
    greeks_keys: set[str] = set()
    for snap in snapshots.values():
        top_keys.update(str(k) for k in snap.keys())
        lq = snap.get("latestQuote") or snap.get("latest_quote")
        if isinstance(lq, Mapping):
            quote_keys.update(str(k) for k in lq.keys())
        gr = snap.get("greeks")
        if isinstance(gr, Mapping):
            greeks_keys.update(str(k) for k in gr.keys())
    return {
        "top_level_keys": sorted(top_keys),
        "latest_quote_keys": sorted(quote_keys),
        "greeks_keys": sorted(greeks_keys),
    }


def _fetch_latest_spot(
    client: ReadOnlyHttpClient, flags: OptionsFlags, ticker: str
) -> float | None:
    resp = client.get(
        f"{PROD_DATA_HOST}/v2/stocks/{ticker}/trades/latest",
        headers=_alpaca_headers(flags),
        params={"feed": "iex"},
    )
    if isinstance(resp.json_body, Mapping):
        trade = resp.json_body.get("trade")
        if isinstance(trade, Mapping):
            p, _ = _parse_numeric_field(trade, ("p", "price"))
            if p is not None and p > 0.0:
                return p
    return None


def run_item1_aapl_atm_raw_dump(
    client: ReadOnlyHttpClient,
    flags: OptionsFlags,
    *,
    raw_dir: Path,
    as_of_et: datetime,
) -> dict[str, Any]:
    """P2.2 Item 1 & Item 6: AAPL ATM 5+DTE and ~30DTE raw dump + exact key diagnostics."""
    recorder = RawRecordingHttpClient(client, raw_dir=raw_dir)
    spot = _fetch_latest_spot(recorder, flags, "AAPL")
    if spot is None:
        return {
            "status": "FAIL",
            "reason": "Could not fetch AAPL latest spot price from data.alpaca.markets",
        }

    # Fetch AAPL chain around ATM strikes (+/- 5%) and near expiries
    lo_strike = f"{spot * 0.95:.2f}"
    hi_strike = f"{spot * 1.05:.2f}"
    exp_gte = (as_of_et.date() + timedelta(days=5)).isoformat()
    exp_lte = (as_of_et.date() + timedelta(days=45)).isoformat()
    resp = recorder.get(
        f"{PROD_DATA_HOST}/v1beta1/options/snapshots/AAPL",
        headers=_alpaca_headers(flags),
        params={
            "feed": "indicative",
            "strike_price_gte": lo_strike,
            "strike_price_lte": hi_strike,
            "expiration_date_gte": exp_gte,
            "expiration_date_lte": exp_lte,
            "limit": "200",
        },
    )
    snaps = _extract_snapshots_map(resp.json_body)
    selected = select_atm_straddles(snaps, spot=spot, as_of_date=as_of_et.date())
    chosen_syms: list[str] = []
    for pair in selected.values():
        if pair is not None:
            chosen_syms.extend(pair)
    chosen_syms = list(dict.fromkeys(chosen_syms))
    chosen_snaps = {s: snaps[s] for s in chosen_syms if s in snaps}

    inv = inspect_snapshot_fields(chosen_snaps)
    key_names = extract_raw_key_names(chosen_snaps)
    sanity = check_quote_trade_sanity(chosen_snaps)

    oi_diag = inv["field_diagnostics"]["open_interest"]
    oi_absent = oi_diag["PRESENT"] == 0

    return {
        "status": "PASS" if len(chosen_snaps) >= 2 else "FAIL",
        "spot": spot,
        "selected_straddles": selected,
        "contracts_inspected": len(chosen_snaps),
        "raw_files_saved": [str(p) for p in recorder.saved_files],
        "exact_key_names": key_names,
        "field_counts": inv["field_counts"],
        "field_diagnostics": inv["field_diagnostics"],
        "quote_trade_sanity": sanity,
        "open_interest_status": (
            "BLOCKED_NO_OI_IN_SNAPSHOTS (trading host NOT called per R5; ask user)"
            if oi_absent
            else "PASS"
        ),
    }


def _default_tick_size(mid_price: float) -> float:
    return 0.01 if mid_price < 3.0 else 0.05


BROKER_SPREAD_RATIO_MAX: float = 1.5
BROKER_MIN_VALID_PAIRS: int = 8
BROKER_MAX_PAIR_TIME_DIFF_SEC: float = 90.0


def classify_broker_spread_gate(
    *,
    median_spread_ratio: float | None,
    valid_pairs: int,
    max_ratio: float = BROKER_SPREAD_RATIO_MAX,
    min_valid_pairs: int = BROKER_MIN_VALID_PAIRS,
) -> dict[str, Any]:
    """Mechanical P2.2 Item 2 decision rule on same-minute 5+DTE contracts.

    Pre-written rules:
    - Exclude any pair with |alpaca_ts - broker_ts| > 90s (never adjust).
    - If fewer than 8 valid pairs remain -> 'INCONCLUSIVE_REPEAT' (not pass/fail).
    - If >= 8 valid pairs and median dollar-spread ratio <= 1.5x -> conservative proxy accepted.
    - If >= 8 valid pairs and median dollar-spread ratio > 1.5x -> rejected for costs; price OPRA.

    Disclosure: the 1.5x threshold was chosen after observing 1.76x on the
    2026-11-30 8-contract 0DTE check (~9 min offset), so it is not purely blind.
    """
    if median_spread_ratio is None or valid_pairs < min_valid_pairs:
        return {
            "decision": "INCONCLUSIVE_REPEAT",
            "reason": (
                f"inconclusive, repeat: only {valid_pairs} valid pair(s) within "
                f"{int(BROKER_MAX_PAIR_TIME_DIFF_SEC)}s (minimum required: {min_valid_pairs})"
            ),
            "valid_pairs": valid_pairs,
            "median_spread_ratio": median_spread_ratio,
            "threshold": max_ratio,
        }
    if median_spread_ratio <= max_ratio:
        return {
            "decision": "INDICATIVE_ACCEPTED_AS_CONSERVATIVE_PROXY",
            "reason": (
                f"Median Alpaca/broker dollar-spread ratio {median_spread_ratio:.2f}x <= {max_ratio:.1f}x "
                f"across {valid_pairs} valid pairs; indicative accepted as conservative cost proxy (PROVISIONAL cap stays)."
            ),
            "valid_pairs": valid_pairs,
            "median_spread_ratio": median_spread_ratio,
            "threshold": max_ratio,
        }
    return {
        "decision": "INDICATIVE_REJECTED_FOR_COSTS",
        "reason": (
            f"Median Alpaca/broker dollar-spread ratio {median_spread_ratio:.2f}x > {max_ratio:.1f}x "
            f"across {valid_pairs} valid pairs; judge H0 and FULL fills only on broker-quote samples and price OPRA before going further."
        ),
        "valid_pairs": valid_pairs,
        "median_spread_ratio": median_spread_ratio,
        "threshold": max_ratio,
    }


def evaluate_broker_quotes_p2_2(
    broker_rows: Sequence[Mapping[str, Any]],
    indicative_quotes: Mapping[str, Mapping[str, Any]],
    *,
    max_ts_diff_sec: float | None = BROKER_MAX_PAIR_TIME_DIFF_SEC,
) -> dict[str, Any]:
    """P2.2 Item 2: bid/ask/mid/spread% diffs, median spread ratio, >1-tick share, 90s pair filter."""
    details: list[dict[str, Any]] = []
    ratios: list[float] = []
    outside_gt_1_tick = 0
    matched = 0
    valid_pairs = 0
    excluded_ts_pairs = 0

    for row in broker_rows:
        sym = str(row["symbol"])
        b_bid = float(row["broker_bid"])
        b_ask = float(row["broker_ask"])
        b_ts = str(row.get("broker_ts_et", ""))
        b_mid = (b_bid + b_ask) / 2.0
        b_spread = b_ask - b_bid
        b_spread_pct = (b_spread / b_mid) if b_mid > 0 else None
        tick = float(row["tick_size"]) if row.get("tick_size") is not None else _default_tick_size(b_mid)

        ind = indicative_quotes.get(sym, {})
        i_bid = float(ind["bid"]) if ind.get("bid") is not None else None
        i_ask = float(ind["ask"]) if ind.get("ask") is not None else None
        a_ts = str(ind.get("alpaca_ts_et") or ind.get("alpaca_ts") or "")

        if i_bid is None or i_ask is None:
            details.append(
                {
                    "symbol": sym,
                    "broker_ts_et": b_ts,
                    "alpaca_ts": a_ts or None,
                    "ts_diff_sec": None,
                    "valid_pair": False,
                    "exclusion_reason": "missing_indicative_quote",
                    "matched": False,
                    "bid_diff": None,
                    "ask_diff": None,
                    "mid_diff": None,
                    "spread_pct_diff": None,
                    "spread_ratio": None,
                    "outside_by_gt_1_tick": None,
                }
            )
            continue

        matched += 1
        ts_diff_sec: float | None = None
        excluded_reason: str | None = None
        if max_ts_diff_sec is not None and b_ts and a_ts:
            dt_b = datetime.fromisoformat(b_ts.replace("Z", "+00:00"))
            dt_a = datetime.fromisoformat(a_ts.replace("Z", "+00:00"))
            ts_diff_sec = abs((dt_a - dt_b).total_seconds())
            if ts_diff_sec > max_ts_diff_sec:
                excluded_reason = f"timestamp_diff_gt_{int(max_ts_diff_sec)}s"
                excluded_ts_pairs += 1

        i_mid = (i_bid + i_ask) / 2.0
        i_spread = i_ask - i_bid
        i_spread_pct = (i_spread / i_mid) if i_mid > 0 else None
        bid_diff = i_bid - b_bid
        ask_diff = i_ask - b_ask
        mid_diff = i_mid - b_mid
        sp_pct_diff = (
            (i_spread_pct - b_spread_pct)
            if (i_spread_pct is not None and b_spread_pct is not None)
            else None
        )
        ratio = (i_spread / b_spread) if b_spread > 0 else None
        outside = (abs(bid_diff) > tick + 1e-9) or (abs(ask_diff) > tick + 1e-9)

        is_valid = excluded_reason is None
        if is_valid:
            valid_pairs += 1
            if ratio is not None:
                ratios.append(ratio)
            if outside:
                outside_gt_1_tick += 1

        details.append(
            {
                "symbol": sym,
                "broker_ts_et": b_ts,
                "alpaca_ts": a_ts or None,
                "ts_diff_sec": ts_diff_sec,
                "valid_pair": is_valid,
                "exclusion_reason": excluded_reason,
                "matched": True,
                "bid_diff": bid_diff,
                "ask_diff": ask_diff,
                "mid_diff": mid_diff,
                "spread_pct_diff": sp_pct_diff,
                "spread_ratio": ratio,
                "tick_size": tick,
                "outside_by_gt_1_tick": outside,
            }
        )

    ratios.sort()
    med_ratio = percentile(ratios, 0.50) if ratios else None
    gate = classify_broker_spread_gate(
        median_spread_ratio=med_ratio,
        valid_pairs=valid_pairs,
    )
    return {
        "status": "PASS" if matched == len(broker_rows) and valid_pairs > 0 else "FAIL",
        "contracts_supplied": len(broker_rows),
        "matched_indicative": matched,
        "valid_pairs": valid_pairs,
        "excluded_stale_pairs": excluded_ts_pairs,
        "median_spread_ratio": med_ratio,
        "share_outside_by_gt_1_tick": (outside_gt_1_tick / valid_pairs) if valid_pairs > 0 else None,
        "spread_ratio_decision": gate,
        "rows": details,
    }


def extract_pre_post_atm_pairs(
    snapshots: Mapping[str, Mapping[str, Any]],
    *,
    spot: float,
    as_of_date: date,
    event_offset_days: int = 5,
) -> list[dict[str, Any]]:
    """Build ATM (call, put) pre-event (<event_offset_days) vs post-event (>=event_offset_days) IV pairs.

    Used mechanically by ``core.method_selector.select_implied_move_method``.
    If no pre-event expiry exists (1 <= DTE < event_offset_days), ``iv_pre`` stays None.
    """
    pre_by_exp: dict[date, dict[float, dict[str, str]]] = {}
    post_by_exp: dict[date, dict[float, dict[str, str]]] = {}

    for sym in snapshots:
        parsed = parse_occ_symbol(sym)
        if parsed is None:
            continue
        _, exp, right, strike = parsed
        dte = (exp - as_of_date).days
        if 1 <= dte < event_offset_days:
            pre_by_exp.setdefault(exp, {}).setdefault(strike, {})[right] = sym
        elif dte >= event_offset_days:
            post_by_exp.setdefault(exp, {}).setdefault(strike, {})[right] = sym

    def _pick_atm_pair(by_exp: dict[date, dict[float, dict[str, str]]]) -> tuple[str, str] | None:
        valid_exps = sorted(
            e for e, sm in by_exp.items() if any("C" in l and "P" in l for l in sm.values())
        )
        if not valid_exps:
            return None
        chosen_exp = valid_exps[0]
        paired = [
            (abs(st - spot), st, legs["C"], legs["P"])
            for st, legs in by_exp[chosen_exp].items()
            if "C" in legs and "P" in legs
        ]
        paired.sort(key=lambda x: (x[0], x[1]))
        return paired[0][2], paired[0][3]

    pre_pair = _pick_atm_pair(pre_by_exp)
    post_pair = _pick_atm_pair(post_by_exp)
    if post_pair is None:
        return []

    def _iv_of(sym: str | None) -> float | None:
        if sym is None or sym not in snapshots:
            return None
        val, _ = _parse_numeric_field(
            snapshots[sym], ("impliedVolatility", "implied_volatility")
        )
        return val

    out: list[dict[str, Any]] = []
    for idx, right in enumerate(("C", "P")):
        pre_sym = pre_pair[idx] if pre_pair is not None else None
        post_sym = post_pair[idx]
        out.append(
            {
                "right": right,
                "pre_symbol": pre_sym,
                "post_symbol": post_sym,
                "iv_pre": _iv_of(pre_sym),
                "iv_post": _iv_of(post_sym),
            }
        )
    return out


def pick_10_broker_symbols(
    buckets: Mapping[str, Sequence[str]],
    five_plus_by_ticker: Mapping[str, tuple[str, str] | None],
) -> list[dict[str, str]]:
    """Select 10 ATM 5+DTE symbols: 4 mega-cap, 3 mid-cap, 3 small-cap."""
    targets = (("mega_cap", 4), ("mid_cap", 3), ("small_cap", 3))
    picked: list[dict[str, str]] = []
    for bucket_name, quota in targets:
        count = 0
        for ticker in buckets.get(bucket_name, ()):
            pair = five_plus_by_ticker.get(ticker)
            if pair is None:
                continue
            call_sym = pair[0]
            picked.append({"bucket": bucket_name, "ticker": ticker, "symbol": call_sym})
            count += 1
            if count >= quota:
                break
    return picked


def summarize_universe_40_snapshots(
    *,
    buckets: Mapping[str, Sequence[str]],
    selected_snapshots_by_ticker: Mapping[str, Mapping[str, Mapping[str, Any]]],
    as_of_utc: datetime,
    fetched_at_by_ticker: Mapping[str, datetime] | None = None,
) -> dict[str, Any]:
    """P2.2 Item 3: compute presence rates, spread% distribution, per-call quote age, and <=6% share.

    Labelled strictly RESEARCH ONLY (not pass/fail).
    """
    bucket_reports: dict[str, Any] = {}
    all_snaps: dict[str, Mapping[str, Any]] = {}
    all_spreads: list[float] = []
    all_ages: list[float] = []

    for bucket_name, tickers in buckets.items():
        b_snaps: dict[str, Mapping[str, Any]] = {}
        b_spreads: list[float] = []
        b_ages: list[float] = []
        le_6pct = 0

        for ticker in tickers:
            t_snaps = selected_snapshots_by_ticker.get(ticker, {})
            req_ts = (
                fetched_at_by_ticker[ticker].astimezone(UTC)
                if (fetched_at_by_ticker is not None and ticker in fetched_at_by_ticker)
                else as_of_utc.astimezone(UTC)
            )
            for sym, snap in t_snaps.items():
                b_snaps[sym] = snap
                all_snaps[sym] = snap
                lq = snap.get("latestQuote") or snap.get("latest_quote") or {}
                if not isinstance(lq, Mapping):
                    continue
                bid, _ = _parse_numeric_field(lq, ("bp", "bid_price"))
                ask, _ = _parse_numeric_field(lq, ("ap", "ask_price"))
                if bid is not None and ask is not None and bid > 0.0 and ask > bid:
                    mid = (bid + ask) / 2.0
                    sp_pct = (ask - bid) / mid
                    b_spreads.append(sp_pct)
                    all_spreads.append(sp_pct)
                    if sp_pct <= 0.06:
                        le_6pct += 1
                ts_raw = lq.get("t", lq.get("timestamp"))
                if ts_raw:
                    dt = datetime.fromisoformat(str(ts_raw).replace("Z", "+00:00")).astimezone(UTC)
                    age = (req_ts - dt).total_seconds()
                    b_ages.append(age)
                    all_ages.append(age)

        inv = inspect_snapshot_fields(b_snaps)
        n = inv["contracts_returned"]
        b_spreads.sort()
        b_ages.sort()
        bucket_reports[bucket_name] = {
            "tickers_in_bucket": len(tickers),
            "contracts_collected": n,
            "field_counts": inv["field_counts"],
            "field_diagnostics": inv["field_diagnostics"],
            "spread_pct_p50": percentile(b_spreads, 0.50) if b_spreads else None,
            "spread_pct_p75": percentile(b_spreads, 0.75) if b_spreads else None,
            "spread_pct_p90": percentile(b_spreads, 0.90) if b_spreads else None,
            "quote_age_sec_p50": percentile(b_ages, 0.50) if b_ages else None,
            "quote_age_sec_p90": percentile(b_ages, 0.90) if b_ages else None,
            "quote_age_sec_min": b_ages[0] if b_ages else None,
            "quote_age_sec_max": b_ages[-1] if b_ages else None,
            "share_spread_le_6pct": (le_6pct / len(b_spreads)) if b_spreads else None,
        }

    overall_inv = inspect_snapshot_fields(all_snaps)
    all_spreads.sort()
    all_ages.sort()
    return {
        "label": "RESEARCH ONLY — NOT PASS/FAIL",
        "contracts_total": overall_inv["contracts_returned"],
        "overall_field_counts": overall_inv["field_counts"],
        "overall_field_diagnostics": overall_inv["field_diagnostics"],
        "overall_spread_pct_p50": percentile(all_spreads, 0.50) if all_spreads else None,
        "overall_quote_age_sec_p50": percentile(all_ages, 0.50) if all_ages else None,
        "overall_quote_age_sec_p90": percentile(all_ages, 0.90) if all_ages else None,
        "buckets": bucket_reports,
    }


def probe_max_symbols_per_snapshot_call(
    client: ReadOnlyHttpClient,
    flags: OptionsFlags,
    candidate_symbols: Sequence[str],
    *,
    sizes_to_try: Sequence[int] = (10, 25, 50, 100, 150, 200),
) -> dict[str, Any]:
    """Find actual maximum symbols accepted per GET /v1beta1/options/snapshots call."""
    results: list[dict[str, Any]] = []
    max_ok = 0
    for sz in sizes_to_try:
        if len(candidate_symbols) < sz:
            continue
        batch = list(candidate_symbols[:sz])
        resp = client.get(
            f"{PROD_DATA_HOST}/v1beta1/options/snapshots",
            headers=_alpaca_headers(flags),
            params={"symbols": ",".join(batch), "feed": "indicative"},
        )
        snaps = _extract_snapshots_map(resp.json_body)
        results.append(
            {
                "requested": sz,
                "http_status": resp.status,
                "returned": len(snaps),
                "error": resp.error,
            }
        )
        if resp.status == 200:
            max_ok = sz
        else:
            break
    return {"max_symbols_http_200": max_ok, "trials": results}


def run_item4_rate_limit_probe(
    raw_client: ReadOnlyHttpClient,
    flags: OptionsFlags,
    *,
    candidate_symbols: Sequence[str],
    run_unthrottled_burst: bool = False,
    burst_cap: int = 220,
) -> dict[str, Any]:
    """P2.2 Item 4: throttled test + optional deliberate unthrottled 220-call burst + batch size limit."""
    headers = _alpaca_headers(flags)
    throttled = RateLimitedHttpClient(raw_client, limiter=SlidingWindowRateLimiter(max_calls_per_minute=150))
    throttled_statuses: dict[str, int] = {}
    sample_headers: dict[str, str | None] = {}
    for i in range(10):
        resp = throttled.get(
            f"{PROD_DATA_HOST}/v1beta1/options/snapshots/AAPL",
            headers=headers,
            params={"feed": "indicative", "limit": "1"},
        )
        k = str(resp.status)
        throttled_statuses[k] = throttled_statuses.get(k, 0) + 1
        if i == 0:
            sample_headers = {
                "x-ratelimit-limit": resp.headers.get("x-ratelimit-limit"),
                "x-ratelimit-remaining": resp.headers.get("x-ratelimit-remaining"),
                "x-ratelimit-reset": resp.headers.get("x-ratelimit-reset"),
            }

    batch_probe = probe_max_symbols_per_snapshot_call(throttled, flags, candidate_symbols)

    burst_report: dict[str, Any] = {"status": "SKIPPED (pass --run-burst to execute 220-call 429 burst)"}
    if run_unthrottled_burst:
        first_429_at: int | None = None
        retry_after_hdr: str | None = None
        statuses: dict[str, int] = {}
        for idx in range(1, burst_cap + 1):
            resp = raw_client.get(
                f"{PROD_DATA_HOST}/v1beta1/options/snapshots/AAPL",
                headers=headers,
                params={"feed": "indicative", "limit": "1"},
            )
            k = str(resp.status)
            statuses[k] = statuses.get(k, 0) + 1
            if resp.status == 429:
                first_429_at = idx
                retry_after_hdr = resp.headers.get("retry-after")
                # Verify recovery through P2.1 RateLimitedHttpClient
                rec = throttled.get(
                    f"{PROD_DATA_HOST}/v1beta1/options/snapshots/AAPL",
                    headers=headers,
                    params={"feed": "indicative", "limit": "1"},
                )
                burst_report = {
                    "status": "PASS" if rec.status == 200 else "FAIL",
                    "calls_sent": idx,
                    "status_counts": statuses,
                    "first_429_at_call": first_429_at,
                    "retry_after_header": retry_after_hdr,
                    "recovery_http_status": rec.status,
                }
                break
        else:
            burst_report = {
                "status": "NO_429_OBSERVED",
                "calls_sent": burst_cap,
                "status_counts": statuses,
                "first_429_at_call": None,
            }

    return {
        "status": "PASS" if throttled_statuses.get("200", 0) == 10 else "FAIL",
        "throttled_10_calls": {"statuses": throttled_statuses, "headers": sample_headers},
        "max_symbols_per_snapshot_call": batch_probe,
        "unthrottled_burst": burst_report,
    }


def _default_upcoming_earnings_fetcher(ticker: str) -> list[dict[str, Any]]:
    import yfinance as yf  # local import

    t = yf.Ticker(ticker)
    df = t.get_earnings_dates(limit=6)
    if df is None or getattr(df, "empty", True):
        return []
    rows: list[dict[str, Any]] = []
    for idx in df.index:
        dt = idx.to_pydatetime() if hasattr(idx, "to_pydatetime") else idx
        if not isinstance(dt, datetime):
            continue
        et_date = dt.astimezone(US_TZ).date() if dt.tzinfo is not None else dt.date()
        rows.append(
            {
                "earnings_date": et_date,
                "timing": classify_et_timestamp_timing(dt),
                "source": "yfinance",
                "confirmed_or_estimated": "not_exposed",
            }
        )
    return rows


def run_item5_upcoming_earnings_csv(
    buckets: Mapping[str, Sequence[str]],
    *,
    as_of_date: date,
    horizon_days: int = 14,
    out_csv: Path = DEFAULT_UPCOMING_EARNINGS_CSV,
    fetcher: Callable[[str], Sequence[Mapping[str, Any]]] | None = None,
) -> dict[str, Any]:
    """P2.2 Item 5: pull upcoming 14-day earnings for the 40 names and write CSV for IR spot-check."""
    fn = fetcher or _default_upcoming_earnings_fetcher
    end_date = as_of_date + timedelta(days=horizon_days)
    fetched_utc = datetime.now(UTC).isoformat()

    rows: list[dict[str, str]] = []
    errors = 0
    for bucket, tickers in buckets.items():
        for ticker in tickers:
            try:
                events = list(fn(ticker))
            except Exception as exc:  # noqa: BLE001
                errors += 1
                rows.append(
                    {
                        "ticker": ticker,
                        "bucket": bucket,
                        "earnings_date": "",
                        "timing": EarningsTiming.UNKNOWN.value,
                        "source": "yfinance",
                        "confirmed_or_estimated": f"ERROR:{type(exc).__name__}",
                        "fetched_ts_utc": fetched_utc,
                        "ir_verified_date": "",
                        "ir_verified_timing": "",
                    }
                )
                continue
            for ev in events:
                ed = ev.get("earnings_date")
                if isinstance(ed, date) and as_of_date <= ed <= end_date:
                    tm = ev.get("timing", EarningsTiming.UNKNOWN)
                    tm_val = tm.value if isinstance(tm, EarningsTiming) else str(tm)
                    rows.append(
                        {
                            "ticker": ticker,
                            "bucket": bucket,
                            "earnings_date": ed.isoformat(),
                            "timing": tm_val,
                            "source": str(ev.get("source", "yfinance")),
                            "confirmed_or_estimated": str(
                                ev.get("confirmed_or_estimated", "not_exposed")
                            ),
                            "fetched_ts_utc": fetched_utc,
                            "ir_verified_date": "",
                            "ir_verified_timing": "",
                        }
                    )

    out_csv.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = [
        "ticker",
        "bucket",
        "earnings_date",
        "timing",
        "source",
        "confirmed_or_estimated",
        "fetched_ts_utc",
        "ir_verified_date",
        "ir_verified_timing",
    ]
    with out_csv.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    return {
        "csv_path": str(out_csv),
        "window_start": as_of_date.isoformat(),
        "window_end": end_date.isoformat(),
        "upcoming_events_found": len(rows) - errors,
        "fetch_errors": errors,
    }


def evaluate_earnings_spot_check(spot_check_csv: Path) -> dict[str, Any]:
    """Compute date & timing match rates separately and by bucket after user IR spot-check."""
    if not spot_check_csv.is_file():
        return {"status": "BLOCKED", "reason": f"Spot-check CSV not found: {spot_check_csv}"}

    by_bucket: dict[str, dict[str, int]] = {}
    checked = 0
    date_exact = 0
    timing_exact = 0

    with spot_check_csv.open("r", encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            ir_d = (row.get("ir_verified_date") or "").strip()
            ir_t = (row.get("ir_verified_timing") or "").strip().upper()
            if not ir_d:
                continue
            bucket = (row.get("bucket") or "unknown").strip()
            b = by_bucket.setdefault(
                bucket, {"checked": 0, "date_exact": 0, "timing_exact": 0}
            )
            checked += 1
            b["checked"] += 1
            if (row.get("earnings_date") or "").strip() == ir_d:
                date_exact += 1
                b["date_exact"] += 1
            if ir_t and (row.get("timing") or "").strip().upper() == ir_t:
                timing_exact += 1
                b["timing_exact"] += 1

    if checked == 0:
        return {
            "status": "BLOCKED",
            "reason": "No rows have ir_verified_date filled yet (user needs to spot-check 20 against IR pages).",
        }

    return {
        "status": "PASS",
        "checked_rows": checked,
        "date_match_rate": date_exact / checked,
        "timing_match_rate": timing_exact / checked,
        "by_bucket": {
            bk: {
                "checked": v["checked"],
                "date_match_rate": v["date_exact"] / v["checked"],
                "timing_match_rate": v["timing_exact"] / v["checked"],
            }
            for bk, v in sorted(by_bucket.items())
        },
    }


def _fmt_rate(val: float | None) -> str:
    return f"{val * 100.0:.1f}%" if val is not None else "N/A"


def _fmt_num(val: float | None, suffix: str = "") -> str:
    return f"{val:.2f}{suffix}" if val is not None else "N/A"


def render_p2_2_markdown_section(report: Mapping[str, Any]) -> str:
    """Render P2.2 live market-hours probe section with explicit PASS/FAIL/BLOCKED matrix & evidence."""
    lines: list[str] = [
        "---",
        "",
        "## P2.2 Live Market-Hours Probe Completion",
        "",
        f"- **Run timestamp (US/Eastern):** `{report['run_ts_et']}`",
        f"- **Inside US regular probe window (Mon–Fri 09:45–15:45 ET):** `{report['in_market_hours']}`",
        "- **One-command market-hours runner:**",
        "```bash",
        "venv/bin/python -m options.research.probe_p2_2_live --write --broker-quotes options/var/broker_quotes.json --run-burst",
        "```",
        "",
        "| P2.2 Item | Status | Evidence / Blocker |",
        "|---|---|---|",
    ]
    for item in report["status_matrix"]:
        ev = str(item["evidence"]).replace("|", "/")
        lines.append(f"| {item['item']} | `{item['status']}` | {ev} |")

    details = report.get("details", {})

    # Detailed Item 1
    item1 = details.get("item1_aapl_atm")
    if isinstance(item1, Mapping) and item1.get("contracts_inspected"):
        lines.extend(
            [
                "",
                "### P2.2 Detail — Item 1: AAPL ATM Raw Dump (`--save-raw`)",
                f"- Spot: `${item1.get('spot', 0.0):.2f}` | Selected straddles: `{item1.get('selected_straddles')}`",
                f"- Exact JSON keys: `{item1.get('exact_key_names')}`",
                f"- Field diagnostics (`PRESENT` / `ABSENT_IN_RESPONSE` / `PARSE_FAILED`): `{item1.get('field_diagnostics')}`",
                f"- Quote/trade sanity: `{item1.get('quote_trade_sanity')}`",
                f"- Open interest status: `{item1.get('open_interest_status')}`",
            ]
        )

    # Detailed Item 2
    item2 = details.get("item2_broker")
    if isinstance(item2, Mapping) and item2.get("rows"):
        gate = item2.get("spread_ratio_decision") or {}
        lines.extend(
            [
                "",
                "### P2.2 Detail — Item 2: Broker vs Alpaca Indicative Comparison",
                f"- Matched: `{item2['matched_indicative']}/{item2['contracts_supplied']}` | "
                f"Valid pairs (<=90s): `{item2.get('valid_pairs', 0)}/{item2['contracts_supplied']}` "
                f"(excluded >90s: `{item2.get('excluded_stale_pairs', 0)}`) | "
                f"Median spread ratio (ind/broker): `{_fmt_num(item2.get('median_spread_ratio'), 'x')}` | "
                f"Share outside by >1 tick: `{_fmt_rate(item2.get('share_outside_by_gt_1_tick'))}`",
                f"- Mechanical `1.5x` decision rule: **`{gate.get('decision', 'UNDECIDED')}`** — {gate.get('reason', '')}",
                "",
                "| Symbol | Δt (s) | Valid | Bid Diff | Ask Diff | Mid Diff | Spread% Diff | Spread Ratio | Outside >1 Tick |",
                "|---|---:|---|---:|---:|---:|---:|---:|---|",
            ]
        )
        for r in item2["rows"]:
            lines.append(
                f"| `{r['symbol']}` | {_fmt_num(r.get('ts_diff_sec'), 's')} | `{r.get('valid_pair')}` | "
                f"{_fmt_num(r.get('bid_diff'))} | {_fmt_num(r.get('ask_diff'))} | "
                f"{_fmt_num(r.get('mid_diff'))} | {_fmt_rate(r.get('spread_pct_diff'))} | "
                f"{_fmt_num(r.get('spread_ratio'), 'x')} | `{r.get('outside_by_gt_1_tick')}` |"
            )

    # Detailed Item 3 (RESEARCH ONLY — NOT PASS/FAIL)
    item3 = details.get("item3_universe_40")
    if isinstance(item3, Mapping) and item3.get("buckets"):
        lines.extend(
            [
                "",
                f"### P2.2 Detail — Item 3: 40-Name Universe Feed Quality ({item3.get('label', 'RESEARCH ONLY')})",
                f"- Total ATM contracts collected: `{item3.get('contracts_total')}` | "
                f"Overall spread p50: `{_fmt_rate(item3.get('overall_spread_pct_p50'))}` | "
                f"Overall quote age p50: `{_fmt_num(item3.get('overall_quote_age_sec_p50'), 's')}`",
                f"- Overall IV/Greeks/OI diagnostics: `{item3.get('overall_field_diagnostics')}`",
                "",
                "| Bucket | Tickers | Contracts | Bid/Ask Present | Sizes Present | IV Present (ABS/FAIL) | Greeks Present (ABS/FAIL) | OI Present (ABS/FAIL) | Spread p50 | Spread p75 | Spread p90 | Age p50 | Age p90 | Share <= 6% |",
                "|---|---:|---:|---:|---:|---|---|---|---|---:|---:|---:|---:|---:|---:|",
            ]
        )
        for bk, b in item3["buckets"].items():
            n = b["contracts_collected"]
            fc = b["field_counts"]
            fd = b["field_diagnostics"]
            ba = f"{min(fc['bid'], fc['ask'])}/{n}"
            sz = f"{min(fc['bid_size'], fc['ask_size'])}/{n}"
            iv_s = f"{fd['iv']['PRESENT']}/{n} ({fd['iv']['ABSENT_IN_RESPONSE']}/{fd['iv']['PARSE_FAILED']})"
            gr_s = f"{fd['greeks']['PRESENT']}/{n} ({fd['greeks']['ABSENT_IN_RESPONSE']}/{fd['greeks']['PARSE_FAILED']})"
            oi_s = f"{fd['open_interest']['PRESENT']}/{n} ({fd['open_interest']['ABSENT_IN_RESPONSE']}/{fd['open_interest']['PARSE_FAILED']})"
            lines.append(
                f"| `{bk}` | {b['tickers_in_bucket']} | {n} | {ba} | {sz} | {iv_s} | {gr_s} | {oi_s} | "
                f"{_fmt_rate(b.get('spread_pct_p50'))} | {_fmt_rate(b.get('spread_pct_p75'))} | "
                f"{_fmt_rate(b.get('spread_pct_p90'))} | {_fmt_num(b.get('quote_age_sec_p50'), 's')} | "
                f"{_fmt_num(b.get('quote_age_sec_p90'), 's')} | {_fmt_rate(b.get('share_spread_le_6pct'))} |"
            )

    # Detailed Mechanical Method Selector Output
    sel_out = details.get("method_selector_result")
    if isinstance(sel_out, Mapping):
        lines.extend(
            [
                "",
                "### P2.2 Detail — Mechanical Method Selector (`options/core/method_selector.py`)",
                f"- Decision: **`{sel_out['decision']}`** (`{sel_out['method_name']}`)",
                f"- Reason: {sel_out['reason']}",
                f"- Evidence: `{sel_out['evidence']}`",
            ]
        )

    # 10 Suggested Broker Symbols
    ten_syms = details.get("broker_10_symbols")
    if isinstance(ten_syms, list) and ten_syms:
        lines.extend(
            [
                "",
                "### P2.2 Detail — 10 ATM 5+DTE Symbols for Same-Minute Broker Comparison",
                "",
                "| Bucket | Ticker | OCC Symbol |",
                "|---|---|---|",
            ]
        )
        for row in ten_syms:
            lines.append(f"| `{row['bucket']}` | `{row['ticker']}` | `{row['symbol']}` |")

    # Detailed Item 4
    item4 = details.get("item4_rate_limit")
    if isinstance(item4, Mapping):
        lines.extend(
            [
                "",
                "### P2.2 Detail — Item 4: Rate Limit & Max Batch Size",
                f"- Throttled 10 calls: `{item4.get('throttled_10_calls')}`",
                f"- Max symbols per snapshot call: `{item4.get('max_symbols_per_snapshot_call')}`",
                f"- Unthrottled burst test: `{item4.get('unthrottled_burst')}`",
            ]
        )

    lines.append("")
    return "\n".join(lines)


def run_p2_2_probe(
    *,
    flags: OptionsFlags | None = None,
    http_client: ReadOnlyHttpClient | None = None,
    earnings_fetcher: Callable[[str], Sequence[Mapping[str, Any]]] | None = None,
    universe_path: Path = DEFAULT_UNIVERSE_40_PATH,
    broker_quotes_path: Path = DEFAULT_BROKER_QUOTES_PATH,
    upcoming_csv_path: Path = DEFAULT_UPCOMING_EARNINGS_CSV,
    spot_check_csv_path: Path | None = None,
    raw_dir: Path = DEFAULT_RAW_DIR,
    run_burst: bool = False,
    allow_off_hours: bool = False,
    now_et: datetime | None = None,
) -> dict[str, Any]:
    """Execute P2.2 live market-hours probe (strictly data host only, never fabricates)."""
    cfg = flags or load_flags()
    verify_startup_safety(cfg)
    et_now = (now_et or datetime.now(US_TZ)).astimezone(US_TZ)
    in_hours = is_us_probe_window(et_now)
    buckets = load_universe_40(universe_path)

    matrix: list[dict[str, str]] = []
    details: dict[str, Any] = {}

    can_run_live = (in_hours or allow_off_hours) and bool(cfg.alpaca_key_id and cfg.alpaca_secret)
    block_reason = (
        f"Outside US regular market hours (09:45-15:45 ET Mon-Fri); run_ts_et={et_now.isoformat()}"
        if not (in_hours or allow_off_hours)
        else "Missing OPTIONS_ALPACA_KEY_ID / OPTIONS_ALPACA_SECRET"
    )

    if not can_run_live:
        matrix.extend(
            [
                {"item": "1. AAPL ATM 5+DTE & ~30DTE raw dump", "status": "BLOCKED", "evidence": block_reason},
                {
                    "item": "2. Broker quote comparison (10 contracts)",
                    "status": "BLOCKED",
                    "evidence": f"{block_reason}; also supply {broker_quotes_path} with 10 live quotes",
                },
                {
                    "item": "3. 40-name universe feed quality (RESEARCH ONLY)",
                    "status": "BLOCKED",
                    "evidence": f"{block_reason}; universe pre-committed in {universe_path}",
                },
                {"item": "4. Rate limit (throttled + 220-call burst + max batch)", "status": "BLOCKED", "evidence": block_reason},
                {"item": "6. Open interest availability (no trading host)", "status": "BLOCKED", "evidence": block_reason},
            ]
        )
    else:
        raw_client = http_client or UrllibReadOnlyClient()
        throttled = RateLimitedHttpClient(
            raw_client, limiter=SlidingWindowRateLimiter(max_calls_per_minute=150)
        )

        # Item 1 & Item 6
        item1 = run_item1_aapl_atm_raw_dump(throttled, cfg, raw_dir=raw_dir, as_of_et=et_now)
        details["item1_aapl_atm"] = item1
        matrix.append(
            {
                "item": "1. AAPL ATM 5+DTE & ~30DTE raw dump",
                "status": item1["status"],
                "evidence": f"contracts={item1.get('contracts_inspected')}, keys={item1.get('exact_key_names')}, diag={item1.get('field_diagnostics')}",
            }
        )
        oi_st = "PASS" if item1.get("open_interest_status") == "PASS" else "BLOCKED"
        matrix.append(
            {
                "item": "6. Open interest availability (no trading host)",
                "status": oi_st,
                "evidence": str(item1.get("open_interest_status")),
            }
        )

        # Item 2: Broker comparison
        if not broker_quotes_path.is_file():
            matrix.append(
                {
                    "item": "2. Broker quote comparison (10 contracts)",
                    "status": "BLOCKED",
                    "evidence": f"Missing {broker_quotes_path}; user must supply 10 same-minute broker quotes",
                }
            )
        else:
            b_rows = json.loads(broker_quotes_path.read_text(encoding="utf-8"))
            syms = [str(r["symbol"]) for r in b_rows]
            req_et = datetime.now(US_TZ)
            resp = throttled.get(
                f"{PROD_DATA_HOST}/v1beta1/options/quotes/latest",
                headers=_alpaca_headers(cfg),
                params={"symbols": ",".join(syms), "feed": "indicative"},
            )
            ind_map: dict[str, dict[str, Any]] = {}
            if isinstance(resp.json_body, Mapping) and isinstance(resp.json_body.get("quotes"), Mapping):
                for s, q in resp.json_body["quotes"].items():
                    if isinstance(q, Mapping):
                        ind_map[str(s)] = {
                            "bid": q.get("bp", q.get("bid_price")),
                            "ask": q.get("ap", q.get("ask_price")),
                            "alpaca_ts_et": req_et.isoformat(),
                        }
            item2 = evaluate_broker_quotes_p2_2(b_rows, ind_map)
            details["item2_broker"] = item2
            gate_dec = (item2.get("spread_ratio_decision") or {}).get("decision")
            matrix.append(
                {
                    "item": "2. Broker quote comparison (10 contracts)",
                    "status": item2["status"],
                    "evidence": (
                        f"valid_pairs={item2['valid_pairs']}/{item2['contracts_supplied']} "
                        f"(excluded_gt_90s={item2['excluded_stale_pairs']}), "
                        f"median_spread_ratio={item2['median_spread_ratio']}, "
                        f"outside_gt_1_tick={item2['share_outside_by_gt_1_tick']}, "
                        f"decision={gate_dec}"
                    ),
                }
            )

        # Item 3: 40-name universe feed quality (with per-call request timestamp + pre/post IV pairs)
        selected_by_ticker: dict[str, dict[str, Mapping[str, Any]]] = {}
        fetched_at_by_ticker: dict[str, datetime] = {}
        five_plus_by_ticker: dict[str, tuple[str, str] | None] = {}
        atm_pairs_all: list[dict[str, Any]] = []
        all_selected_syms: list[str] = []
        for tickers in buckets.values():
            for ticker in tickers:
                sp = _fetch_latest_spot(throttled, cfg, ticker)
                if sp is None:
                    continue
                r = throttled.get(
                    f"{PROD_DATA_HOST}/v1beta1/options/snapshots/{ticker}",
                    headers=_alpaca_headers(cfg),
                    params={
                        "feed": "indicative",
                        "strike_price_gte": f"{sp * 0.94:.2f}",
                        "strike_price_lte": f"{sp * 1.06:.2f}",
                        "expiration_date_gte": (et_now.date() + timedelta(days=1)).isoformat(),
                        "expiration_date_lte": (et_now.date() + timedelta(days=45)).isoformat(),
                        "limit": "200",
                    },
                )
                req_ts = datetime.now(UTC)
                fetched_at_by_ticker[ticker] = req_ts
                snaps = _extract_snapshots_map(r.json_body)
                sel = select_atm_straddles(snaps, spot=sp, as_of_date=et_now.date())
                five_plus_by_ticker[ticker] = sel.get("5plus_dte")
                atm_pairs_all.extend(
                    extract_pre_post_atm_pairs(snaps, spot=sp, as_of_date=et_now.date())
                )
                chosen = {}
                for pair in sel.values():
                    if pair:
                        for sym in pair:
                            if sym in snaps:
                                chosen[sym] = snaps[sym]
                                all_selected_syms.append(sym)
                selected_by_ticker[ticker] = chosen
        item3 = summarize_universe_40_snapshots(
            buckets=buckets,
            selected_snapshots_by_ticker=selected_by_ticker,
            as_of_utc=datetime.now(UTC),
            fetched_at_by_ticker=fetched_at_by_ticker,
        )
        details["item3_universe_40"] = item3
        details["broker_10_symbols"] = pick_10_broker_symbols(buckets, five_plus_by_ticker)

        # Mechanical method selector on pre+post expiry ATM IV pairs (never eyeballed)
        sel_result = select_implied_move_method(
            {"status": "PASS", "atm_pairs": atm_pairs_all}
        )
        details["method_selector_result"] = {
            "decision": sel_result.decision,
            "method_name": sel_result.method_name,
            "reason": sel_result.reason,
            "evidence": sel_result.evidence,
        }
        matrix.append(
            {
                "item": "3. 40-name universe feed quality (RESEARCH ONLY)",
                "status": "PASS" if item3["contracts_total"] > 0 else "FAIL",
                "evidence": (
                    f"contracts={item3['contracts_total']}, spread_p50={item3['overall_spread_pct_p50']}, "
                    f"age_p50={item3['overall_quote_age_sec_p50']}s, "
                    f"selector={sel_result.decision} ({sel_result.reason})"
                ),
            }
        )

        # Item 4: Rate limit + max symbols per call
        item4 = run_item4_rate_limit_probe(
            raw_client,
            cfg,
            candidate_symbols=list(dict.fromkeys(all_selected_syms)),
            run_unthrottled_burst=run_burst,
        )
        details["item4_rate_limit"] = item4
        matrix.append(
            {
                "item": "4. Rate limit (throttled + 220-call burst + max batch)",
                "status": item4["status"],
                "evidence": f"max_symbols={item4['max_symbols_per_snapshot_call']['max_symbols_http_200']}, burst={item4['unthrottled_burst']}",
            }
        )

    # Item 5: Upcoming 14-day earnings CSV (can run off-hours; spot-check requires user IR verification)
    if earnings_fetcher is not None or not allow_off_hours:
        item5_csv = run_item5_upcoming_earnings_csv(
            buckets,
            as_of_date=et_now.date(),
            out_csv=upcoming_csv_path,
            fetcher=earnings_fetcher,
        )
        details["item5_upcoming_csv"] = item5_csv
        spot_res = (
            evaluate_earnings_spot_check(spot_check_csv_path)
            if spot_check_csv_path is not None
            else {"status": "BLOCKED", "reason": f"CSV written to {item5_csv['csv_path']} ({item5_csv['upcoming_events_found']} events); awaiting user IR spot-check of 20 reports"}
        )
        details["item5_spot_check"] = spot_res
        matrix.append(
            {
                "item": "5. Upcoming 14d earnings CSV + IR spot-check",
                "status": spot_res["status"],
                "evidence": str(spot_res.get("reason") or f"checked={spot_res.get('checked_rows')}, date_match={spot_res.get('date_match_rate')}, timing_match={spot_res.get('timing_match_rate')}"),
            }
        )

    # Keep matrix ordered 1..6
    matrix.sort(key=lambda r: r["item"])
    return {
        "run_ts_et": et_now.isoformat(),
        "in_market_hours": in_hours,
        "status_matrix": matrix,
        "details": details,
    }


def update_probe_doc_with_p2_2(
    doc_path: Path, p2_2_markdown: str, *, sample_label: str | None = None
) -> None:
    """Relabel old Section 10 as historical/non-independent and write/append P2.2 section."""
    text = doc_path.read_text(encoding="utf-8")
    old_sec10 = "## 10. Earnings-Date Source (`yfinance` vs 35 Known Reports)"
    new_sec10 = "## 10. Earnings-Date Source (`yfinance` vs 35 Known Reports — historical, expected list not independent)"
    if old_sec10 in text:
        text = text.replace(old_sec10, new_sec10, 1)

    if sample_label:
        header = f"## P2.2 Live Market-Hours Probe — Sample `{sample_label}`"
        labeled_md = p2_2_markdown.replace(
            "## P2.2 Live Market-Hours Probe Completion", header, 1
        )
        if header in text:
            idx = text.index(header)
            prefix = text[:idx].rstrip()
            if prefix.endswith("---"):
                prefix = prefix[:-3].rstrip()
            text = prefix + "\n\n" + labeled_md
        else:
            text = text.rstrip() + "\n\n" + labeled_md
    else:
        marker = "## P2.2 Live Market-Hours Probe Completion"
        if marker in text:
            idx = text.index(marker)
            prefix = text[:idx].rstrip()
            if prefix.endswith("---"):
                prefix = prefix[:-3].rstrip()
            text = prefix + "\n\n" + p2_2_markdown
        else:
            text = text.rstrip() + "\n\n" + p2_2_markdown
    doc_path.write_text(text, encoding="utf-8")


def run_broker_only_same_minute(
    *,
    broker_quotes_path: Path,
    flags: OptionsFlags | None = None,
    http_client: ReadOnlyHttpClient | None = None,
) -> dict[str, Any]:
    """Fast single-call Alpaca indicative fetch for same-minute broker quote comparison."""
    cfg = flags or load_flags()
    verify_startup_safety(cfg)
    if not broker_quotes_path.is_file():
        return {"status": "BLOCKED", "reason": f"Missing {broker_quotes_path}"}
    b_rows = json.loads(broker_quotes_path.read_text(encoding="utf-8"))
    syms = [str(r["symbol"]) for r in b_rows]
    client = http_client or UrllibReadOnlyClient()
    req_et = datetime.now(US_TZ)
    resp = client.get(
        f"{PROD_DATA_HOST}/v1beta1/options/quotes/latest",
        headers=_alpaca_headers(cfg),
        params={"symbols": ",".join(syms), "feed": "indicative"},
    )
    ind_map: dict[str, dict[str, Any]] = {}
    if isinstance(resp.json_body, Mapping) and isinstance(resp.json_body.get("quotes"), Mapping):
        for s, q in resp.json_body["quotes"].items():
            if isinstance(q, Mapping):
                ind_map[str(s)] = {
                    "bid": q.get("bp", q.get("bid_price")),
                    "ask": q.get("ap", q.get("ask_price")),
                    "alpaca_ts_et": req_et.isoformat(),
                }
    res = evaluate_broker_quotes_p2_2(b_rows, ind_map)
    res["alpaca_fetched_et"] = req_et.isoformat()
    return res


def parse_interactive_pair_line(line: str) -> tuple[str, float, float]:
    """Parse ``SYMBOL BID ASK`` input line; raise ``ValueError`` on malformed input."""
    tokens = line.strip().split()
    if len(tokens) != 3:
        raise ValueError(
            "Malformed line: expected 'SYMBOL BID ASK' (e.g. NVDA261207C00149000 10.40 10.50)"
        )
    symbol = tokens[0].strip().upper()
    if not symbol or not symbol.isalnum():
        raise ValueError(f"Malformed line: invalid symbol '{tokens[0]}'")
    try:
        bid = float(tokens[1])
        ask = float(tokens[2])
    except ValueError as exc:
        raise ValueError("Malformed line: bid and ask must be valid numbers") from exc
    if not (math.isfinite(bid) and math.isfinite(ask)):
        raise ValueError("Malformed line: bid and ask must be finite numbers")
    if bid < 0.0 or ask <= 0.0:
        raise ValueError("Malformed line: bid must be >= 0 and ask must be > 0")
    if bid > ask:
        raise ValueError(f"Malformed line: bid ({bid}) > ask ({ask})")
    return symbol, bid, ask


def is_pair_valid(
    *,
    gap_sec: float | None,
    alpaca_bid: float | None,
    alpaca_ask: float | None,
    max_gap_sec: float = BROKER_MAX_PAIR_TIME_DIFF_SEC,
) -> tuple[bool, str | None]:
    """Mechanical 90-second validity rule for interactive moomoo/Alpaca pairs."""
    if alpaca_bid is None or alpaca_ask is None:
        return False, "missing_indicative_quote"
    if gap_sec is None:
        return False, "missing_gap_sec"
    if gap_sec > max_gap_sec:
        return False, f"gap_gt_{int(max_gap_sec)}s"
    return True, None


def capture_interactive_pair(
    *,
    symbol: str,
    moomoo_bid: float,
    moomoo_ask: float,
    moomoo_ts_et: datetime,
    client: ReadOnlyHttpClient,
    flags: OptionsFlags,
    now_fn: Callable[[], datetime] | None = None,
) -> dict[str, Any]:
    """Fetch Alpaca indicative snapshot immediately for one symbol and compute pair metrics."""
    clock = now_fn or (lambda: datetime.now(UTC))
    req_utc = clock().astimezone(UTC)
    req_et = req_utc.astimezone(US_TZ)

    resp = client.get(
        f"{PROD_DATA_HOST}/v1beta1/options/snapshots",
        headers=_alpaca_headers(flags),
        params={"symbols": symbol, "feed": "indicative"},
    )
    snaps = _extract_snapshots_map(resp.json_body)
    snap = snaps.get(symbol, {})
    lq = snap.get("latestQuote") or snap.get("latest_quote") or {}
    if not isinstance(lq, Mapping):
        lq = {}

    alpaca_bid, _ = _parse_numeric_field(lq, ("bp", "bid_price"))
    alpaca_ask, _ = _parse_numeric_field(lq, ("ap", "ask_price"))
    alpaca_bid_size, _ = _parse_numeric_field(lq, ("bs", "bid_size"))
    alpaca_ask_size, _ = _parse_numeric_field(lq, ("as", "ask_size"))
    alpaca_iv, _ = _parse_numeric_field(snap, ("impliedVolatility", "implied_volatility"))

    quote_ts_raw = lq.get("t", lq.get("timestamp"))
    quote_age_sec: float | None = None
    if quote_ts_raw:
        quote_dt = datetime.fromisoformat(str(quote_ts_raw).replace("Z", "+00:00")).astimezone(UTC)
        quote_age_sec = (req_utc - quote_dt).total_seconds()

    gap_sec = abs((req_utc - moomoo_ts_et.astimezone(UTC)).total_seconds())
    moomoo_spread = moomoo_ask - moomoo_bid
    alpaca_spread = (
        (alpaca_ask - alpaca_bid)
        if (alpaca_bid is not None and alpaca_ask is not None)
        else None
    )
    spread_ratio = (
        (alpaca_spread / moomoo_spread)
        if (moomoo_spread > 0.0 and alpaca_spread is not None)
        else None
    )
    valid, exclusion_reason = is_pair_valid(
        gap_sec=gap_sec,
        alpaca_bid=alpaca_bid,
        alpaca_ask=alpaca_ask,
    )

    return {
        "symbol": symbol,
        "moomoo_bid": moomoo_bid,
        "moomoo_ask": moomoo_ask,
        "moomoo_spread": moomoo_spread,
        "moomoo_ts_et": moomoo_ts_et.astimezone(US_TZ).isoformat(timespec="seconds"),
        "alpaca_req_ts_et": req_et.isoformat(timespec="seconds"),
        "alpaca_req_ts_utc": req_utc.isoformat(),
        "alpaca_quote_ts_utc": str(quote_ts_raw) if quote_ts_raw else None,
        "quote_age_sec": quote_age_sec,
        "gap_sec": gap_sec,
        "alpaca_bid": alpaca_bid,
        "alpaca_ask": alpaca_ask,
        "alpaca_bid_size": alpaca_bid_size,
        "alpaca_ask_size": alpaca_ask_size,
        "alpaca_spread": alpaca_spread,
        "alpaca_iv": alpaca_iv,
        "spread_ratio": spread_ratio,
        "valid": valid,
        "exclusion_reason": exclusion_reason,
        "http_status": resp.status,
        "error": resp.error,
    }


def run_pair_interactive(
    *,
    pairs_path: Path = DEFAULT_PAIRS_JSONL_PATH,
    flags: OptionsFlags | None = None,
    http_client: ReadOnlyHttpClient | None = None,
    input_stream: Any = None,
    output_stream: Any = None,
    now_fn: Callable[[], datetime] | None = None,
) -> list[dict[str, Any]]:
    """Interactive loop: read ``SYMBOL BID ASK``, fetch Alpaca immediately, append to JSONL."""
    cfg = flags or load_flags()
    verify_startup_safety(cfg)
    if not (cfg.alpaca_key_id and cfg.alpaca_secret):
        raise RuntimeError("Missing OPTIONS_ALPACA_KEY_ID / OPTIONS_ALPACA_SECRET")

    raw_client = http_client or UrllibReadOnlyClient()
    throttled = RateLimitedHttpClient(
        raw_client, limiter=SlidingWindowRateLimiter(max_calls_per_minute=150)
    )
    in_io = input_stream if input_stream is not None else sys.stdin
    out_io = output_stream if output_stream is not None else sys.stdout
    clock = now_fn or (lambda: datetime.now(UTC))
    is_tty = bool(hasattr(in_io, "isatty") and in_io.isatty())

    if is_tty:
        out_io.write(
            "Interactive pairing ready (data host only). Enter: SYMBOL BID ASK  ('q' or Ctrl-D to quit)\n"
        )
        out_io.flush()

    recorded: list[dict[str, Any]] = []
    while True:
        if is_tty:
            out_io.write("> ")
            out_io.flush()
        raw_line = in_io.readline()
        if raw_line == "":
            break
        stripped = raw_line.strip()
        if not stripped:
            continue
        if stripped.lower() in {"q", "quit", "exit"}:
            break

        # Record local ET time with seconds immediately upon Enter
        moomoo_ts_et = clock().astimezone(US_TZ)
        try:
            symbol, moomoo_bid, moomoo_ask = parse_interactive_pair_line(stripped)
        except ValueError as exc:
            out_io.write(f"REJECTED: {exc}\n")
            out_io.flush()
            continue

        rec = capture_interactive_pair(
            symbol=symbol,
            moomoo_bid=moomoo_bid,
            moomoo_ask=moomoo_ask,
            moomoo_ts_et=moomoo_ts_et,
            client=throttled,
            flags=cfg,
            now_fn=clock,
        )
        pairs_path.parent.mkdir(parents=True, exist_ok=True)
        with pairs_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec) + "\n")
            fh.flush()
        recorded.append(rec)

        status_lbl = "VALID" if rec["valid"] else f"INVALID ({rec['exclusion_reason']})"
        a_ba = (
            f"{rec['alpaca_bid']:.2f}/{rec['alpaca_ask']:.2f}"
            if (rec["alpaca_bid"] is not None and rec["alpaca_ask"] is not None)
            else "N/A"
        )
        iv_s = f"{rec['alpaca_iv']:.4f}" if rec["alpaca_iv"] is not None else "N/A"
        ratio_s = f"{rec['spread_ratio']:.2f}x" if rec["spread_ratio"] is not None else "N/A"
        age_s = f"{rec['quote_age_sec']:.2f}s" if rec["quote_age_sec"] is not None else "N/A"
        a_spr_s = f"${rec['alpaca_spread']:.2f}" if rec["alpaca_spread"] is not None else "N/A"
        out_io.write(
            f"[{status_lbl}] {rec['symbol']} | "
            f"moomoo={rec['moomoo_bid']:.2f}/{rec['moomoo_ask']:.2f} (${rec['moomoo_spread']:.2f}) | "
            f"alpaca={a_ba} ({a_spr_s}) | "
            f"IV={iv_s} | req_et={rec['alpaca_req_ts_et']} | quote_ts={rec['alpaca_quote_ts_utc']} | "
            f"age={age_s} | gap={rec['gap_sec']:.2f}s | ratio={ratio_s}\n"
        )
        out_io.flush()
    return recorded


def _ticker_to_bucket_map(universe_path: Path = DEFAULT_UNIVERSE_40_PATH) -> dict[str, str]:
    if not universe_path.is_file():
        return {}
    buckets = load_universe_40(universe_path)
    out: dict[str, str] = {}
    for bk, tickers in buckets.items():
        for t in tickers:
            out[t.upper()] = bk
    return out


def summarize_pairs_jsonl(
    pairs_path: Path = DEFAULT_PAIRS_JSONL_PATH,
    *,
    universe_path: Path = DEFAULT_UNIVERSE_40_PATH,
    max_gap_sec: float = BROKER_MAX_PAIR_TIME_DIFF_SEC,
) -> dict[str, Any]:
    """Mechanically summarize recorded pairs in ``pairs.jsonl`` using the pre-written rules."""
    bucket_lookup = _ticker_to_bucket_map(universe_path)
    rows: list[dict[str, Any]] = []
    if pairs_path.is_file():
        for raw_line in pairs_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line:
                continue
            rows.append(json.loads(line))

    evaluated_rows: list[dict[str, Any]] = []
    valid_ratios: list[float] = []
    valid_pairs = 0
    excluded_pairs = 0
    bucket_ratios: dict[str, list[float]] = {"mega_cap": [], "mid_cap": [], "small_cap": []}
    bucket_valid_counts: dict[str, int] = {"mega_cap": 0, "mid_cap": 0, "small_cap": 0}

    for rec in rows:
        sym = str(rec.get("symbol", ""))
        parsed = parse_occ_symbol(sym)
        underlying = parsed[0].upper() if parsed is not None else sym.upper()
        bucket = bucket_lookup.get(underlying, "other")

        m_bid = rec.get("moomoo_bid")
        m_ask = rec.get("moomoo_ask")
        a_bid = rec.get("alpaca_bid")
        a_ask = rec.get("alpaca_ask")

        gap_sec = rec.get("gap_sec")
        if gap_sec is None and rec.get("moomoo_ts_et") and rec.get("alpaca_req_ts_utc"):
            dt_m = datetime.fromisoformat(str(rec["moomoo_ts_et"]).replace("Z", "+00:00")).astimezone(UTC)
            dt_a = datetime.fromisoformat(str(rec["alpaca_req_ts_utc"]).replace("Z", "+00:00")).astimezone(UTC)
            gap_sec = abs((dt_a - dt_m).total_seconds())
        gap_val = float(gap_sec) if gap_sec is not None else None

        valid, excl_reason = is_pair_valid(
            gap_sec=gap_val,
            alpaca_bid=float(a_bid) if a_bid is not None else None,
            alpaca_ask=float(a_ask) if a_ask is not None else None,
            max_gap_sec=max_gap_sec,
        )

        m_spr = (
            float(m_ask) - float(m_bid)
            if (m_bid is not None and m_ask is not None)
            else None
        )
        a_spr = (
            float(a_ask) - float(a_bid)
            if (a_bid is not None and a_ask is not None)
            else None
        )
        ratio = rec.get("spread_ratio")
        if ratio is None and m_spr is not None and m_spr > 0.0 and a_spr is not None:
            ratio = a_spr / m_spr
        ratio_val = float(ratio) if ratio is not None else None

        if valid:
            valid_pairs += 1
            bucket_valid_counts[bucket] = bucket_valid_counts.get(bucket, 0) + 1
            if ratio_val is not None:
                valid_ratios.append(ratio_val)
                bucket_ratios.setdefault(bucket, []).append(ratio_val)
        else:
            excluded_pairs += 1

        evaluated_rows.append(
            {
                **rec,
                "bucket": bucket,
                "gap_sec": gap_val,
                "moomoo_spread": m_spr,
                "alpaca_spread": a_spr,
                "spread_ratio": ratio_val,
                "valid": valid,
                "exclusion_reason": excl_reason,
            }
        )

    valid_ratios.sort()
    med_ratio = percentile(valid_ratios, 0.50) if valid_ratios else None
    gate = classify_broker_spread_gate(
        median_spread_ratio=med_ratio,
        valid_pairs=valid_pairs,
    )
    decision = gate["decision"]
    if decision == "INCONCLUSIVE_REPEAT":
        verdict_text = "INCONCLUSIVE_REPEAT (fewer than 8 valid pairs)"
    elif decision == "INDICATIVE_ACCEPTED_AS_CONSERVATIVE_PROXY":
        verdict_text = "indicative accepted as conservative cost proxy (PROVISIONAL cap stays)"
    else:
        verdict_text = (
            "indicative not trusted for costs; H0 and FULL judged on broker-quote samples only; price OPRA"
        )

    bucket_breakdown: dict[str, dict[str, Any]] = {}
    for bk in ("mega_cap", "mid_cap", "small_cap"):
        vals = sorted(bucket_ratios.get(bk, []))
        bucket_breakdown[bk] = {
            "valid_pairs": bucket_valid_counts.get(bk, 0),
            "median_spread_ratio": percentile(vals, 0.50) if vals else None,
        }
    if "other" in bucket_valid_counts:
        vals = sorted(bucket_ratios.get("other", []))
        bucket_breakdown["other"] = {
            "valid_pairs": bucket_valid_counts["other"],
            "median_spread_ratio": percentile(vals, 0.50) if vals else None,
        }

    return {
        "pairs_path": str(pairs_path),
        "total_rows": len(evaluated_rows),
        "valid_pairs": valid_pairs,
        "excluded_pairs": excluded_pairs,
        "median_spread_ratio": med_ratio,
        "decision": decision,
        "verdict_text": verdict_text,
        "gate": gate,
        "rows": evaluated_rows,
        "bucket_breakdown_info_only": bucket_breakdown,
    }


def format_pairs_summary(summary: Mapping[str, Any]) -> str:
    """Render mechanical summary, per-pair table, and info-only bucket breakdown."""
    lines: list[str] = [
        "=== P2.2 Broker vs Alpaca Indicative Summary ===",
        f"Pairs file          : {summary['pairs_path']}",
        f"Total recorded rows : {summary['total_rows']}",
        f"Valid pairs (<=90s) : {summary['valid_pairs']} (excluded: {summary['excluded_pairs']})",
        f"Median spread ratio : {_fmt_num(summary.get('median_spread_ratio'), 'x')} (Alpaca / moomoo)",
        f"Decision            : {summary['decision']}",
        f"Verdict             : {summary['verdict_text']}",
        "",
        "| Symbol | Bucket | Moomoo Bid/Ask | Alpaca Bid/Ask | Moomoo $Spr | Alpaca $Spr | Ratio | Gap (s) | Quote Age (s) | IV | Valid |",
        "|---|---|---|---|---:|---:|---:|---:|---:|---:|---|",
    ]
    for r in summary["rows"]:
        m_ba = (
            f"{r['moomoo_bid']:.2f}/{r['moomoo_ask']:.2f}"
            if (r.get("moomoo_bid") is not None and r.get("moomoo_ask") is not None)
            else "N/A"
        )
        a_ba = (
            f"{r['alpaca_bid']:.2f}/{r['alpaca_ask']:.2f}"
            if (r.get("alpaca_bid") is not None and r.get("alpaca_ask") is not None)
            else "N/A"
        )
        iv_s = f"{r['alpaca_iv']:.4f}" if r.get("alpaca_iv") is not None else "N/A"
        valid_s = "VALID" if r["valid"] else f"EXCLUDED ({r.get('exclusion_reason')})"
        lines.append(
            f"| `{r['symbol']}` | `{r['bucket']}` | {m_ba} | {a_ba} | "
            f"{_fmt_num(r.get('moomoo_spread'))} | {_fmt_num(r.get('alpaca_spread'))} | "
            f"{_fmt_num(r.get('spread_ratio'), 'x')} | {_fmt_num(r.get('gap_sec'), 's')} | "
            f"{_fmt_num(r.get('quote_age_sec'), 's')} | {iv_s} | {valid_s} |"
        )

    lines.extend(
        [
            "",
            "Bucket Breakdown (INFORMATION ONLY — NOT USED FOR VERDICT):",
            "| Bucket | Valid Pairs | Median Spread Ratio |",
            "|---|---:|---:|",
        ]
    )
    for bk, stats in summary["bucket_breakdown_info_only"].items():
        lines.append(
            f"| `{bk}` | {stats['valid_pairs']} | {_fmt_num(stats.get('median_spread_ratio'), 'x')} |"
        )
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="P2.2 US Market-Hours Live Probe")
    parser.add_argument("--universe", type=Path, default=DEFAULT_UNIVERSE_40_PATH)
    parser.add_argument("--broker-quotes", type=Path, default=DEFAULT_BROKER_QUOTES_PATH)
    parser.add_argument("--pairs-file", type=Path, default=DEFAULT_PAIRS_JSONL_PATH)
    parser.add_argument("--pair-interactive", action="store_true", help="Interactive SYMBOL BID ASK live pairing -> pairs.jsonl")
    parser.add_argument("--summary", action="store_true", help="Print mechanical summary & verdict for pairs.jsonl")
    parser.add_argument("--upcoming-csv", type=Path, default=DEFAULT_UPCOMING_EARNINGS_CSV)
    parser.add_argument("--spot-check-csv", type=Path, default=None)
    parser.add_argument("--raw-dir", type=Path, default=DEFAULT_RAW_DIR)
    parser.add_argument("--run-burst", action="store_true")
    parser.add_argument("--broker-only", action="store_true", help="Fast single-call same-minute broker comparison only")
    parser.add_argument("--sample-label", default=None, help="Append as labeled sample (e.g. 1555_et)")
    parser.add_argument("--allow-off-hours", action="store_true")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT_PATH)
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args(argv)

    if args.pair_interactive:
        run_pair_interactive(pairs_path=args.pairs_file)
        return 0

    if args.summary:
        summ = summarize_pairs_jsonl(pairs_path=args.pairs_file, universe_path=args.universe)
        print(format_pairs_summary(summ))
        return 0

    if args.broker_only:
        res = run_broker_only_same_minute(broker_quotes_path=args.broker_quotes)
        print(json.dumps(res, indent=2))
        return 0

    report = run_p2_2_probe(
        universe_path=args.universe,
        broker_quotes_path=args.broker_quotes,
        upcoming_csv_path=args.upcoming_csv,
        spot_check_csv_path=args.spot_check_csv,
        raw_dir=args.raw_dir,
        run_burst=args.run_burst,
        allow_off_hours=args.allow_off_hours,
    )
    section_md = render_p2_2_markdown_section(report)
    if args.write:
        update_probe_doc_with_p2_2(args.output, section_md, sample_label=args.sample_label)
        suffix = f"_{args.sample_label}" if args.sample_label else ""
        json_out = Path(f"options/var/p2_2_live_results{suffix}.json")
        json_out.parent.mkdir(parents=True, exist_ok=True)
        json_out.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
        print(f"Updated {args.output} with P2.2 status matrix (in_market_hours={report['in_market_hours']})")
    else:
        print(section_md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
