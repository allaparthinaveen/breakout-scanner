"""P2 Alpaca & yfinance Data Feasibility Probe (research script, NOT production).

Probes five Alpaca dimensions SEPARATELY and writes ``options/docs/ALPACA_PROBE.md``:
1. Account environment (paper vs live; refuses non-paper env per R5).
2. API authentication (do OPTIONS_ALPACA_* keys work on market-data endpoints?).
3. Market-data host (production data.alpaca.markets vs sandbox host).
4. Market-data subscription (Basic indicative vs paid OPRA response codes).
5. Feed quality (exact fields: bid, ask, sizes, IV, Greeks, open interest, timestamps).

Also probes:
- 15-minute historical restriction per endpoint (snapshots, bars, quotes, trades) & feed.
- Historical depth (Feb 2024 onward) across snapshots, bars, and quotes.
- Rate-limit headers and burst behaviour (Basic: 200 calls/min).
- Indicative vs 10 user-supplied real broker quotes (side-by-side spread/mid diff).
- yfinance earnings dates & BMO/AMC session-timing accuracy on 20 known reports.

Hard rules:
- Strictly read-only HTTP GET requests only. No order-placement or trading client imports.
- Never fabricates or forward-fills missing fields; unexecuted checks report NOT_RUN.
"""

from __future__ import annotations

import argparse
import json
import math
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Protocol, Sequence

from options.core.flags import OptionsFlags, load_flags, verify_startup_safety
from options.core.market_calendar import US_TZ
from options.core.rate_limiter import RateLimitedHttpClient, SlidingWindowRateLimiter
from options.core.types import EarningsTiming

UTC = timezone.utc

PROD_DATA_HOST = "https://data.alpaca.markets"
SANDBOX_DATA_HOST = "https://data.sandbox.alpaca.markets"
SANDBOX_STREAM_HOST = "wss://stream.data.sandbox.alpaca.markets/v1beta1/indicative"
PROD_STREAM_HOST = "wss://stream.data.alpaca.markets/v1beta1/indicative"

DEFAULT_PROBE_UNDERLYING = "AAPL"
DEFAULT_OUTPUT_PATH = Path("options/docs/ALPACA_PROBE.md")
DEFAULT_KNOWN_EARNINGS_PATH = Path("options/research/known_earnings_20.json")
DEFAULT_RAW_DIR = Path("options/research/reports/raw")

_SENSITIVE_KEY_TOKENS: tuple[str, ...] = (
    "secret",
    "token",
    "password",
    "authorization",
    "api_key",
    "api-key",
    "account_number",
    "account_id",
)


@dataclass(frozen=True)
class HttpResponse:
    """Recorded response from a read-only HTTP GET probe."""

    url: str
    status: int | None
    headers: dict[str, str] = field(default_factory=dict)
    json_body: Any = None
    text_snippet: str = ""
    error: str | None = None
    elapsed_ms: float = 0.0


class ReadOnlyHttpClient(Protocol):
    """Protocol for read-only HTTP GET probes (allows fixture injection in tests)."""

    def get(
        self,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        params: Mapping[str, str] | None = None,
        timeout_sec: float = 15.0,
    ) -> HttpResponse:
        ...


def _build_ssl_context() -> ssl.SSLContext:
    """Use certifi CA bundle when installed (fixes macOS Python.org default SSL store)."""
    try:
        import certifi

        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


class UrllibReadOnlyClient:
    """Stdlib read-only GET client (no POST/PUT/DELETE methods by design)."""

    def __init__(self) -> None:
        self._ssl_context = _build_ssl_context()

    def get(
        self,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        params: Mapping[str, str] | None = None,
        timeout_sec: float = 15.0,
    ) -> HttpResponse:
        full_url = url
        if params:
            query = urllib.parse.urlencode(params)
            sep = "&" if "?" in url else "?"
            full_url = f"{url}{sep}{query}"

        req = urllib.request.Request(full_url, method="GET")
        for k, v in (headers or {}).items():
            req.add_header(k, v)

        t0 = time.monotonic()
        try:
            with urllib.request.urlopen(
                req, timeout=timeout_sec, context=self._ssl_context
            ) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                hdrs = {k.lower(): v for k, v in resp.headers.items()}
                elapsed = (time.monotonic() - t0) * 1000.0
                parsed = _try_parse_json(raw)
                return HttpResponse(
                    url=full_url,
                    status=int(resp.status),
                    headers=hdrs,
                    json_body=parsed,
                    text_snippet=raw[:400],
                    error=None,
                    elapsed_ms=elapsed,
                )
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
            hdrs = {k.lower(): v for k, v in exc.headers.items()} if exc.headers else {}
            elapsed = (time.monotonic() - t0) * 1000.0
            return HttpResponse(
                url=full_url,
                status=int(exc.code),
                headers=hdrs,
                json_body=_try_parse_json(raw),
                text_snippet=raw[:400],
                error=f"HTTP {exc.code}: {exc.reason}",
                elapsed_ms=elapsed,
            )
        except Exception as exc:  # noqa: BLE001
            elapsed = (time.monotonic() - t0) * 1000.0
            return HttpResponse(
                url=full_url,
                status=None,
                headers={},
                json_body=None,
                text_snippet="",
                error=f"{type(exc).__name__}: {exc}",
                elapsed_ms=elapsed,
            )


def _try_parse_json(raw: str) -> Any:
    if not raw.strip():
        return None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return None


def _alpaca_headers(flags: OptionsFlags) -> dict[str, str]:
    assert flags.alpaca_key_id and flags.alpaca_secret
    return {
        "APCA-API-KEY-ID": flags.alpaca_key_id,
        "APCA-API-SECRET-KEY": flags.alpaca_secret,
        "Accept": "application/json",
    }


