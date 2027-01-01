"""
Fundamentals-Lite (LOG-ONLY) Snapshot Engine
============================================
Fetches and computes strictly point-in-time fundamental snapshots for breakout
candidates using Yahoo Finance statements (`quarterly_income_stmt`) and
`earnings_dates` / `calendar` endpoints ONLY (ZERO `ticker.info` calls).

Design guarantees:
  - Controlled by `FUNDAMENTALS_LITE_ENABLED` (default False). When disabled:
    zero network calls, zero behaviour change.
  - Telegram display controlled separately by `FUNDAMENTALS_LITE_TELEGRAM` (default False).
  - Never fabricates missing values (always None + explicit reason_codes).
  - Reuses the repo's in-memory TTL cache approach (like `confluence._EARNINGS_CACHE`)
    and `run_logger.log_yf_call()` telemetry.
  - Bounded concurrency, per-scan refresh cap, per-symbol timeout, and fail-safe
    exception isolation so a provider failure NEVER delays or stops a scan.
"""

from __future__ import annotations

import concurrent.futures
import copy
import datetime as dt
import logging
import math
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd
import yaml

from breakout_scanner.confluence import is_non_equity_symbol

logger = logging.getLogger("fundamentals_lite")

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent.parent / "config" / "fundamentals_lite.yaml"

_DEFAULT_CONFIG: Dict[str, Any] = {
    "enabled": False,
    "telegram_enabled": False,
    "cache_ttl_hours": 24.0,
    "failed_cache_ttl_minutes": 15.0,
    "max_refresh_per_scan": 10,
    "max_concurrency": 4,
    "fetch_timeout_seconds": 8.0,
    "earnings_dates_limit": 12,
    "yoy_min_days": 330,
    "yoy_max_days": 400,
    "revenue_row_candidates": ["Total Revenue", "Operating Revenue"],
    "markets": {
        "US": {
            "fetch_revenue": True,
            "eps_verified": True,
            "group_a": {
                "min_eps_yoy_pct": 20.0,
                "require_accelerating": True,
                "min_revenue_yoy_pct": 10.0,
            },
        },
        "NSE": {
            "fetch_revenue": False,
            "eps_verified": False,
            "group_a": {
                "min_eps_yoy_pct": 20.0,
                "require_accelerating": True,
                "min_revenue_yoy_pct": None,
            },
        },
    },
    "analysis": {
        "historical_min_per_group": 30,
        "forward_min_total_closed": 60,
        "forward_min_per_group": 20,
        "bootstrap_resamples": 10000,
        "bootstrap_seed": 42,
        "confidence_level": 0.95,
    },
}

# Thread-safe in-memory TTL cache (matching confluence._EARNINGS_CACHE pattern)
_CACHE_LOCK = threading.Lock()
_FUNDAMENTALS_CACHE: Dict[str, Dict[str, Any]] = {}


def clear_fundamentals_cache() -> None:
    """Clears the in-memory fundamentals TTL cache (useful in tests)."""
    with _CACHE_LOCK:
        _FUNDAMENTALS_CACHE.clear()


def _parse_bool_env(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or str(raw).strip() == "":
        return default
    return str(raw).strip().lower() in ("1", "true", "yes", "on")


def load_fundamentals_config(config_path: Optional[str] = None) -> Dict[str, Any]:
    """Loads fundamentals_lite YAML config merged over safe defaults."""
    cfg = copy.deepcopy(_DEFAULT_CONFIG)
    path = Path(config_path) if config_path else DEFAULT_CONFIG_PATH
    if path.is_file():
        try:
            raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            section = raw.get("fundamentals_lite", raw) if isinstance(raw, dict) else {}
            if isinstance(section, dict):
                for k, v in section.items():
                    if isinstance(v, dict) and isinstance(cfg.get(k), dict):
                        merged = copy.deepcopy(cfg[k])
                        merged.update(v)
                        cfg[k] = merged
                    else:
                        cfg[k] = v
        except Exception as exc:
            logger.warning(f"[fundamentals_lite] Failed reading {path}: {exc}; using defaults.")
    return cfg


def is_fundamentals_lite_enabled(cfg: Optional[Dict[str, Any]] = None) -> bool:
    """Master kill-flag (default False). Env `FUNDAMENTALS_LITE_ENABLED` overrides YAML."""
    base = False
    if cfg and isinstance(cfg, dict):
        fl = cfg.get("fundamentals_lite", cfg)
        if isinstance(fl, dict):
            base = bool(fl.get("enabled", False))
    return _parse_bool_env("FUNDAMENTALS_LITE_ENABLED", base)


def is_fundamentals_lite_telegram_enabled(cfg: Optional[Dict[str, Any]] = None) -> bool:
    """Telegram one-liner flag (default False). Requires FUNDAMENTALS_LITE_ENABLED or explicit flag."""
    base = False
    if cfg and isinstance(cfg, dict):
        fl = cfg.get("fundamentals_lite", cfg)
        if isinstance(fl, dict):
            base = bool(fl.get("telegram_enabled", False))
    return _parse_bool_env("FUNDAMENTALS_LITE_TELEGRAM", base)


def infer_market(symbol: str, explicit_market: Optional[str] = None) -> str:
    if explicit_market:
        m = explicit_market.strip().upper()
        if m in ("US", "NSE"):
            return m
    sym = (symbol or "").strip().upper()
    if sym.endswith(".NS") or sym.endswith(".BO"):
        return "NSE"
    return "US"


def _to_utc_datetime(val: Any) -> Optional[dt.datetime]:
    if val is None:
        return None
    if isinstance(val, pd.Timestamp):
        if pd.isna(val):
            return None
        if val.tzinfo is None:
            return val.to_pydatetime().replace(tzinfo=dt.timezone.utc)
        return val.tz_convert("UTC").to_pydatetime()
    if isinstance(val, dt.datetime):
        if val.tzinfo is None:
            return val.replace(tzinfo=dt.timezone.utc)
        return val.astimezone(dt.timezone.utc)
    if isinstance(val, dt.date):
        return dt.datetime(val.year, val.month, val.day, tzinfo=dt.timezone.utc)
    if isinstance(val, str):
        try:
            parsed = pd.Timestamp(val)
            if pd.isna(parsed):
                return None
            if parsed.tzinfo is None:
                return parsed.to_pydatetime().replace(tzinfo=dt.timezone.utc)
            return parsed.tz_convert("UTC").to_pydatetime()
        except Exception:
            return None
    return None


def _to_date(val: Any) -> Optional[dt.date]:
    if val is None:
        return None
    if isinstance(val, pd.Timestamp):
        return None if pd.isna(val) else val.date()
    if isinstance(val, dt.datetime):
        return val.date()
    if isinstance(val, dt.date):
        return val
    if isinstance(val, str):
        try:
            return dt.date.fromisoformat(val[:10])
        except ValueError:
            return None
    return None


def _safe_float(val: Any) -> Optional[float]:
    if val is None:
        return None
    try:
        if pd.isna(val):
            return None
    except Exception:
        pass
    try:
        fv = float(val)
        if math.isnan(fv) or math.isinf(fv):
            return None
        return fv
    except (TypeError, ValueError):
        return None


def _extract_statement_series(
    df: Optional[pd.DataFrame],
    row_candidates: Sequence[str],
) -> Tuple[Optional[str], List[Tuple[dt.date, float]]]:
    """Extracts sorted-descending [(period_end_date, value)] for first matching row."""
    if df is None or not isinstance(df, pd.DataFrame) or df.empty:
        return None, []
    idx_map = {str(i).strip(): i for i in df.index}
    for name in row_candidates:
        if name not in idx_map:
            continue
        series = df.loc[idx_map[name]]
        if isinstance(series, pd.DataFrame):
            series = series.iloc[0]
        pts: List[Tuple[dt.date, float]] = []
        for col, raw_v in series.items():
            fv = _safe_float(raw_v)
            cd = _to_date(col)
            if fv is not None and cd is not None:
                pts.append((cd, fv))
        pts.sort(key=lambda x: x[0], reverse=True)
        dedup: List[Tuple[dt.date, float]] = []
        seen = set()
        for d, v in pts:
            if d not in seen:
                seen.add(d)
                dedup.append((d, v))
        if dedup:
            return name, dedup
    return None, []


def _find_yoy_partner(
    points_desc: List[Tuple[dt.date, float]],
    idx: int,
    min_days: int,
    max_days: int,
) -> Optional[Tuple[dt.date, float]]:
    if idx < 0 or idx >= len(points_desc):
        return None
    cur_d = points_desc[idx][0]
    best: Optional[Tuple[int, dt.date, float]] = None
    for d, v in points_desc[idx + 1 :]:
        delta = (cur_d - d).days
        if min_days <= delta <= max_days:
            err = abs(delta - 365)
            if best is None or err < best[0]:
                best = (err, d, v)
    return (best[1], best[2]) if best is not None else None


def _compute_yoy_pct(
    latest_val: float,
    base_val: float,
    reason_codes: List[str],
    non_positive_reason: str = "BASE_NON_POSITIVE",
) -> Optional[float]:
    if base_val <= 0.0:
        if non_positive_reason not in reason_codes:
            reason_codes.append(non_positive_reason)
        return None
    return round(((latest_val - base_val) / base_val) * 100.0, 2)


def _extract_calendar_next_date(cal: Any, ref_date: dt.date) -> Optional[dt.date]:
    if cal is None:
        return None
    dates = None
    if isinstance(cal, dict):
        dates = cal.get("Earnings Date") or cal.get("Earnings date")
    elif isinstance(cal, pd.DataFrame):
        if "Earnings Date" in cal.columns:
            dates = cal["Earnings Date"].tolist()
        elif "Earnings Date" in cal.index:
            dates = cal.loc["Earnings Date"].tolist()
    elif hasattr(cal, "get"):
        dates = cal.get("Earnings Date")

    if dates is None:
        return None
    if not isinstance(dates, (list, tuple, pd.Series, np.ndarray)):
        dates = [dates]
    parsed = [d for d in (_to_date(x) for x in dates) if d is not None]
    future = sorted(d for d in parsed if d >= ref_date)
    return future[0] if future else None


def _empty_unavailable_snapshot(
    symbol: str,
    market: str,
    as_of_utc: dt.datetime,
    reason_codes: List[str],
    eps_verified: bool,
    data_source: str = "yfinance",
) -> Dict[str, Any]:
    return {
        "symbol": symbol,
        "market": market,
        "revenue_yoy_pct": None,
        "eps_yoy_pct": None,
        "prior_q_eps_yoy_pct": None,
        "growth_accelerating": None,
        "eps_estimate": None,
        "eps_surprise_pct": None,
        "prior_q_eps_estimate": None,
        "prior_q_eps_surprise_pct": None,
        "latest_quarter_period_end": None,
        "latest_eps_announcement_utc": None,
        "next_earnings_date": None,
        "days_to_next_earnings": None,
        "last_earnings_date": None,
        "days_since_last_earnings": None,
        "announcement_date_known": False,
        "pit_verified": False,
        "eps_verified": eps_verified,
        "data_source": data_source,
        "retrieved_at": as_of_utc.isoformat(),
        "status": "UNAVAILABLE",
        "reason_codes": list(dict.fromkeys(reason_codes)),
    }


def build_fundamentals_snapshot(
    symbol: str,
    market: Optional[str] = None,
    income_stmt_df: Optional[pd.DataFrame] = None,
    earnings_dates_df: Optional[pd.DataFrame] = None,
    calendar_obj: Optional[Any] = None,
    as_of_utc: Optional[dt.datetime] = None,
    cfg: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Pure, deterministic, strictly point-in-time snapshot builder.
    Any quarter with announcement_time > as_of_utc is strictly excluded (no lookahead).
    """
    eff_cfg = cfg or load_fundamentals_config()
    mkt = infer_market(symbol, market)
    mkt_cfg = (eff_cfg.get("markets") or {}).get(mkt, {})
    fetch_revenue = bool(mkt_cfg.get("fetch_revenue", mkt == "US"))
    eps_verified = bool(mkt_cfg.get("eps_verified", mkt == "US"))
    yoy_min = int(eff_cfg.get("yoy_min_days", 330))
    yoy_max = int(eff_cfg.get("yoy_max_days", 400))
    rev_rows = tuple(eff_cfg.get("revenue_row_candidates", ["Total Revenue", "Operating Revenue"]))

    now_utc = as_of_utc or dt.datetime.now(dt.timezone.utc)
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=dt.timezone.utc)
    ref_date = now_utc.date()

    reason_codes: List[str] = []
    if not eps_verified:
        reason_codes.append("NSE_EPS_UNVERIFIED_MIXED_BASIS")

    # --- 1) Parse earnings_dates strictly point-in-time (announcement_ts <= now_utc) ---
    reported_rows: List[Dict[str, Any]] = []
    future_earn_dates: List[dt.date] = []
    past_earn_dates: List[dt.date] = []

    if earnings_dates_df is not None and isinstance(earnings_dates_df, pd.DataFrame) and not earnings_dates_df.empty:
        has_rep = "Reported EPS" in earnings_dates_df.columns
        has_est = "EPS Estimate" in earnings_dates_df.columns
        has_surp = "Surprise(%)" in earnings_dates_df.columns

        for idx_ts, row in earnings_dates_df.iterrows():
            ann_utc = _to_utc_datetime(idx_ts)
            if ann_utc is None:
                continue
            ann_date = ann_utc.date()
            rep_eps = _safe_float(row.get("Reported EPS")) if has_rep else None
            est_eps = _safe_float(row.get("EPS Estimate")) if has_est else None
            surp_pct = _safe_float(row.get("Surprise(%)")) if has_surp else None

            # Strict NO-LOOKAHEAD rule: never treat a quarter announced AFTER now_utc as reported
            if ann_utc > now_utc:
                future_earn_dates.append(ann_date)
                continue

            past_earn_dates.append(ann_date)
            if rep_eps is not None:
                reported_rows.append(
                    {
                        "ann_utc": ann_utc,
                        "ann_date": ann_date,
                        "reported_eps": rep_eps,
                        "eps_estimate": est_eps,
                        "eps_surprise_pct": surp_pct,
                    }
                )
    else:
        reason_codes.append("EARNINGS_DATES_UNAVAILABLE")

    # Sort descending by announcement timestamp and deduplicate by announcement date
    reported_rows.sort(key=lambda r: r["ann_utc"], reverse=True)
    dedup_reported: List[Dict[str, Any]] = []
    seen_ann_dates = set()
    for r in reported_rows:
        if r["ann_date"] not in seen_ann_dates:
            seen_ann_dates.add(r["ann_date"])
            dedup_reported.append(r)

    eps_yoy_pct: Optional[float] = None
    prior_q_eps_yoy_pct: Optional[float] = None
    growth_accelerating: Optional[bool] = None
    eps_estimate: Optional[float] = None
    eps_surprise_pct: Optional[float] = None
    prior_q_eps_estimate: Optional[float] = None
    prior_q_eps_surprise_pct: Optional[float] = None
    latest_eps_ann_utc: Optional[dt.datetime] = None

    eps_pts_desc: List[Tuple[dt.date, float]] = [
        (r["ann_date"], r["reported_eps"]) for r in dedup_reported
    ]

    if dedup_reported:
        latest_r = dedup_reported[0]
        latest_eps_ann_utc = latest_r["ann_utc"]
        eps_estimate = latest_r["eps_estimate"]
        eps_surprise_pct = latest_r["eps_surprise_pct"]

        partner_latest = _find_yoy_partner(eps_pts_desc, 0, yoy_min, yoy_max)
        if partner_latest is not None:
            eps_yoy_pct = _compute_yoy_pct(
                latest_r["reported_eps"], partner_latest[1], reason_codes, "BASE_NON_POSITIVE"
            )
        else:
            reason_codes.append("MISSING_EPS_YOY_BASE_QUARTER")

        if len(dedup_reported) >= 2:
            prior_r = dedup_reported[1]
            prior_q_eps_estimate = prior_r["eps_estimate"]
            prior_q_eps_surprise_pct = prior_r["eps_surprise_pct"]
            partner_prior = _find_yoy_partner(eps_pts_desc, 1, yoy_min, yoy_max)
            if partner_prior is not None:
                prior_q_eps_yoy_pct = _compute_yoy_pct(
                    prior_r["reported_eps"], partner_prior[1], reason_codes, "BASE_NON_POSITIVE"
                )
            else:
                reason_codes.append("MISSING_PRIOR_Q_EPS_YOY_BASE_QUARTER")
        else:
            reason_codes.append("INSUFFICIENT_EPS_QUARTERS")
    else:
        reason_codes.append("NO_REPORTED_EPS")

    if eps_yoy_pct is not None and prior_q_eps_yoy_pct is not None:
        growth_accelerating = bool(eps_yoy_pct > prior_q_eps_yoy_pct)

    # --- 2) Earnings calendar dates ---
    next_earn_date: Optional[dt.date] = min(future_earn_dates) if future_earn_dates else None
    if next_earn_date is None and calendar_obj is not None:
        next_earn_date = _extract_calendar_next_date(calendar_obj, ref_date)

    last_earn_date: Optional[dt.date] = max(past_earn_dates) if past_earn_dates else None
    days_to_next: Optional[int] = (next_earn_date - ref_date).days if next_earn_date else None
    days_since_last: Optional[int] = (ref_date - last_earn_date).days if last_earn_date else None

    announcement_date_known = latest_eps_ann_utc is not None
    pit_verified = announcement_date_known
    if not announcement_date_known:
        reason_codes.append("ANNOUNCEMENT_DATE_UNKNOWN")

    # --- 3) Latest-quarter Operating/Total Revenue YoY (US only per Amendment 1 & 5) ---
    revenue_yoy_pct: Optional[float] = None
    latest_quarter_period_end: Optional[dt.date] = None
    rev_row_used: Optional[str] = None

    if fetch_revenue:
        rev_row_used, rev_pts = _extract_statement_series(income_stmt_df, rev_rows)
        if rev_pts:
            # PIT filter for statement columns:
            # If we know the latest announcement timestamp <= now_utc, only allow period_end <= ann_date.
            # Otherwise only allow period_end strictly before ref_date and mark pit_verified=False.
            if latest_eps_ann_utc is not None:
                pit_rev_pts = [(d, v) for (d, v) in rev_pts if d <= latest_eps_ann_utc.date()]
            else:
                pit_rev_pts = [(d, v) for (d, v) in rev_pts if d < ref_date]
                pit_verified = False

            if pit_rev_pts:
                latest_quarter_period_end = pit_rev_pts[0][0]
                rev_partner = _find_yoy_partner(pit_rev_pts, 0, yoy_min, yoy_max)
                if rev_partner is not None:
                    revenue_yoy_pct = _compute_yoy_pct(
                        pit_rev_pts[0][1], rev_partner[1], reason_codes, "REV_BASE_NON_POSITIVE"
                    )
                else:
                    reason_codes.append("MISSING_REVENUE_YOY_BASE_QUARTER")
            else:
                reason_codes.append("NO_PIT_REVENUE_QUARTER")
        else:
            reason_codes.append("REVENUE_STATEMENT_UNAVAILABLE")

    # --- 4) Status classification ---
    if fetch_revenue:
        core_ok = (
            eps_yoy_pct is not None
            and prior_q_eps_yoy_pct is not None
            and growth_accelerating is not None
            and revenue_yoy_pct is not None
        )
        data_source = "yfinance:earnings_dates+quarterly_income_stmt"
    else:
        core_ok = (
            eps_yoy_pct is not None
            and prior_q_eps_yoy_pct is not None
            and growth_accelerating is not None
        )
        data_source = "yfinance:earnings_dates"

    any_useful = any(
        x is not None
        for x in (
            revenue_yoy_pct,
            eps_yoy_pct,
            prior_q_eps_yoy_pct,
            next_earn_date,
            last_earn_date,
        )
    )

    if core_ok:
        status = "OK"
    elif any_useful:
        status = "PARTIAL"
    else:
        status = "UNAVAILABLE"

    return {
        "symbol": symbol,
        "market": mkt,
        "revenue_yoy_pct": revenue_yoy_pct,
        "eps_yoy_pct": eps_yoy_pct,
        "prior_q_eps_yoy_pct": prior_q_eps_yoy_pct,
        "growth_accelerating": growth_accelerating,
        "eps_estimate": round(eps_estimate, 4) if eps_estimate is not None else None,
        "eps_surprise_pct": round(eps_surprise_pct, 2) if eps_surprise_pct is not None else None,
        "prior_q_eps_estimate": round(prior_q_eps_estimate, 4) if prior_q_eps_estimate is not None else None,
        "prior_q_eps_surprise_pct": (
            round(prior_q_eps_surprise_pct, 2) if prior_q_eps_surprise_pct is not None else None
        ),
        "latest_quarter_period_end": latest_quarter_period_end.isoformat() if latest_quarter_period_end else None,
        "latest_eps_announcement_utc": latest_eps_ann_utc.isoformat() if latest_eps_ann_utc else None,
        "next_earnings_date": next_earn_date.isoformat() if next_earn_date else None,
        "days_to_next_earnings": days_to_next,
        "last_earnings_date": last_earn_date.isoformat() if last_earn_date else None,
        "days_since_last_earnings": days_since_last,
        "announcement_date_known": announcement_date_known,
        "pit_verified": pit_verified,
        "eps_verified": eps_verified,
        "data_source": data_source,
        "retrieved_at": now_utc.isoformat(),
        "status": status,
        "reason_codes": list(dict.fromkeys(reason_codes)),
    }


def _recompute_relative_days(snapshot: Dict[str, Any], as_of_utc: dt.datetime) -> Dict[str, Any]:
    """Recalculates days_to_next_earnings / days_since_last_earnings dynamically on cache hits."""
    out = copy.deepcopy(snapshot)
    ref_date = as_of_utc.date()
    nd = _to_date(out.get("next_earnings_date"))
    ld = _to_date(out.get("last_earnings_date"))
    out["days_to_next_earnings"] = (nd - ref_date).days if nd is not None else None
    out["days_since_last_earnings"] = (ref_date - ld).days if ld is not None else None
    return out


def _log_yf_telemetry(
    symbol: str,
    interval: str,
    latency_ms: float,
    outcome: str,
    rows_returned: int = 0,
    error_class: Optional[str] = None,
    error_message: Optional[str] = None,
    scan_id: Optional[str] = None,
) -> None:
    try:
        from breakout_scanner.run_logger import log_yf_call

        log_yf_call(
            symbol=symbol,
            interval=interval,
            period="",
            attempt=1,
            latency_ms=latency_ms,
            outcome=outcome,
            rows_returned=rows_returned,
            error_class=error_class,
            error_message=error_message,
            scan_id=scan_id,
        )
    except Exception:
        pass


def fetch_symbol_raw_yfinance(
    symbol: str,
    market: str,
    cfg: Dict[str, Any],
    scan_id: Optional[str] = None,
) -> Tuple[Optional[pd.DataFrame], Optional[pd.DataFrame], Optional[Any], List[str]]:
    """
    Fetches raw yfinance data using ONLY statements / earnings_dates / calendar
    (NEVER ticker.info). Logs each call through `run_logger.log_yf_call`.
    """
    import yfinance as yf

    mkt_cfg = (cfg.get("markets") or {}).get(market, {})
    fetch_revenue = bool(mkt_cfg.get("fetch_revenue", market == "US"))
    ed_limit = int(cfg.get("earnings_dates_limit", 12))

    stmt_df = None
    ed_df = None
    cal_obj = None
    errors: List[str] = []

    ticker = yf.Ticker(symbol)

    # 1) earnings_dates
    t0 = time.perf_counter()
    try:
        ed_df = ticker.get_earnings_dates(limit=ed_limit)
        lat_ms = (time.perf_counter() - t0) * 1000.0
        rows = len(ed_df) if (ed_df is not None and hasattr(ed_df, "__len__")) else 0
        _log_yf_telemetry(symbol, "earnings_dates", lat_ms, "OK" if rows > 0 else "EMPTY", rows, scan_id=scan_id)
    except Exception as exc:
        lat_ms = (time.perf_counter() - t0) * 1000.0
        errors.append(f"EARNINGS_DATES_ERROR:{type(exc).__name__}")
        _log_yf_telemetry(
            symbol, "earnings_dates", lat_ms, "ERROR", 0, type(exc).__name__, str(exc), scan_id=scan_id
        )

    # 2) quarterly_income_stmt (US only per policy)
    if fetch_revenue:
        t0 = time.perf_counter()
        try:
            stmt_df = ticker.quarterly_income_stmt
            lat_ms = (time.perf_counter() - t0) * 1000.0
            rows = len(stmt_df.columns) if (stmt_df is not None and not stmt_df.empty) else 0
            _log_yf_telemetry(
                symbol, "quarterly_income_stmt", lat_ms, "OK" if rows > 0 else "EMPTY", rows, scan_id=scan_id
            )
        except Exception as exc:
            lat_ms = (time.perf_counter() - t0) * 1000.0
            errors.append(f"STATEMENT_ERROR:{type(exc).__name__}")
            _log_yf_telemetry(
                symbol, "quarterly_income_stmt", lat_ms, "ERROR", 0, type(exc).__name__, str(exc), scan_id=scan_id
            )

    # 3) calendar fallback only if earnings_dates didn't yield a future date
    has_future = False
    if ed_df is not None and not ed_df.empty:
        now_utc = dt.datetime.now(dt.timezone.utc)
        for idx_ts in ed_df.index:
            ts = _to_utc_datetime(idx_ts)
            if ts is not None and ts > now_utc:
                has_future = True
                break
    if not has_future:
        t0 = time.perf_counter()
        try:
            cal_obj = getattr(ticker, "calendar", None)
            lat_ms = (time.perf_counter() - t0) * 1000.0
            _log_yf_telemetry(
                symbol, "calendar", lat_ms, "OK" if cal_obj else "EMPTY", 1 if cal_obj else 0, scan_id=scan_id
            )
        except Exception as exc:
            lat_ms = (time.perf_counter() - t0) * 1000.0
            errors.append(f"CALENDAR_ERROR:{type(exc).__name__}")
            _log_yf_telemetry(
                symbol, "calendar", lat_ms, "ERROR", 0, type(exc).__name__, str(exc), scan_id=scan_id
            )

    return stmt_df, ed_df, cal_obj, errors


def fetch_fundamentals_for_candidates(
    symbols: Sequence[str],
    market: Optional[str] = None,
    as_of_utc: Optional[dt.datetime] = None,
    cfg: Optional[Dict[str, Any]] = None,
    raw_fetcher: Optional[
        Callable[[str, str, Dict[str, Any], Optional[str]], Tuple[Any, Any, Any, List[str]]]
    ] = None,
    scan_id: Optional[str] = None,
    force_enable: bool = False,
) -> Tuple[Dict[str, Dict[str, Any]], Dict[str, Any]]:
    """
    Fetches/builds fundamentals-lite snapshots for a candidate list ONLY.
    Respects master flag (unless force_enable=True for isolated tests), 24h TTL cache,
    per-scan refresh cap, bounded concurrency, and per-symbol timeout.
    Never raises to callers.
    """
    eff_cfg = cfg or load_fundamentals_config()
    if not force_enable and not is_fundamentals_lite_enabled(eff_cfg):
        return {}, {
            "enabled": False,
            "candidates_requested": 0,
            "fetched": 0,
            "cache_hits": 0,
            "cache_misses": 0,
            "cap_skipped": 0,
            "status_counts": {},
            "null_counts": {},
            "avg_fetch_ms": 0.0,
            "failures": [],
        }

    now_utc = as_of_utc or dt.datetime.now(dt.timezone.utc)
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=dt.timezone.utc)

    ttl_ok_sec = float(eff_cfg.get("cache_ttl_hours", 24.0)) * 3600.0
    ttl_fail_sec = float(eff_cfg.get("failed_cache_ttl_minutes", 15.0)) * 60.0
    max_refresh = int(eff_cfg.get("max_refresh_per_scan", 10))
    max_workers = max(1, int(eff_cfg.get("max_concurrency", 4)))
    timeout_sec = float(eff_cfg.get("fetch_timeout_seconds", 8.0))
    fetcher = raw_fetcher or fetch_symbol_raw_yfinance

    # Deduplicate while preserving order; skip non-equity symbols (e.g. BTC-USD)
    unique_syms: List[str] = []
    seen = set()
    for s in symbols:
        sym = (s or "").strip()
        if not sym or sym in seen or is_non_equity_symbol(sym):
            continue
        seen.add(sym)
        unique_syms.append(sym)

    snapshots: Dict[str, Dict[str, Any]] = {}
    to_fetch: List[Tuple[str, str]] = []
    cache_hits = 0
    cache_misses = 0
    cap_skipped = 0
    failures: List[Dict[str, str]] = []
    fetch_latencies_ms: List[float] = []

    for sym in unique_syms:
        mkt = infer_market(sym, market)
        eps_ver = bool(((eff_cfg.get("markets") or {}).get(mkt, {})).get("eps_verified", mkt == "US"))
        with _CACHE_LOCK:
            entry = _FUNDAMENTALS_CACHE.get(sym)
        if entry is not None:
            cached_at = entry.get("cached_at")
            snap = entry.get("snapshot")
            ttl = ttl_fail_sec if (snap or {}).get("status") == "UNAVAILABLE" else ttl_ok_sec
            if cached_at is not None and (now_utc - cached_at).total_seconds() < ttl:
                snapshots[sym] = _recompute_relative_days(snap, now_utc)
                cache_hits += 1
                continue

        cache_misses += 1
        if len(to_fetch) < max_refresh:
            to_fetch.append((sym, mkt))
        else:
            cap_skipped += 1
            snapshots[sym] = _empty_unavailable_snapshot(
                sym, mkt, now_utc, ["REFRESH_CAP_EXCEEDED"], eps_verified=eps_ver
            )

    def _fetch_one(sym: str, mkt: str) -> Tuple[Dict[str, Any], float, Optional[str]]:
        t0 = time.perf_counter()
        eps_ver = bool(((eff_cfg.get("markets") or {}).get(mkt, {})).get("eps_verified", mkt == "US"))
        try:
            stmt_df, ed_df, cal_obj, errs = fetcher(sym, mkt, eff_cfg, scan_id)
            snap = build_fundamentals_snapshot(
                symbol=sym,
                market=mkt,
                income_stmt_df=stmt_df,
                earnings_dates_df=ed_df,
                calendar_obj=cal_obj,
                as_of_utc=now_utc,
                cfg=eff_cfg,
            )
            if errs:
                snap["reason_codes"] = list(dict.fromkeys(snap["reason_codes"] + errs))
            lat_ms = (time.perf_counter() - t0) * 1000.0
            err_str = "; ".join(errs) if errs else None
            return snap, lat_ms, err_str
        except Exception as exc:
            lat_ms = (time.perf_counter() - t0) * 1000.0
            reason = f"PROVIDER_ERROR:{type(exc).__name__}"
            snap = _empty_unavailable_snapshot(sym, mkt, now_utc, [reason], eps_verified=eps_ver)
            return snap, lat_ms, f"{type(exc).__name__}: {exc}"

    if to_fetch:
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=min(max_workers, len(to_fetch)))
        try:
            fut_map = {pool.submit(_fetch_one, sym, mkt): (sym, mkt) for sym, mkt in to_fetch}
            done_futs, not_done_futs = concurrent.futures.wait(fut_map.keys(), timeout=timeout_sec)

            for fut in done_futs:
                sym, mkt = fut_map[fut]
                eps_ver = bool(((eff_cfg.get("markets") or {}).get(mkt, {})).get("eps_verified", mkt == "US"))
                try:
                    snap, lat_ms, err_str = fut.result(timeout=0)
                    fetch_latencies_ms.append(lat_ms)
                    snapshots[sym] = snap
                    if err_str:
                        failures.append({"symbol": sym, "error": err_str})
                    with _CACHE_LOCK:
                        _FUNDAMENTALS_CACHE[sym] = {"cached_at": now_utc, "snapshot": copy.deepcopy(snap)}
                except Exception as exc:
                    snap = _empty_unavailable_snapshot(
                        sym, mkt, now_utc, [f"WORKER_ERROR:{type(exc).__name__}"], eps_verified=eps_ver
                    )
                    snapshots[sym] = snap
                    failures.append({"symbol": sym, "error": f"{type(exc).__name__}: {exc}"})
                    with _CACHE_LOCK:
                        _FUNDAMENTALS_CACHE[sym] = {"cached_at": now_utc, "snapshot": copy.deepcopy(snap)}

            for fut in not_done_futs:
                sym, mkt = fut_map[fut]
                eps_ver = bool(((eff_cfg.get("markets") or {}).get(mkt, {})).get("eps_verified", mkt == "US"))
                fut.cancel()
                snap = _empty_unavailable_snapshot(
                    sym, mkt, now_utc, ["FETCH_TIMEOUT"], eps_verified=eps_ver
                )
                snapshots[sym] = snap
                failures.append({"symbol": sym, "error": f"Timeout after {timeout_sec:.1f}s"})
                with _CACHE_LOCK:
                    _FUNDAMENTALS_CACHE[sym] = {"cached_at": now_utc, "snapshot": copy.deepcopy(snap)}
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

    # Aggregate scan telemetry
    status_counts: Dict[str, int] = {}
    tracked_fields = (
        "revenue_yoy_pct",
        "eps_yoy_pct",
        "prior_q_eps_yoy_pct",
        "growth_accelerating",
        "eps_estimate",
        "eps_surprise_pct",
        "next_earnings_date",
        "last_earnings_date",
    )
    null_counts = {f: 0 for f in tracked_fields}
    for snap in snapshots.values():
        st = snap.get("status", "UNAVAILABLE")
        status_counts[st] = status_counts.get(st, 0) + 1
        for f in tracked_fields:
            if snap.get(f) is None:
                null_counts[f] += 1

    avg_ms = round(sum(fetch_latencies_ms) / len(fetch_latencies_ms), 1) if fetch_latencies_ms else 0.0
    metrics = {
        "enabled": True,
        "candidates_requested": len(unique_syms),
        "fetched": len(to_fetch),
        "cache_hits": cache_hits,
        "cache_misses": cache_misses,
        "cap_skipped": cap_skipped,
        "status_counts": status_counts,
        "null_counts": null_counts,
        "avg_fetch_ms": avg_ms,
        "failures": failures,
    }
    return snapshots, metrics


def classify_fundamentals_group(
    snapshot: Optional[Dict[str, Any]],
    market: str,
    cfg: Optional[Dict[str, Any]] = None,
) -> str:
    """
    Pre-registered group classifier (FL-US-v1 / FL-NSE-v1):
      - US Group A: status=='OK' AND eps_yoy_pct >= 20 AND growth_accelerating AND revenue_yoy_pct >= 10
      - NSE Group A: status=='OK' AND eps_yoy_pct >= 20 AND growth_accelerating (no revenue condition)
      - Group B: status=='OK' and not Group A
      - Group C: snapshot missing or status != 'OK'
    """
    if not snapshot or snapshot.get("status") != "OK":
        return "C"
    eff_cfg = cfg or load_fundamentals_config()
    mkt = market.strip().upper()
    ga = ((eff_cfg.get("markets") or {}).get(mkt, {})).get("group_a", {})
    min_eps = float(ga.get("min_eps_yoy_pct", 20.0))
    req_acc = bool(ga.get("require_accelerating", True))
    min_rev = ga.get("min_revenue_yoy_pct")

    eps_yoy = snapshot.get("eps_yoy_pct")
    accel = snapshot.get("growth_accelerating")
    rev_yoy = snapshot.get("revenue_yoy_pct")

    if eps_yoy is None or eps_yoy < min_eps:
        return "B"
    if req_acc and accel is not True:
        return "B"
    if min_rev is not None:
        if rev_yoy is None or rev_yoy < float(min_rev):
            return "B"
    return "A"


def format_fundamentals_telegram_line(snapshot: Optional[Dict[str, Any]]) -> str:
    """
    Formats ONE compact Telegram line for a candidate snapshot.
    Returns 'Fund: unavailable' when snapshot is missing or UNAVAILABLE.
    """
    if not snapshot or snapshot.get("status") == "UNAVAILABLE":
        return "Fund: unavailable"

    parts: List[str] = []
    rev = snapshot.get("revenue_yoy_pct")
    eps = snapshot.get("eps_yoy_pct")
    accel = snapshot.get("growth_accelerating")
    eps_ver = snapshot.get("eps_verified", True)

    if rev is not None:
        parts.append(f"rev {rev:+.0f}% YoY")

    if eps is not None:
        qualifiers: List[str] = []
        if accel is True:
            qualifiers.append("accelerating")
        elif accel is False:
            qualifiers.append("decelerating")
        if not eps_ver:
            qualifiers.append("unverified")
        q_str = f" ({', '.join(qualifiers)})" if qualifiers else ""
        parts.append(f"EPS {eps:+.0f}% YoY{q_str}")
    elif "BASE_NON_POSITIVE" in (snapshot.get("reason_codes") or []):
        parts.append("EPS YoY n/a (base<=0)")

    earn_part = ""
    d_next = snapshot.get("days_to_next_earnings")
    if d_next is not None and d_next >= 0:
        earn_part = f"earnings in {d_next}d"
    else:
        d_last = snapshot.get("days_since_last_earnings")
        if d_last is not None and d_last >= 0:
            earn_part = f"reported {d_last}d ago"

    if not parts and not earn_part:
        return "Fund: unavailable"

    left = ", ".join(parts)
    if left and earn_part:
        return f"Fund: {left} | {earn_part}"
    return f"Fund: {left or earn_part}"


def backfill_earnings_status_from_snapshot(
    setup: Any,
    snapshot: Optional[Dict[str, Any]],
) -> bool:
    """
    Improves UNKNOWN/FAILED earnings status on post-slate setup records using the
    snapshot's next_earnings_date WITHOUT altering earnings_warning rules or thresholds.
    Returns True if status transitioned from UNKNOWN/FAILED to OK.
    """
    if setup is None or not snapshot:
        return False
    cur_status = getattr(setup, "earnings_data_status", "UNKNOWN")
    if cur_status not in ("UNKNOWN", "FAILED"):
        return False
    next_date = snapshot.get("next_earnings_date")
    days_to = snapshot.get("days_to_next_earnings")
    if next_date is None or days_to is None:
        return False

    setup.days_to_earnings = int(days_to)
    setup.earnings_data_status = "OK"
    setup.earnings_unverified = False
    return True