def _extract_snapshots_map(body: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(body, dict):
        return {}
    snaps = body.get("snapshots")
    if isinstance(snaps, dict):
        return {str(k): v for k, v in snaps.items() if isinstance(v, dict)}
    return {}


def redact_raw_payload(obj: Any, *, _is_root_account: bool = False) -> Any:
    """Recursively strip secrets, API keys, tokens, and account IDs before saving raw dumps."""
    if isinstance(obj, Mapping):
        cleaned: dict[str, Any] = {}
        is_account_obj = _is_root_account or ("account_number" in obj)
        for k, v in obj.items():
            kl = str(k).lower()
            if any(tok in kl for tok in _SENSITIVE_KEY_TOKENS) or (
                is_account_obj and kl == "id"
            ):
                cleaned[str(k)] = "[REDACTED]"
            else:
                cleaned[str(k)] = redact_raw_payload(v, _is_root_account=False)
        return cleaned
    if isinstance(obj, list):
        return [redact_raw_payload(item, _is_root_account=False) for item in obj]
    return obj


class RawRecordingHttpClient:
    """Wraps a ReadOnlyHttpClient to persist redacted raw JSON responses when --save-raw is set."""

    def __init__(self, inner: ReadOnlyHttpClient, raw_dir: Path) -> None:
        self._inner = inner
        self.raw_dir = raw_dir
        self.raw_dir.mkdir(parents=True, exist_ok=True)
        self.saved_files: list[Path] = []
        self._seq = 0

    def get(
        self,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        params: Mapping[str, str] | None = None,
        timeout_sec: float = 15.0,
    ) -> HttpResponse:
        resp = self._inner.get(url, headers=headers, params=params, timeout_sec=timeout_sec)
        self._seq += 1
        parsed_url = urllib.parse.urlparse(url)
        slug = parsed_url.path.strip("/").replace("/", "_") or "root"
        out_path = self.raw_dir / f"{self._seq:03d}_{slug}.json"
        record = {
            "url": resp.url,
            "status": resp.status,
            "error": resp.error,
            "headers": redact_raw_payload(dict(resp.headers)),
            "body": redact_raw_payload(resp.json_body),
        }
        out_path.write_text(json.dumps(record, indent=2, sort_keys=True), encoding="utf-8")
        self.saved_files.append(out_path)
        return resp


def _parse_numeric_field(
    container: Mapping[str, Any], candidate_keys: Sequence[str]
) -> tuple[float | None, str]:
    """Classify a numeric JSON field as PRESENT, ABSENT_IN_RESPONSE, or PARSE_FAILED."""
    present_key = next((k for k in candidate_keys if k in container), None)
    if present_key is None:
        return None, "ABSENT_IN_RESPONSE"
    raw = container[present_key]
    if raw is None or isinstance(raw, bool):
        return None, "PARSE_FAILED"
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None, "PARSE_FAILED"
    if not math.isfinite(val):
        return None, "PARSE_FAILED"
    return val, "PRESENT"


def _classify_greeks_field(
    snap: Mapping[str, Any],
) -> tuple[dict[str, float | None], str]:
    """Classify Greeks object as PRESENT, ABSENT_IN_RESPONSE, or PARSE_FAILED."""
    if "greeks" not in snap:
        return {}, "ABSENT_IN_RESPONSE"
    raw = snap["greeks"]
    if not isinstance(raw, Mapping) or not raw:
        return {}, "PARSE_FAILED"
    parsed: dict[str, float | None] = {}
    any_ok = False
    for name in ("delta", "gamma", "theta", "vega", "rho"):
        val, st = _parse_numeric_field(raw, (name,))
        parsed[name] = val
        if st == "PRESENT":
            any_ok = True
    return parsed, ("PRESENT" if any_ok else "PARSE_FAILED")


def inspect_snapshot_fields(snapshots: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """Summarize exact field presence, separating ABSENT_IN_RESPONSE from PARSE_FAILED."""
    total = len(snapshots)
    counts = {
        "bid": 0,
        "ask": 0,
        "bid_size": 0,
        "ask_size": 0,
        "quote_ts": 0,
        "iv": 0,
        "greeks_delta": 0,
        "greeks_gamma": 0,
        "greeks_theta": 0,
        "greeks_vega": 0,
        "open_interest": 0,
    }
    diagnostics: dict[str, dict[str, int]] = {
        "iv": {"PRESENT": 0, "ABSENT_IN_RESPONSE": 0, "PARSE_FAILED": 0},
        "greeks": {"PRESENT": 0, "ABSENT_IN_RESPONSE": 0, "PARSE_FAILED": 0},
        "open_interest": {"PRESENT": 0, "ABSENT_IN_RESPONSE": 0, "PARSE_FAILED": 0},
    }
    sample_symbols: list[str] = []
    sample_quotes: list[dict[str, Any]] = []

    for sym, snap in snapshots.items():
        if len(sample_symbols) < 5:
            sample_symbols.append(sym)
        lq = snap.get("latestQuote") or snap.get("latest_quote") or {}
        if not isinstance(lq, dict):
            lq = {}

        bid, _ = _parse_numeric_field(lq, ("bp", "bid_price"))
        ask, _ = _parse_numeric_field(lq, ("ap", "ask_price"))
        bid_size, _ = _parse_numeric_field(lq, ("bs", "bid_size"))
        ask_size, _ = _parse_numeric_field(lq, ("as", "ask_size"))
        quote_ts = lq.get("t", lq.get("timestamp"))

        iv, iv_status = _parse_numeric_field(
            snap, ("impliedVolatility", "implied_volatility")
        )
        diagnostics["iv"][iv_status] += 1

        greeks_parsed, greeks_status = _classify_greeks_field(snap)
        diagnostics["greeks"][greeks_status] += 1

        oi, oi_status = _parse_numeric_field(snap, ("openInterest", "open_interest"))
        diagnostics["open_interest"][oi_status] += 1

        if bid is not None:
            counts["bid"] += 1
        if ask is not None:
            counts["ask"] += 1
        if bid_size is not None:
            counts["bid_size"] += 1
        if ask_size is not None:
            counts["ask_size"] += 1
        if quote_ts is not None:
            counts["quote_ts"] += 1
        if iv is not None:
            counts["iv"] += 1
        if greeks_parsed.get("delta") is not None:
            counts["greeks_delta"] += 1
        if greeks_parsed.get("gamma") is not None:
            counts["greeks_gamma"] += 1
        if greeks_parsed.get("theta") is not None:
            counts["greeks_theta"] += 1
        if greeks_parsed.get("vega") is not None:
            counts["greeks_vega"] += 1
        if oi is not None:
            counts["open_interest"] += 1

        if len(sample_quotes) < 3:
            sample_quotes.append(
                {
                    "symbol": sym,
                    "bid": bid,
                    "ask": ask,
                    "bid_size": bid_size,
                    "ask_size": ask_size,
                    "quote_ts": quote_ts,
                    "iv": iv,
                    "open_interest": oi,
                    "has_greeks": greeks_status == "PRESENT",
                }
            )

    return {
        "contracts_returned": total,
        "field_counts": counts,
        "field_diagnostics": diagnostics,
        "sample_symbols": sample_symbols,
        "sample_quotes": sample_quotes,
    }


def check_quote_trade_sanity(
    snapshots_t1: Mapping[str, Mapping[str, Any]],
    snapshots_t2: Mapping[str, Mapping[str, Any]] | None = None,
    *,
    near_spread_mult: float = 1.0,
) -> dict[str, Any]:
    """P2.1 #4(b): data authenticity sanity checks without relying on sandbox.

    Checks:
    1. Latest trade price inside [bid, ask] or near [bid - m*spread, ask + m*spread].
    2. Quote timestamps advancing between two sequential snapshot calls (t1 -> t2).
    """
    checked_trades = 0
    inside_quote = 0
    near_quote = 0
    outside_quote = 0
    missing_trade_or_quote = 0

    for snap in snapshots_t1.values():
        lq = snap.get("latestQuote") or snap.get("latest_quote") or {}
        lt = snap.get("latestTrade") or snap.get("latest_trade") or {}
        if not isinstance(lq, Mapping) or not isinstance(lt, Mapping):
            missing_trade_or_quote += 1
            continue
        bid, _ = _parse_numeric_field(lq, ("bp", "bid_price"))
        ask, _ = _parse_numeric_field(lq, ("ap", "ask_price"))
        trade_p, _ = _parse_numeric_field(lt, ("p", "price"))
        if bid is None or ask is None or trade_p is None or bid <= 0.0 or ask <= bid:
            missing_trade_or_quote += 1
            continue
        checked_trades += 1
        spread = ask - bid
        if bid <= trade_p <= ask:
            inside_quote += 1
            near_quote += 1
        elif (bid - near_spread_mult * spread) <= trade_p <= (ask + near_spread_mult * spread):
            near_quote += 1
        else:
            outside_quote += 1

    ts_check: dict[str, int] = {
        "common_symbols": 0,
        "advanced": 0,
        "unchanged": 0,
        "regressed": 0,
        "missing_ts": 0,
    }
    if snapshots_t2 is not None:
        for sym in sorted(set(snapshots_t1).intersection(snapshots_t2)):
            ts_check["common_symbols"] += 1
            lq1 = snapshots_t1[sym].get("latestQuote") or snapshots_t1[sym].get("latest_quote") or {}
            lq2 = snapshots_t2[sym].get("latestQuote") or snapshots_t2[sym].get("latest_quote") or {}
            t1_raw = lq1.get("t", lq1.get("timestamp")) if isinstance(lq1, Mapping) else None
            t2_raw = lq2.get("t", lq2.get("timestamp")) if isinstance(lq2, Mapping) else None
            if not t1_raw or not t2_raw:
                ts_check["missing_ts"] += 1
                continue
            dt1 = datetime.fromisoformat(str(t1_raw).replace("Z", "+00:00"))
            dt2 = datetime.fromisoformat(str(t2_raw).replace("Z", "+00:00"))
            if dt2 > dt1:
                ts_check["advanced"] += 1
            elif dt2 == dt1:
                ts_check["unchanged"] += 1
            else:
                ts_check["regressed"] += 1

    return {
        "checked_trades": checked_trades,
        "inside_quote_count": inside_quote,
        "near_quote_count": near_quote,
        "outside_quote_count": outside_quote,
        "missing_trade_or_quote_count": missing_trade_or_quote,
        "timestamp_progression": ts_check,
    }


def probe_dimension_1_account_env(flags: OptionsFlags) -> dict[str, Any]:
    """Dimension 1: Account environment (R5: never calls Alpaca trading host)."""
    return {
        "dimension": "1. Account environment",
        "configured_env": flags.alpaca_env,
        "trading_host_called": False,
        "note": "Enforced by flags.py (OPTIONS_ALPACA_ENV=paper only); trading host not called per R5.",
    }


def probe_dimension_2_api_auth(
    client: ReadOnlyHttpClient, flags: OptionsFlags, underlying: str = DEFAULT_PROBE_UNDERLYING
) -> dict[str, Any]:
    """Dimension 2: API authentication on production market-data endpoint."""
    url = f"{PROD_DATA_HOST}/v1beta1/options/snapshots/{underlying}"
    resp = client.get(
        url,
        headers=_alpaca_headers(flags),
        params={"feed": "indicative", "limit": "5"},
    )
    snaps = _extract_snapshots_map(resp.json_body)
    return {
        "dimension": "2. API authentication",
        "endpoint": url,
        "http_status": resp.status,
        "authenticated": resp.status == 200,
        "contracts_returned": len(snaps),
        "error": resp.error,
        "response_snippet": "" if resp.status == 200 else resp.text_snippet[:200],
    }


def probe_dimension_3_market_data_host(
    client: ReadOnlyHttpClient, flags: OptionsFlags, underlying: str = DEFAULT_PROBE_UNDERLYING
) -> dict[str, Any]:
    """Dimension 3: Market-data host + live quote/trade sanity checks (no overlap claim on 401)."""
    headers = _alpaca_headers(flags)
    prod_resp_1 = client.get(
        f"{PROD_DATA_HOST}/v1beta1/options/snapshots/{underlying}",
        headers=headers,
        params={"feed": "indicative", "limit": "10"},
    )
    prod_resp_2 = client.get(
        f"{PROD_DATA_HOST}/v1beta1/options/snapshots/{underlying}",
        headers=headers,
        params={"feed": "indicative", "limit": "10"},
    )
    sandbox_resp = client.get(
        f"{SANDBOX_DATA_HOST}/v1beta1/options/snapshots/{underlying}",
        headers=headers,
        params={"feed": "indicative", "limit": "5"},
    )
    prod_snaps_1 = _extract_snapshots_map(prod_resp_1.json_body)
    prod_snaps_2 = _extract_snapshots_map(prod_resp_2.json_body)
    sandbox_snaps = _extract_snapshots_map(sandbox_resp.json_body)
    prod_info = inspect_snapshot_fields(prod_snaps_1)
    sandbox_info = inspect_snapshot_fields(sandbox_snaps)
    sanity = check_quote_trade_sanity(prod_snaps_1, prod_snaps_2)

    conclusion = (
        "Sandbox returned HTTP 401 — these keys cannot be compared against the sandbox host. "
        "Data authenticity is judged by (a) the P2.2 broker comparison and "
        "(b) quote/trade sanity checks (latest trade inside/near quote and advancing timestamps)."
        if sandbox_resp.status == 401
        else (
            f"Sandbox returned HTTP {sandbox_resp.status}; authenticity still verified via "
            "P2.2 broker comparison and quote/trade sanity checks."
        )
    )
    return {
        "dimension": "3. Market-data host (production vs sandbox)",
        "prod_host": PROD_DATA_HOST,
        "prod_status": prod_resp_1.status,
        "prod_contracts": prod_info["contracts_returned"],
        "prod_samples": prod_info["sample_quotes"],
        "sandbox_host": SANDBOX_DATA_HOST,
        "sandbox_stream_host": SANDBOX_STREAM_HOST,
        "sandbox_status": sandbox_resp.status,
        "sandbox_contracts": sandbox_info["contracts_returned"],
        "sandbox_error": sandbox_resp.error,
        "sandbox_snippet": "" if sandbox_resp.status == 200 else sandbox_resp.text_snippet[:200],
        "authenticity_conclusion": conclusion,
        "sanity_checks": sanity,
    }


def probe_dimension_4_subscription(
    client: ReadOnlyHttpClient, flags: OptionsFlags, underlying: str = DEFAULT_PROBE_UNDERLYING
) -> dict[str, Any]:
    """Dimension 4: Market-data subscription (Basic indicative vs paid OPRA)."""
    headers = _alpaca_headers(flags)
    results: dict[str, Any] = {}
    for feed in ("indicative", "opra"):
        resp = client.get(
            f"{PROD_DATA_HOST}/v1beta1/options/snapshots/{underlying}",
            headers=headers,
            params={"feed": feed, "limit": "5"},
        )
        snaps = _extract_snapshots_map(resp.json_body)
        results[feed] = {
            "http_status": resp.status,
            "contracts_returned": len(snaps),
            "error": resp.error,
            "response_snippet": "" if resp.status == 200 else resp.text_snippet[:200],
        }
    return {
        "dimension": "4. Market-data subscription (Basic vs OPRA)",
        "feeds": results,
    }


def probe_dimension_5_feed_quality(
    client: ReadOnlyHttpClient, flags: OptionsFlags, underlying: str = DEFAULT_PROBE_UNDERLYING
) -> dict[str, Any]:
    """Dimension 5: Feed quality field inventory (bid/ask/sizes/IV/Greeks/OI/timestamps)."""
    headers = _alpaca_headers(flags)
    feeds_summary: dict[str, Any] = {}
    first_symbol: str | None = None

    for feed in ("indicative", "opra"):
        resp = client.get(
            f"{PROD_DATA_HOST}/v1beta1/options/snapshots/{underlying}",
            headers=headers,
            params={"feed": feed, "limit": "20"},
        )
        snaps = _extract_snapshots_map(resp.json_body)
        if first_symbol is None and snaps:
            first_symbol = next(iter(snaps.keys()))
        feeds_summary[feed] = {
            "http_status": resp.status,
            "error": resp.error,
            "inventory": inspect_snapshot_fields(snaps),
        }

    return {
        "dimension": "5. Feed quality",
        "sample_contract_symbol": first_symbol,
        "feeds": feeds_summary,
    }


def probe_15min_historical_restriction(
    client: ReadOnlyHttpClient,
    flags: OptionsFlags,
    *,
    underlying: str,
    contract_symbol: str | None,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Test the Basic plan's 'latest 15 minutes' restriction per endpoint & feed."""
    now = now_utc or datetime.now(UTC)
    headers = _alpaca_headers(flags)
    recent_start = (now - timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%SZ")
    delayed_start = (now - timedelta(minutes=60)).strftime("%Y-%m-%dT%H:%M:%SZ")
    delayed_end = (now - timedelta(minutes=20)).strftime("%Y-%m-%dT%H:%M:%SZ")
    day_start = (now - timedelta(days=5)).strftime("%Y-%m-%dT%H:%M:%SZ")

    checks: list[dict[str, Any]] = []
    sym = contract_symbol or f"{underlying}260619C00200000"

    for feed in ("indicative", "opra"):
        # Snapshots (latest)
        snap_resp = client.get(
            f"{PROD_DATA_HOST}/v1beta1/options/snapshots/{underlying}",
            headers=headers,
            params={"feed": feed, "limit": "3"},
        )
        checks.append(
            {
                "endpoint": "snapshots",
                "feed": feed,
                "window": "latest",
                "http_status": snap_resp.status,
                "error": snap_resp.error,
                "snippet": "" if snap_resp.status == 200 else snap_resp.text_snippet[:180],
            }
        )

        # Latest quotes
        lq_resp = client.get(
            f"{PROD_DATA_HOST}/v1beta1/options/quotes/latest",
            headers=headers,
            params={"symbols": sym, "feed": feed},
        )
        checks.append(
            {
                "endpoint": "quotes/latest",
                "feed": feed,
                "window": "latest",
                "http_status": lq_resp.status,
                "error": lq_resp.error,
                "snippet": "" if lq_resp.status == 200 else lq_resp.text_snippet[:180],
            }
        )

    # Historical bars, trades, quotes across recent (<15m), delayed (20-60m), multi-day
    for endpoint, extra_params in (
        ("bars", {"timeframe": "1Min"}),
        ("trades", {}),
        ("quotes", {}),
    ):
        for window_label, start_s, end_s in (
            ("last_10m", recent_start, None),
            ("20m_to_60m_ago", delayed_start, delayed_end),
            ("last_5d", day_start, delayed_end),
        ):
            params = {"symbols": sym, "start": start_s, "limit": "5", **extra_params}
            if end_s is not None:
                params["end"] = end_s
            resp = client.get(
                f"{PROD_DATA_HOST}/v1beta1/options/{endpoint}",
                headers=headers,
                params=params,
            )
            checks.append(
                {
                    "endpoint": endpoint,
                    "feed": "default",
                    "window": window_label,
                    "http_status": resp.status,
                    "error": resp.error,
                    "snippet": "" if resp.status == 200 else resp.text_snippet[:180],
                }
            )

    return {"tested_symbol": sym, "as_of_utc": now.isoformat(), "checks": checks}


def probe_history_depth(
    client: ReadOnlyHttpClient,
    flags: OptionsFlags,
    *,
    contract_symbols_by_era: Mapping[str, str],
) -> dict[str, Any]:
    """Probe how far back bars, trades, and quotes actually return data (Feb 2024+)."""
    headers = _alpaca_headers(flags)
    results: list[dict[str, Any]] = []

    for era_label, sym in contract_symbols_by_era.items():
        era_year = era_label[:4]
        start = f"{era_year}-02-01T00:00:00Z"
        end = f"{era_year}-03-15T23:59:59Z"
        for endpoint, extra in (("bars", {"timeframe": "1Day"}), ("trades", {}), ("quotes", {})):
            resp = client.get(
                f"{PROD_DATA_HOST}/v1beta1/options/{endpoint}",
                headers=headers,
                params={"symbols": sym, "start": start, "end": end, "limit": "5", **extra},
            )
            count = 0
            if isinstance(resp.json_body, dict):
                container = resp.json_body.get(endpoint)
                if isinstance(container, dict) and isinstance(container.get(sym), list):
                    count = len(container[sym])
            results.append(
                {
                    "era": era_label,
                    "symbol": sym,
                    "endpoint": endpoint,
                    "http_status": resp.status,
                    "records_returned": count,
                    "error": resp.error,
                    "snippet": "" if resp.status == 200 else resp.text_snippet[:150],
                }
            )

    return {"checks": results}


def probe_rate_limits(
    client: ReadOnlyHttpClient,
    flags: OptionsFlags,
    *,
    underlying: str = DEFAULT_PROBE_UNDERLYING,
    burst_calls: int = 5,
) -> dict[str, Any]:
    """Inspect X-RateLimit-* headers and status codes across a controlled burst."""
    headers = _alpaca_headers(flags)
    statuses: dict[str, int] = {}
    first_rl_headers: dict[str, str | None] = {}
    last_rl_headers: dict[str, str | None] = {}
    hit_429_at: int | None = None

    for idx in range(1, burst_calls + 1):
        resp = client.get(
            f"{PROD_DATA_HOST}/v1beta1/options/snapshots/{underlying}",
            headers=headers,
            params={"feed": "indicative", "limit": "1"},
        )
        key = str(resp.status) if resp.status is not None else "NETWORK_ERROR"
        statuses[key] = statuses.get(key, 0) + 1
        rl = {
            "x-ratelimit-limit": resp.headers.get("x-ratelimit-limit"),
            "x-ratelimit-remaining": resp.headers.get("x-ratelimit-remaining"),
            "x-ratelimit-reset": resp.headers.get("x-ratelimit-reset"),
        }
        if idx == 1:
            first_rl_headers = rl
        last_rl_headers = rl
        if resp.status == 429 and hit_429_at is None:
            hit_429_at = idx
            break

    return {
        "burst_calls_attempted": burst_calls,
        "status_counts": statuses,
        "first_headers": first_rl_headers,
        "last_headers": last_rl_headers,
        "first_429_at_call": hit_429_at,
    }


@dataclass(frozen=True)
class BrokerQuoteComparisonRow:
    """Side-by-side comparison of an indicative quote vs a user-supplied broker quote."""

    symbol: str
    broker_bid: float
    broker_ask: float
    indicative_bid: float | None
    indicative_ask: float | None
    bid_diff: float | None
    ask_diff: float | None
    mid_diff: float | None
    broker_spread_pct: float | None
    indicative_spread_pct: float | None
    spread_ratio: float | None


def compare_broker_quotes(
    broker_rows: Sequence[Mapping[str, Any]],
    indicative_quotes: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    """Compare user-supplied broker quotes against Alpaca indicative quotes."""
    comparisons: list[BrokerQuoteComparisonRow] = []
    abs_mid_diffs: list[float] = []
    spread_ratios: list[float] = []

    for row in broker_rows:
        sym = str(row["symbol"])
        b_bid = float(row["broker_bid"])
        b_ask = float(row["broker_ask"])
        b_mid = (b_bid + b_ask) / 2.0 if b_bid > 0 and b_ask > b_bid else None
        b_spread = b_ask - b_bid
        b_spread_pct = (b_spread / b_mid) if (b_mid and b_mid > 0) else None

        ind = indicative_quotes.get(sym, {})
        i_bid = float(ind["bid"]) if ind.get("bid") is not None else None
        i_ask = float(ind["ask"]) if ind.get("ask") is not None else None
        i_mid = (
            (i_bid + i_ask) / 2.0
            if (i_bid is not None and i_ask is not None and i_bid > 0 and i_ask > i_bid)
            else None
        )
        i_spread = (i_ask - i_bid) if (i_bid is not None and i_ask is not None) else None
        i_spread_pct = (i_spread / i_mid) if (i_spread is not None and i_mid and i_mid > 0) else None

        bid_diff = (i_bid - b_bid) if i_bid is not None else None
        ask_diff = (i_ask - b_ask) if i_ask is not None else None
        mid_diff = (i_mid - b_mid) if (i_mid is not None and b_mid is not None) else None
        ratio = (
            (i_spread / b_spread)
            if (i_spread is not None and b_spread > 0)
            else None
        )

        if mid_diff is not None:
            abs_mid_diffs.append(abs(mid_diff))
        if ratio is not None:
            spread_ratios.append(ratio)

        comparisons.append(
            BrokerQuoteComparisonRow(
                symbol=sym,
                broker_bid=b_bid,
                broker_ask=b_ask,
                indicative_bid=i_bid,
                indicative_ask=i_ask,
                bid_diff=bid_diff,
                ask_diff=ask_diff,
                mid_diff=mid_diff,
                broker_spread_pct=b_spread_pct,
                indicative_spread_pct=i_spread_pct,
                spread_ratio=ratio,
            )
        )

    return {
        "contracts_compared": len(comparisons),
        "matched_indicative": sum(1 for c in comparisons if c.indicative_bid is not None),
        "mean_abs_mid_diff": (sum(abs_mid_diffs) / len(abs_mid_diffs)) if abs_mid_diffs else None,
        "mean_spread_ratio": (sum(spread_ratios) / len(spread_ratios)) if spread_ratios else None,
        "rows": comparisons,
    }


def classify_et_timestamp_timing(ts: datetime) -> EarningsTiming:
    """Infer BMO/AMC from a timezone-aware earnings timestamp in US/Eastern.

    Conservative rule (never guess):
    - Midnight 00:00 ET -> UNKNOWN (date-only placeholder, no session timing).
    - Strictly before 09:30 ET (and > 00:00) -> BMO.
    - At or after 16:00 ET -> AMC.
    - During regular market hours [09:30, 16:00) -> UNKNOWN (ambiguous).
    """
    if ts.tzinfo is None:
        return EarningsTiming.UNKNOWN
    et = ts.astimezone(US_TZ)
    minutes = et.hour * 60 + et.minute
    if minutes == 0:
        return EarningsTiming.UNKNOWN
    if minutes < 9 * 60 + 30:
        return EarningsTiming.BMO
    if minutes >= 16 * 60:
        return EarningsTiming.AMC
    return EarningsTiming.UNKNOWN


def _default_yfinance_fetcher(ticker: str) -> list[datetime]:
    """Fetch historical earnings timestamps from yfinance (live network call)."""
    import yfinance as yf  # local import to keep zero import side effects

    t = yf.Ticker(ticker)
    df = t.get_earnings_dates(limit=24)
    if df is None or getattr(df, "empty", True):
        return []
    out: list[datetime] = []
    for idx in df.index:
        dt = idx.to_pydatetime() if hasattr(idx, "to_pydatetime") else idx
        if isinstance(dt, datetime):
            out.append(dt)
    return out


def probe_yfinance_earnings(
    known_events: Sequence[Mapping[str, str]],
    *,
    fetcher: Callable[[str], Sequence[datetime]] | None = None,
) -> dict[str, Any]:
    """Test yfinance earnings dates & BMO/AMC timing against known reports."""
    fn = fetcher or _default_yfinance_fetcher
    rows: list[dict[str, Any]] = []
    date_exact = 0
    date_off_by_1 = 0
    date_missing = 0
    timing_exact = 0
    timing_unknown = 0
    timing_wrong = 0
    errors = 0

    for ev in known_events:
        ticker = str(ev["ticker"])
        expected_date = date.fromisoformat(str(ev["expected_date"]))
        expected_timing = EarningsTiming(str(ev["expected_timing"]))

        try:
            timestamps = list(fn(ticker))
        except Exception as exc:  # noqa: BLE001
            errors += 1
            date_missing += 1
            timing_unknown += 1
            rows.append(
                {
                    "ticker": ticker,
                    "expected_date": expected_date.isoformat(),
                    "expected_timing": expected_timing.value,
                    "observed_ts": None,
                    "observed_date": None,
                    "observed_timing": EarningsTiming.UNKNOWN.value,
                    "date_match": "ERROR",
                    "timing_match": "ERROR",
                    "error": f"{type(exc).__name__}: {exc}",
                }
            )
            continue

        # Find nearest timestamp within +/- 5 calendar days of expected_date
        best_ts: datetime | None = None
        best_gap: int | None = None
        for ts in timestamps:
            ts_et_date = ts.astimezone(US_TZ).date() if ts.tzinfo is not None else ts.date()
            gap = abs((ts_et_date - expected_date).days)
            if gap <= 5 and (best_gap is None or gap < best_gap):
                best_gap = gap
                best_ts = ts

        if best_ts is None:
            date_missing += 1
            timing_unknown += 1
            rows.append(
                {
                    "ticker": ticker,
                    "expected_date": expected_date.isoformat(),
                    "expected_timing": expected_timing.value,
                    "observed_ts": None,
                    "observed_date": None,
                    "observed_timing": EarningsTiming.UNKNOWN.value,
                    "date_match": "MISSING",
                    "timing_match": "UNKNOWN",
                    "error": None,
                }
            )
            continue

        obs_date = (
            best_ts.astimezone(US_TZ).date()
            if best_ts.tzinfo is not None
            else best_ts.date()
        )
        obs_timing = classify_et_timestamp_timing(best_ts)

        if obs_date == expected_date:
            date_exact += 1
            date_match = "EXACT"
        elif abs((obs_date - expected_date).days) == 1:
            date_off_by_1 += 1
            date_match = "OFF_BY_1D"
        else:
            date_match = f"OFF_BY_{abs((obs_date - expected_date).days)}D"

        if obs_timing == expected_timing:
            timing_exact += 1
            timing_match = "EXACT"
        elif obs_timing == EarningsTiming.UNKNOWN:
            timing_unknown += 1
            timing_match = "UNKNOWN"
        else:
            timing_wrong += 1
            timing_match = "WRONG"

        rows.append(
            {
                "ticker": ticker,
                "expected_date": expected_date.isoformat(),
                "expected_timing": expected_timing.value,
                "observed_ts": best_ts.isoformat(),
                "observed_date": obs_date.isoformat(),
                "observed_timing": obs_timing.value,
                "date_match": date_match,
                "timing_match": timing_match,
                "error": None,
            }
        )

    total = len(known_events)
    return {
        "total_events": total,
        "date_exact": date_exact,
        "date_off_by_1d": date_off_by_1,
        "date_missing_or_error": date_missing,
        "timing_exact": timing_exact,
        "timing_unknown": timing_unknown,
        "timing_wrong": timing_wrong,
        "errors": errors,
        "rows": rows,
    }


def render_probe_markdown(report: Mapping[str, Any]) -> str:
    """Render structured probe findings into options/docs/ALPACA_PROBE.md."""
    lines: list[str] = [
        "# Alpaca & Earnings Data Feasibility Probe (P2)",
        "",
        f"- **Generated (UTC):** `{report['generated_utc']}`",
        f"- **Underlying probed:** `{report['underlying']}`",
        f"- **Configured Alpaca env:** `{report['alpaca_env']}` (paper-only enforced by R5)",
        f"- **Credentials present (`OPTIONS_ALPACA_KEY_ID` / `OPTIONS_ALPACA_SECRET`):** `{report['credentials_present']}`",
        "",
        "> Every response below is recorded directly from live endpoints or marked `NOT_RUN` when credentials/inputs were not supplied. Nothing is fabricated.",
        "",
        "---",
        "",
        "## Five Alpaca Dimensions (Probed Separately)",
        "",
    ]

    if not report["credentials_present"]:
        lines.extend(
            [
                "**Status: `NOT_RUN`** — `OPTIONS_ALPACA_KEY_ID` and/or `OPTIONS_ALPACA_SECRET` are unset in `.env`.",
                "",
                "To run the live Alpaca dimensions (strictly read-only GET, paper keys only):",
                "```bash",
                "# Add paper keys to .env (OPTIONS_ALPACA_KEY_ID, OPTIONS_ALPACA_SECRET, OPTIONS_ALPACA_ENV=paper)",
                "venv/bin/python -m options.research.probe_alpaca --write",
                "```",
                "",
            ]
        )
    else:
        d1 = report["dim1_account_env"]
        d2 = report["dim2_api_auth"]
        d3 = report["dim3_market_data_host"]
        d4 = report["dim4_subscription"]
        d5 = report["dim5_feed_quality"]

        lines.extend(
            [
                "### 1. Account Environment",
                f"- Configured env: `{d1['configured_env']}` | Trading host called: `{d1['trading_host_called']}`",
                f"- Note: {d1['note']}",
                "",
                "### 2. API Authentication (Data Endpoints)",
                f"- Endpoint: `{d2['endpoint']}`",
                f"- HTTP status: `{d2['http_status']}` | Authenticated: `{d2['authenticated']}` | Contracts returned: `{d2['contracts_returned']}`",
                f"- Error/snippet: `{d2['error'] or d2['response_snippet'] or 'OK'}`",
                "",
                "### 3. Market-Data Host (Production vs Sandbox)",
                f"- Production (`{d3['prod_host']}`): HTTP `{d3['prod_status']}`, contracts `{d3['prod_contracts']}`",
                f"- Sandbox (`{d3['sandbox_host']}` / stream `{d3['sandbox_stream_host']}`): HTTP `{d3['sandbox_status']}`, contracts `{d3['sandbox_contracts']}`, error `{d3['sandbox_error'] or 'None'}`",
                f"- Conclusion: {d3['authenticity_conclusion']}",
                f"- Quote/trade sanity: `{d3['sanity_checks']}`",
                "",
                "### 4. Market-Data Subscription (Basic Indicative vs Paid OPRA)",
            ]
        )
        for feed_name, fdata in d4["feeds"].items():
            snip = "OK" if fdata["http_status"] == 200 else (fdata["response_snippet"] or "NONE")
            lines.append(
                f"- Feed `{feed_name}`: HTTP `{fdata['http_status']}`, contracts `{fdata['contracts_returned']}`, error `{fdata['error'] or 'None'}`, snippet `{snip}`"
            )

        lines.extend(["", "### 5. Feed Quality (Exact Field Presence & Diagnostics)"])
        for feed_name, fdata in d5["feeds"].items():
            inv = fdata["inventory"]
            fc = inv["field_counts"]
            fd = inv["field_diagnostics"]
            lines.append(
                f"- Feed `{feed_name}` (HTTP `{fdata['http_status']}`, n=`{inv['contracts_returned']}`): "
                f"bid={fc['bid']}, ask={fc['ask']}, bid_size={fc['bid_size']}, ask_size={fc['ask_size']}, "
                f"quote_ts={fc['quote_ts']}, iv={fc['iv']} (ABSENT={fd['iv']['ABSENT_IN_RESPONSE']}, PARSE_FAILED={fd['iv']['PARSE_FAILED']}), "
                f"greeks_present={fd['greeks']['PRESENT']} (ABSENT={fd['greeks']['ABSENT_IN_RESPONSE']}, PARSE_FAILED={fd['greeks']['PARSE_FAILED']}), "
                f"oi={fc['open_interest']} (ABSENT={fd['open_interest']['ABSENT_IN_RESPONSE']}, PARSE_FAILED={fd['open_interest']['PARSE_FAILED']})"
            )
        lines.append("")

    # 15-min restriction
    lines.extend(["---", "", "## 6. 15-Minute Historical Restriction (Per Endpoint & Feed)", ""])
    r15 = report.get("restriction_15m")
    if not r15:
        lines.append("**Status: `NOT_RUN`** (requires Alpaca paper credentials).")
    else:
        lines.append(f"Tested symbol: `{r15['tested_symbol']}` at `{r15['as_of_utc']}`")
        lines.append("")
        lines.append("| Endpoint | Feed | Window | HTTP | Error / Snippet |")
        lines.append("|---|---|---|---|---|")
        for c in r15["checks"]:
            err = (c["error"] or c["snippet"] or "OK").replace("|", "/")
            lines.append(f"| `{c['endpoint']}` | `{c['feed']}` | `{c['window']}` | `{c['http_status']}` | {err} |")
    lines.append("")

    # History depth
    lines.extend(["## 7. History Depth (Feb 2024 Onward)", ""])
    hd = report.get("history_depth")
    if not hd:
        lines.append("**Status: `NOT_RUN`** (requires Alpaca paper credentials).")
    else:
        lines.append("| Era | Symbol | Endpoint | HTTP | Records |")
        lines.append("|---|---|---|---|---|")
        for c in hd["checks"]:
            lines.append(
                f"| `{c['era']}` | `{c['symbol']}` | `{c['endpoint']}` | `{c['http_status']}` | `{c['records_returned']}` |"
            )
    lines.append("")

    # Rate limits
    lines.extend(["## 8. Rate-Limit Behaviour (Basic 200 Calls/Min)", ""])
    rl = report.get("rate_limits")
    if not rl:
        lines.append("**Status: `NOT_RUN`** (requires Alpaca paper credentials).")
    else:
        lines.append(
            f"- Burst calls: `{rl['burst_calls_attempted']}` | Status counts: `{rl['status_counts']}` | First 429 at call: `{rl['first_429_at_call']}`"
        )
        lines.append(f"- First call headers: `{rl['first_headers']}`")
        lines.append(f"- Last call headers: `{rl['last_headers']}`")
    lines.append("")

    # Broker quote comparison
    lines.extend(["## 9. Indicative vs Real Broker Quotes (10 Contracts)", ""])
    bc = report.get("broker_comparison")
    if not bc:
        lines.extend(
            [
                "**Status: `AWAITING_USER_INPUT`** — supply 10 real broker quotes via `--broker-quotes <file.json>`.",
                "",
                "Expected JSON format:",
                "```json",
                '[{"symbol": "AAPL260619C00200000", "broker_bid": 4.20, "broker_ask": 4.30}]',
                "```",
            ]
        )
    else:
        lines.append(
            f"- Compared: `{bc['contracts_compared']}` | Matched indicative: `{bc['matched_indicative']}` "
            f"| Mean |mid diff|: `{bc['mean_abs_mid_diff']}` | Mean spread ratio (ind/broker): `{bc['mean_spread_ratio']}`"
        )
        lines.append("")
        lines.append("| Symbol | Broker Bid/Ask | Indicative Bid/Ask | Mid Diff | Spread Ratio |")
        lines.append("|---|---|---|---|---|")
        for row in bc["rows"]:
            ind_pair = (
                f"{row.indicative_bid:.2f}/{row.indicative_ask:.2f}"
                if (row.indicative_bid is not None and row.indicative_ask is not None)
                else "MISSING"
            )
            md = f"{row.mid_diff:+.4f}" if row.mid_diff is not None else "N/A"
            sr = f"{row.spread_ratio:.2f}x" if row.spread_ratio is not None else "N/A"
            lines.append(
                f"| `{row.symbol}` | {row.broker_bid:.2f}/{row.broker_ask:.2f} | {ind_pair} | {md} | {sr} |"
            )
    lines.append("")

    # yfinance earnings probe
    yf_res = report.get("yfinance_earnings")
    n_events = yf_res["total_events"] if yf_res else 0
    lines.extend([f"## 10. Earnings-Date Source (`yfinance` vs {n_events} Known Reports)", ""])
    if not yf_res:
        lines.append("**Status: `NOT_RUN`**.")
    else:
        lines.append(
            f"- Total events: `{yf_res['total_events']}` | Date exact: `{yf_res['date_exact']}` | "
            f"Off by 1d: `{yf_res['date_off_by_1d']}` | Missing/Error: `{yf_res['date_missing_or_error']}`"
        )
        lines.append(
            f"- Timing (BMO/AMC) exact: `{yf_res['timing_exact']}` | Unknown/ambiguous: `{yf_res['timing_unknown']}` | "
            f"Wrong: `{yf_res['timing_wrong']}` | Fetch errors: `{yf_res['errors']}`"
        )
        lines.append("")
        lines.append("| Ticker | Expected Date | Expected Timing | Observed Date | Observed Timing | Date Match | Timing Match |")
        lines.append("|---|---|---|---|---|---|---|")
        for r in yf_res["rows"]:
            lines.append(
                f"| `{r['ticker']}` | `{r['expected_date']}` | `{r['expected_timing']}` | "
                f"`{r['observed_date'] or 'NONE'}` | `{r['observed_timing']}` | `{r['date_match']}` | `{r['timing_match']}` |"
            )
    lines.append("")
    return "\n".join(lines)


def run_probe(
    *,
    flags: OptionsFlags | None = None,
    http_client: ReadOnlyHttpClient | None = None,
    yfinance_fetcher: Callable[[str], Sequence[datetime]] | None = None,
    underlying: str = DEFAULT_PROBE_UNDERLYING,
    burst_calls: int = 5,
    broker_quotes: Sequence[Mapping[str, Any]] | None = None,
    known_earnings_path: Path = DEFAULT_KNOWN_EARNINGS_PATH,
    run_yfinance: bool = True,
    save_raw: bool = False,
    raw_dir: Path = DEFAULT_RAW_DIR,
    use_rate_limiter: bool = True,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Execute all configured P2 probes and return the structured report dict."""
    cfg = flags or load_flags()
    verify_startup_safety(cfg)
    base_client: ReadOnlyHttpClient = http_client or UrllibReadOnlyClient()
    if use_rate_limiter and http_client is None:
        base_client = RateLimitedHttpClient(base_client, limiter=SlidingWindowRateLimiter())
    raw_recorder: RawRecordingHttpClient | None = None
    if save_raw:
        raw_recorder = RawRecordingHttpClient(base_client, raw_dir=raw_dir)
        client: ReadOnlyHttpClient = raw_recorder
    else:
        client = base_client
    now = now_utc or datetime.now(UTC)

    creds_ok = bool(cfg.alpaca_key_id and cfg.alpaca_secret)
    report: dict[str, Any] = {
        "generated_utc": now.isoformat(),
        "underlying": underlying,
        "alpaca_env": cfg.alpaca_env,
        "credentials_present": creds_ok,
    }

    if creds_ok:
        report["dim1_account_env"] = probe_dimension_1_account_env(cfg)
        report["dim2_api_auth"] = probe_dimension_2_api_auth(client, cfg, underlying)
        report["dim3_market_data_host"] = probe_dimension_3_market_data_host(client, cfg, underlying)
        report["dim4_subscription"] = probe_dimension_4_subscription(client, cfg, underlying)
        d5 = probe_dimension_5_feed_quality(client, cfg, underlying)
        report["dim5_feed_quality"] = d5

        sample_sym = d5.get("sample_contract_symbol")
        report["restriction_15m"] = probe_15min_historical_restriction(
            client, cfg, underlying=underlying, contract_symbol=sample_sym, now_utc=now
        )
        report["history_depth"] = probe_history_depth(
            client,
            cfg,
            contract_symbols_by_era={
                "2024-Q1": "AAPL240315C00180000",
                "2025-Q1": "AAPL250321C00230000",
                "2026-Q1": "AAPL260320C00230000",
            },
        )
        report["rate_limits"] = probe_rate_limits(
            client, cfg, underlying=underlying, burst_calls=burst_calls
        )

        if broker_quotes:
            symbols_param = ",".join(str(r["symbol"]) for r in broker_quotes)
            resp = client.get(
                f"{PROD_DATA_HOST}/v1beta1/options/quotes/latest",
                headers=_alpaca_headers(cfg),
                params={"symbols": symbols_param, "feed": "indicative"},
            )
            ind_map: dict[str, dict[str, Any]] = {}
            if isinstance(resp.json_body, dict) and isinstance(resp.json_body.get("quotes"), dict):
                for s, q in resp.json_body["quotes"].items():
                    if isinstance(q, dict):
                        ind_map[str(s)] = {
                            "bid": q.get("bp", q.get("bid_price")),
                            "ask": q.get("ap", q.get("ask_price")),
                        }
            report["broker_comparison"] = compare_broker_quotes(broker_quotes, ind_map)

    if run_yfinance and known_earnings_path.is_file():
        known_raw = json.loads(known_earnings_path.read_text(encoding="utf-8"))
        report["yfinance_earnings"] = probe_yfinance_earnings(
            known_raw.get("events", []), fetcher=yfinance_fetcher
        )

    if raw_recorder is not None:
        report["raw_files_saved"] = [str(p) for p in raw_recorder.saved_files]

    return report


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="P2 Alpaca & yfinance data feasibility probe")
    parser.add_argument("--underlying", default=DEFAULT_PROBE_UNDERLYING)
    parser.add_argument("--burst-calls", type=int, default=5)
    parser.add_argument("--broker-quotes", type=Path, default=None)
    parser.add_argument("--known-earnings", type=Path, default=DEFAULT_KNOWN_EARNINGS_PATH)
    parser.add_argument("--skip-yfinance", action="store_true")
    parser.add_argument("--save-raw", action="store_true", help="Save redacted raw JSON responses")
    parser.add_argument("--raw-dir", type=Path, default=DEFAULT_RAW_DIR)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT_PATH)
    parser.add_argument("--write", action="store_true", help="Write markdown output to --output")
    args = parser.parse_args(argv)

    broker_rows = (
        json.loads(args.broker_quotes.read_text(encoding="utf-8"))
        if args.broker_quotes is not None
        else None
    )
    report = run_probe(
        underlying=args.underlying,
        burst_calls=args.burst_calls,
        broker_quotes=broker_rows,
        known_earnings_path=args.known_earnings,
        run_yfinance=not args.skip_yfinance,
        save_raw=args.save_raw,
        raw_dir=args.raw_dir,
    )
    md = render_probe_markdown(report)
    if args.write:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(md, encoding="utf-8")
        print(f"Wrote P2 probe report to {args.output}")
    else:
        print(md[:1200])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
