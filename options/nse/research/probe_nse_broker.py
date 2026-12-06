"""N0 NSE Broker Market-Data Bake-Off Probe Harness (read-only, no strategy code).

Design:
- Gated behind ``OPTIONS_NSE_ENABLED`` (default ``false`` in ``options/core/flags.py``).
- Read-only market-data HTTP GET ONLY via ``GuardedNseDataHttpClient`` (refuses any
  order, GTT, portfolio, holdings, positions, margins, or trading SDK import/endpoint).
- Unified normalized schema across Upstox, Groww, and Zerodha Kite Connect adapters.
- Escalation order: probe Upstox first (INR 0); run Groww and Zerodha ONLY if Upstox
  fails any of Criteria 1-5 (per ``options/docs/N0_SPEC.md``).
- Enforces NSE regular market hours (Mon-Fri 09:15-15:30 IST ~ 11:45-18:00 SGT); never
  judges any broker from off-hours data.
- Redacted raw dumps saved to gitignored ``options/nse/research/reports/raw/<broker>/``.
- Every required field explicitly marked ``PRESENT``, ``ABSENT_IN_RESPONSE``, or
  ``PARSE_FAILED`` — never guessed or synthesized.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time as time_mod
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence
from urllib.parse import quote as url_quote

from options.core.flags import OptionsFlags, _parse_dotenv, load_flags, verify_startup_safety
from options.core.market_calendar import NSE_TZ, is_trading_day
from options.core.stats import percentile
from options.core.types import Market
from options.nse.research.guards import (
    GuardedNseDataHttpClient,
    assert_no_forbidden_nse_imports,
)
from options.research.probe_alpaca import (
    HttpResponse,
    RawRecordingHttpClient,
    ReadOnlyHttpClient,
)

UTC = timezone.utc

NSE_OPEN_IST = time(9, 15)
NSE_CLOSE_IST = time(15, 30)

DEFAULT_N0_RAW_DIR = Path("options/nse/research/reports/raw")
DEFAULT_N0_BAKEOFF_DOC = Path("options/docs/N0_BROKER_BAKEOFF.md")
DEFAULT_NSE_TICK_INR = 0.05
NSE_PAIR_MAX_GAP_SEC = 90.0
NSE_PAIR_MIN_VALID = 8

REQUIRED_QUOTE_FIELDS: tuple[str, ...] = (
    "bid",
    "ask",
    "bid_size",
    "ask_size",
    "quote_ts",
    "open_interest",
    "volume",
    "iv",
    "greeks",
)

# Publicly documented baseline pricing from pre-probe research (verified during bake-off)
BROKER_COST_BASELINE: dict[str, str] = {
    "upstox": "INR 0/month listed for trading & market-data APIs (verify live during probe)",
    "groww": "INR 499/month + GST flat (Oct 2023 docs — treat as stale until verified)",
    "zerodha": "Personal INR 0 (no market data); Kite Connect INR 500/month (credits offset if brokerage >= INR 500/mo from Nov 2026)",
}


def is_nse_market_hours(now_ist: datetime) -> bool:
    """Return True iff ``now_ist`` falls inside Mon-Fri NSE regular session 09:15-15:30 IST."""
    if now_ist.tzinfo is None:
        raise ValueError("now_ist must be timezone-aware")
    ist = now_ist.astimezone(NSE_TZ)
    if not is_trading_day(Market.NSE, ist.date()):
        return False
    return NSE_OPEN_IST <= ist.time() <= NSE_CLOSE_IST


@dataclass(frozen=True)
class NseBrokerCredentials:
    """Separate gitignored OPTIONS_NSE_* read-only data credentials (never touches legacy keys)."""

    upstox_access_token: str | None = field(default=None, repr=False)
    groww_access_token: str | None = field(default=None, repr=False)
    zerodha_api_key: str | None = field(default=None, repr=False)
    zerodha_access_token: str | None = field(default=None, repr=False)


def load_nse_credentials(
    *,
    env: Mapping[str, str] | None = None,
    env_file: Path | str | None = ".env",
) -> NseBrokerCredentials:
    """Load OPTIONS_NSE_* broker keys from env / local gitignored .env without side effects."""
    merged: dict[str, str] = {}
    if env is None:
        if env_file is not None:
            merged.update(_parse_dotenv(Path(env_file)))
        merged.update(os.environ)
    else:
        merged.update(env)

    def _clean(k: str) -> str | None:
        v = merged.get(k)
        if v is None:
            return None
        s = v.strip()
        return s if s else None

    return NseBrokerCredentials(
        upstox_access_token=_clean("OPTIONS_NSE_UPSTOX_ACCESS_TOKEN"),
        groww_access_token=_clean("OPTIONS_NSE_GROWW_ACCESS_TOKEN"),
        zerodha_api_key=_clean("OPTIONS_NSE_ZERODHA_API_KEY"),
        zerodha_access_token=_clean("OPTIONS_NSE_ZERODHA_ACCESS_TOKEN"),
    )


def _classify_float(mapping: Mapping[str, Any] | None, keys: Sequence[str]) -> tuple[float | None, str]:
    """Return (float_value, 'PRESENT'|'ABSENT_IN_RESPONSE'|'PARSE_FAILED')."""
    if not isinstance(mapping, Mapping):
        return None, "ABSENT_IN_RESPONSE"
    found_key = False
    for k in keys:
        if k in mapping:
            found_key = True
            raw = mapping[k]
            if raw is None or isinstance(raw, bool):
                continue
            try:
                val = float(raw)
                if math.isfinite(val):
                    return val, "PRESENT"
            except (TypeError, ValueError):
                return None, "PARSE_FAILED"
    return (None, "PARSE_FAILED") if found_key else (None, "ABSENT_IN_RESPONSE")


def _classify_str_ts(mapping: Mapping[str, Any] | None, keys: Sequence[str]) -> tuple[str | None, str]:
    if not isinstance(mapping, Mapping):
        return None, "ABSENT_IN_RESPONSE"
    found_key = False
    for k in keys:
        if k in mapping:
            found_key = True
            raw = mapping[k]
            if raw is None:
                continue
            s = str(raw).strip()
            if s:
                return s, "PRESENT"
    return (None, "PARSE_FAILED") if found_key else (None, "ABSENT_IN_RESPONSE")


@dataclass(frozen=True)
class NormalizedOptionQuote:
    """Common normalized quote schema emitted by every N0 broker adapter."""

    broker: str
    symbol: str
    instrument_kind: str  # "index_option" or "stock_option"
    bid: float | None
    ask: float | None
    bid_size: float | None
    ask_size: float | None
    quote_ts: str | None
    open_interest: float | None
    volume: float | None
    iv: float | None
    greeks: dict[str, float | None] | None
    field_status: dict[str, str]  # field -> PRESENT | ABSENT_IN_RESPONSE | PARSE_FAILED

    def to_dict(self) -> dict[str, Any]:
        return {
            "broker": self.broker,
            "symbol": self.symbol,
            "instrument_kind": self.instrument_kind,
            "bid": self.bid,
            "ask": self.ask,
            "bid_size": self.bid_size,
            "ask_size": self.ask_size,
            "quote_ts": self.quote_ts,
            "open_interest": self.open_interest,
            "volume": self.volume,
            "iv": self.iv,
            "greeks": self.greeks,
            "field_status": dict(self.field_status),
        }


def aggregate_field_diagnostics(quotes: Sequence[NormalizedOptionQuote]) -> dict[str, dict[str, int]]:
    """Aggregate PRESENT / ABSENT_IN_RESPONSE / PARSE_FAILED counts across normalized quotes."""
    agg: dict[str, dict[str, int]] = {
        f: {"PRESENT": 0, "ABSENT_IN_RESPONSE": 0, "PARSE_FAILED": 0}
        for f in REQUIRED_QUOTE_FIELDS
    }
    for q in quotes:
        for f in REQUIRED_QUOTE_FIELDS:
            st = q.field_status.get(f, "ABSENT_IN_RESPONSE")
            if st not in agg[f]:
                st = "PARSE_FAILED"
            agg[f][st] += 1
    return agg


class NseBrokerAdapter(ABC):
    """Unified read-only market-data probe adapter interface for N0."""

    broker_name: str

    def __init__(self, client: GuardedNseDataHttpClient) -> None:
        self.client = client

    @abstractmethod
    def has_credentials(self, creds: NseBrokerCredentials) -> bool:
        ...

    @abstractmethod
    def credential_env_hint(self) -> str:
        ...

    def discover_active_option_contracts(
        self,
        creds: NseBrokerCredentials,
        *,
        as_of_date: date,
        index_underlying: str = "NSE_INDEX|Nifty 50",
        stock_underlying: str = "NSE_EQ|INE002A01018",
    ) -> tuple[str | None, str | None, date | None]:
        """Optional read-only discovery of active (index_opt_key, stock_opt_key, nearest_expiry)."""
        return None, None, None

    def fetch_single_quote(
        self,
        creds: NseBrokerCredentials,
        symbol: str,
    ) -> tuple[NormalizedOptionQuote | None, HttpResponse | None]:
        """Fetch one live top-of-book quote for Criterion 7 stability & Criterion 8 pairing."""
        quotes, _ = self.probe_live_quotes(creds, index_symbol=symbol, stock_symbol=symbol)
        return (quotes[0] if quotes else None), None

    @abstractmethod
    def probe_live_quotes(
        self,
        creds: NseBrokerCredentials,
        *,
        index_symbol: str,
        stock_symbol: str,
    ) -> tuple[list[NormalizedOptionQuote], dict[str, Any]]:
        """Criterion 1: top-of-book bid/ask, sizes, timestamps for index & stock options."""

    @abstractmethod
    def probe_option_chain(
        self,
        creds: NseBrokerCredentials,
        *,
        underlying_key: str,
        expiry_date: date,
    ) -> tuple[list[NormalizedOptionQuote], dict[str, Any]]:
        """Criterion 2: option chain/snapshot with OI, volume, IV/Greeks."""

    @abstractmethod
    def probe_ws_and_rate_limits(
        self,
        creds: NseBrokerCredentials,
    ) -> dict[str, Any]:
        """Criterion 3: read-only market-data WS auth & polite REST rate-limit headers."""

    @abstractmethod
    def probe_historical_and_expired(
        self,
        creds: NseBrokerCredentials,
        *,
        sample_instrument_key: str,
        underlying_key: str,
        as_of_date: date,
    ) -> dict[str, Any]:
        """Criterion 4: historical option bars, depth, and expired contracts."""


class UpstoxDataAdapter(NseBrokerAdapter):
    """Read-only Upstox API v2/v3 market-data adapter (verify exact v2/v3 paths against live HTTP).

    Endpoints used (read-only market-data GET ONLY):
    - ``https://api.upstox.com/v2/market-quote/quotes``
    - ``https://api.upstox.com/v2/option/chain``
    - ``https://api.upstox.com/v3/feed/market-data-feed/authorize``
    - ``https://api.upstox.com/v2/historical-candle/{instrument_key}/1minute/{to}/{from}``
    - ``https://api.upstox.com/v2/expired-instruments/expiries`` (unverified path; logs verbatim HTTP status)
    """

    broker_name = "upstox"
    BASE_URL = "https://api.upstox.com"

    def has_credentials(self, creds: NseBrokerCredentials) -> bool:
        return bool(creds.upstox_access_token)

    def credential_env_hint(self) -> str:
        return "OPTIONS_NSE_UPSTOX_ACCESS_TOKEN"

    def _headers(self, creds: NseBrokerCredentials) -> dict[str, str]:
        return {
            "Accept": "application/json",
            "Authorization": f"Bearer {creds.upstox_access_token or ''}",
            "User-Agent": "options-n0-probe/1.0",
        }

    def discover_active_option_contracts(
        self,
        creds: NseBrokerCredentials,
        *,
        as_of_date: date,
        index_underlying: str = "NSE_INDEX|Nifty 50",
        stock_underlying: str = "NSE_EQ|INE002A01018",
    ) -> tuple[str | None, str | None, date | None]:
        """Auto-discover active NIFTY & RELIANCE option instrument keys via GET /v2/option/contract."""

        def _pick_contract(underlying: str) -> tuple[str | None, date | None]:
            resp = self.client.get(
                f"{self.BASE_URL}/v2/option/contract",
                headers=self._headers(creds),
                params={"instrument_key": underlying},
            )
            data = resp.json_body.get("data") if isinstance(resp.json_body, Mapping) else None
            if not isinstance(data, list) or not data:
                return None, None
            cands: list[tuple[date, float, str]] = []
            for item in data:
                if not isinstance(item, Mapping):
                    continue
                if str(item.get("instrument_type", "")).upper() != "CE":
                    continue
                exp_s = str(item.get("expiry", "")).strip()
                ik = str(item.get("instrument_key", "")).strip()
                if not exp_s or not ik:
                    continue
                try:
                    exp_d = date.fromisoformat(exp_s[:10])
                    st = float(item.get("strike_price", 0.0))
                except (ValueError, TypeError):
                    continue
                if exp_d >= as_of_date:
                    cands.append((exp_d, st, ik))
            if not cands:
                return None, None
            nearest_exp = min(c[0] for c in cands)
            same_exp = sorted((c for c in cands if c[0] == nearest_exp), key=lambda x: x[1])
            mid_item = same_exp[len(same_exp) // 2]
            return mid_item[2], nearest_exp

        idx_key, idx_exp = _pick_contract(index_underlying)
        stk_key, _ = _pick_contract(stock_underlying)
        return idx_key, stk_key, idx_exp

    def fetch_single_quote(
        self,
        creds: NseBrokerCredentials,
        symbol: str,
    ) -> tuple[NormalizedOptionQuote | None, HttpResponse | None]:
        resp = self.client.get(
            f"{self.BASE_URL}/v2/market-quote/quotes",
            headers=self._headers(creds),
            params={"instrument_key": symbol},
        )
        data = resp.json_body.get("data") if isinstance(resp.json_body, Mapping) else {}
        if not isinstance(data, Mapping):
            data = {}
        by_token = {
            str(v.get("instrument_token", k)): v
            for k, v in data.items()
            if isinstance(v, Mapping)
        }
        payload = by_token.get(symbol) or data.get(symbol)
        if payload is None and len(data) == 1:
            payload = next(iter(data.values()))
        return self._parse_upstox_quote(symbol, "option", payload if isinstance(payload, Mapping) else None), resp

    @staticmethod
    def _parse_upstox_quote(symbol: str, kind: str, payload: Mapping[str, Any] | None) -> NormalizedOptionQuote:
        body = payload if isinstance(payload, Mapping) else {}
        depth = body.get("depth") if isinstance(body.get("depth"), Mapping) else {}
        buys = depth.get("buy") if isinstance(depth.get("buy"), list) else []
        sells = depth.get("sell") if isinstance(depth.get("sell"), list) else []
        top_buy = buys[0] if buys and isinstance(buys[0], Mapping) else None
        top_sell = sells[0] if sells and isinstance(sells[0], Mapping) else None

        bid, bid_st = _classify_float(top_buy, ("price",))
        ask, ask_st = _classify_float(top_sell, ("price",))
        bs, bs_st = _classify_float(top_buy, ("quantity", "qty"))
        as_, as_st = _classify_float(top_sell, ("quantity", "qty"))
        qts, ts_st = _classify_str_ts(body, ("timestamp", "last_trade_time"))
        oi, oi_st = _classify_float(body, ("oi", "open_interest"))
        vol, vol_st = _classify_float(body, ("volume",))
        iv, iv_st = _classify_float(body, ("iv", "implied_volatility"))

        gr_raw = body.get("option_greeks") or body.get("greeks")
        greeks: dict[str, float | None] | None = None
        if isinstance(gr_raw, Mapping) and gr_raw:
            d, _ = _classify_float(gr_raw, ("delta",))
            g, _ = _classify_float(gr_raw, ("gamma",))
            th, _ = _classify_float(gr_raw, ("theta",))
            v, _ = _classify_float(gr_raw, ("vega",))
            if any(x is not None for x in (d, g, th, v)):
                greeks = {"delta": d, "gamma": g, "theta": th, "vega": v}
                gr_st = "PRESENT"
            else:
                gr_st = "PARSE_FAILED"
        elif "option_greeks" in body or "greeks" in body:
            gr_st = "PARSE_FAILED"
        else:
            gr_st = "ABSENT_IN_RESPONSE"

        return NormalizedOptionQuote(
            broker="upstox",
            symbol=symbol,
            instrument_kind=kind,
            bid=bid,
            ask=ask,
            bid_size=bs,
            ask_size=as_,
            quote_ts=qts,
            open_interest=oi,
            volume=vol,
            iv=iv,
            greeks=greeks,
            field_status={
                "bid": bid_st,
                "ask": ask_st,
                "bid_size": bs_st,
                "ask_size": as_st,
                "quote_ts": ts_st,
                "open_interest": oi_st,
                "volume": vol_st,
                "iv": iv_st,
                "greeks": gr_st,
            },
        )

    def probe_live_quotes(
        self,
        creds: NseBrokerCredentials,
        *,
        index_symbol: str,
        stock_symbol: str,
    ) -> tuple[list[NormalizedOptionQuote], dict[str, Any]]:
        keys = f"{index_symbol},{stock_symbol}"
        resp = self.client.get(
            f"{self.BASE_URL}/v2/market-quote/quotes",
            headers=self._headers(creds),
            params={"instrument_key": keys},
        )
        data = resp.json_body.get("data") if isinstance(resp.json_body, Mapping) else {}
        if not isinstance(data, Mapping):
            data = {}
        by_token = {
            str(v.get("instrument_token", k)): v
            for k, v in data.items()
            if isinstance(v, Mapping)
        }
        quotes = [
            self._parse_upstox_quote(index_symbol, "index_option", by_token.get(index_symbol) or data.get(index_symbol)),
            self._parse_upstox_quote(stock_symbol, "stock_option", by_token.get(stock_symbol) or data.get(stock_symbol)),
        ]
        meta = {
            "http_status": resp.status,
            "error": resp.error,
            "static_ip_header_or_error": resp.error if (resp.status in {401, 403}) else None,
        }
        return quotes, meta

    def probe_option_chain(
        self,
        creds: NseBrokerCredentials,
        *,
        underlying_key: str,
        expiry_date: date,
    ) -> tuple[list[NormalizedOptionQuote], dict[str, Any]]:
        resp = self.client.get(
            f"{self.BASE_URL}/v2/option/chain",
            headers=self._headers(creds),
            params={
                "instrument_key": underlying_key,
                "expiry_date": expiry_date.isoformat(),
            },
        )
        rows = resp.json_body.get("data") if isinstance(resp.json_body, Mapping) else []
        quotes: list[NormalizedOptionQuote] = []
        if isinstance(rows, list):
            for strike_row in rows[:6]:
                if not isinstance(strike_row, Mapping):
                    continue
                for leg_key in ("call_options", "put_options"):
                    leg = strike_row.get(leg_key)
                    if not isinstance(leg, Mapping):
                        continue
                    md = leg.get("market_data") if isinstance(leg.get("market_data"), Mapping) else {}
                    gr = leg.get("option_greeks") if isinstance(leg.get("option_greeks"), Mapping) else None
                    sym = str(leg.get("instrument_key", f"{underlying_key}:{leg_key}"))
                    # Map option chain market_data into normalized quote
                    bid, bid_st = _classify_float(md, ("bid_price",))
                    ask, ask_st = _classify_float(md, ("ask_price",))
                    bs, bs_st = _classify_float(md, ("bid_qty",))
                    as_, as_st = _classify_float(md, ("ask_qty",))
                    qts, ts_st = _classify_str_ts(md, ("timestamp", "ltt"))
                    oi, oi_st = _classify_float(md, ("oi",))
                    vol, vol_st = _classify_float(md, ("volume",))
                    iv, iv_st = _classify_float(gr, ("iv",))
                    greeks_dict = None
                    if isinstance(gr, Mapping) and gr:
                        d, _ = _classify_float(gr, ("delta",))
                        g, _ = _classify_float(gr, ("gamma",))
                        th, _ = _classify_float(gr, ("theta",))
                        v, _ = _classify_float(gr, ("vega",))
                        if any(x is not None for x in (d, g, th, v)):
                            greeks_dict = {"delta": d, "gamma": g, "theta": th, "vega": v}
                            gr_st = "PRESENT"
                        else:
                            gr_st = "PARSE_FAILED"
                    else:
                        gr_st = "ABSENT_IN_RESPONSE"
                    quotes.append(
                        NormalizedOptionQuote(
                            broker="upstox",
                            symbol=sym,
                            instrument_kind="index_option",
                            bid=bid,
                            ask=ask,
                            bid_size=bs,
                            ask_size=as_,
                            quote_ts=qts,
                            open_interest=oi,
                            volume=vol,
                            iv=iv,
                            greeks=greeks_dict,
                            field_status={
                                "bid": bid_st,
                                "ask": ask_st,
                                "bid_size": bs_st,
                                "ask_size": as_st,
                                "quote_ts": ts_st,
                                "open_interest": oi_st,
                                "volume": vol_st,
                                "iv": iv_st,
                                "greeks": gr_st,
                            },
                        )
                    )
        return quotes, {"http_status": resp.status, "error": resp.error, "rows_parsed": len(quotes)}

    def probe_ws_and_rate_limits(self, creds: NseBrokerCredentials) -> dict[str, Any]:
        resp = self.client.get(
            f"{self.BASE_URL}/v3/feed/market-data-feed/authorize",
            headers=self._headers(creds),
        )
        ws_url_present = bool(
            isinstance(resp.json_body, Mapping)
            and isinstance(resp.json_body.get("data"), Mapping)
            and resp.json_body["data"].get("authorized_redirect_uri")
        )
        return {
            "ws_authorize_http_status": resp.status,
            "ws_authorized_uri_present": ws_url_present,
            "rate_limit_headers": {
                k: v for k, v in resp.headers.items() if "rate" in k.lower() or "limit" in k.lower()
            },
            "error": resp.error,
        }

    def probe_historical_and_expired(
        self,
        creds: NseBrokerCredentials,
        *,
        sample_instrument_key: str,
        underlying_key: str,
        as_of_date: date,
    ) -> dict[str, Any]:
        to_d = as_of_date.isoformat()
        from_d = (as_of_date - timedelta(days=5)).isoformat()
        enc_key = url_quote(sample_instrument_key, safe="")
        hist_resp = self.client.get(
            f"{self.BASE_URL}/v2/historical-candle/{enc_key}/1minute/{to_d}/{from_d}",
            headers=self._headers(creds),
        )
        candles = []
        if isinstance(hist_resp.json_body, Mapping) and isinstance(hist_resp.json_body.get("data"), Mapping):
            raw_c = hist_resp.json_body["data"].get("candles")
            if isinstance(raw_c, list):
                candles = raw_c

        exp_resp = self.client.get(
            f"{self.BASE_URL}/v2/expired-instruments/expiries",
            headers=self._headers(creds),
            params={"instrument_key": underlying_key},
        )
        exp_data = exp_resp.json_body.get("data") if isinstance(exp_resp.json_body, Mapping) else None
        return {
            "historical_bars_http_status": hist_resp.status,
            "historical_bars_count": len(candles),
            "historical_depth_available": False,  # OHLCV candles do not include L1 bid/ask depth
            "expired_contracts_http_status": exp_resp.status,
            "expired_contracts_count": len(exp_data) if isinstance(exp_data, list) else 0,
            "expired_contracts_error": exp_resp.error,
        }


class GrowwDataAdapter(NseBrokerAdapter):
    """Read-only Groww market-data adapter (verify endpoint paths against current Groww API docs)."""

    broker_name = "groww"
    BASE_URL = "https://api.groww.in"

    def has_credentials(self, creds: NseBrokerCredentials) -> bool:
        return bool(creds.groww_access_token)

    def credential_env_hint(self) -> str:
        return "OPTIONS_NSE_GROWW_ACCESS_TOKEN"

    def _headers(self, creds: NseBrokerCredentials) -> dict[str, str]:
        return {
            "Accept": "application/json",
            "Authorization": f"Bearer {creds.groww_access_token or ''}",
            "X-API-VERSION": "1.0",
            "User-Agent": "options-n0-probe/1.0",
        }

    @staticmethod
    def _parse_groww_quote(symbol: str, kind: str, body: Mapping[str, Any] | None) -> NormalizedOptionQuote:
        p = body.get("payload") if (isinstance(body, Mapping) and isinstance(body.get("payload"), Mapping)) else (body if isinstance(body, Mapping) else {})
        depth = p.get("depth") if isinstance(p.get("depth"), Mapping) else {}
        buys = depth.get("buy") if isinstance(depth.get("buy"), list) else []
        sells = depth.get("sell") if isinstance(depth.get("sell"), list) else []
        tb = buys[0] if buys and isinstance(buys[0], Mapping) else p
        ts = sells[0] if sells and isinstance(sells[0], Mapping) else p

        bid, bid_st = _classify_float(tb, ("price", "bid_price", "bid"))
        ask, ask_st = _classify_float(ts, ("price", "ask_price", "ask"))
        bs, bs_st = _classify_float(tb, ("quantity", "bid_qty"))
        as_, as_st = _classify_float(ts, ("quantity", "ask_qty"))
        qts, ts_st = _classify_str_ts(p, ("timestamp", "last_trade_time"))
        oi, oi_st = _classify_float(p, ("open_interest", "oi"))
        vol, vol_st = _classify_float(p, ("volume",))
        iv, iv_st = _classify_float(p, ("implied_volatility", "iv"))
        gr_raw = p.get("greeks")
        greeks = None
        if isinstance(gr_raw, Mapping) and gr_raw:
            d, _ = _classify_float(gr_raw, ("delta",))
            g, _ = _classify_float(gr_raw, ("gamma",))
            th, _ = _classify_float(gr_raw, ("theta",))
            v, _ = _classify_float(gr_raw, ("vega",))
            if any(x is not None for x in (d, g, th, v)):
                greeks = {"delta": d, "gamma": g, "theta": th, "vega": v}
                gr_st = "PRESENT"
            else:
                gr_st = "PARSE_FAILED"
        else:
            gr_st = "ABSENT_IN_RESPONSE"

        return NormalizedOptionQuote(
            broker="groww",
            symbol=symbol,
            instrument_kind=kind,
            bid=bid,
            ask=ask,
            bid_size=bs,
            ask_size=as_,
            quote_ts=qts,
            open_interest=oi,
            volume=vol,
            iv=iv,
            greeks=greeks,
            field_status={
                "bid": bid_st,
                "ask": ask_st,
                "bid_size": bs_st,
                "ask_size": as_st,
                "quote_ts": ts_st,
                "open_interest": oi_st,
                "volume": vol_st,
                "iv": iv_st,
                "greeks": gr_st,
            },
        )

    def probe_live_quotes(
        self,
        creds: NseBrokerCredentials,
        *,
        index_symbol: str,
        stock_symbol: str,
    ) -> tuple[list[NormalizedOptionQuote], dict[str, Any]]:
        quotes: list[NormalizedOptionQuote] = []
        statuses: list[int | None] = []
        errors: list[str] = []
        for sym, kind in ((index_symbol, "index_option"), (stock_symbol, "stock_option")):
            resp = self.client.get(
                f"{self.BASE_URL}/v1/live-data/quote",
                headers=self._headers(creds),
                params={"exchange": "NSE", "segment": "FNO", "trading_symbol": sym},
            )
            statuses.append(resp.status)
            if resp.error:
                errors.append(resp.error)
            quotes.append(self._parse_groww_quote(sym, kind, resp.json_body if isinstance(resp.json_body, Mapping) else None))
        return quotes, {"http_statuses": statuses, "errors": errors}

    def probe_option_chain(
        self,
        creds: NseBrokerCredentials,
        *,
        underlying_key: str,
        expiry_date: date,
    ) -> tuple[list[NormalizedOptionQuote], dict[str, Any]]:
        resp = self.client.get(
            f"{self.BASE_URL}/v1/option-chain/exchange/NSE/underlying/{url_quote(underlying_key, safe='')}",
            headers=self._headers(creds),
            params={"expiry_date": expiry_date.isoformat()},
        )
        quotes: list[NormalizedOptionQuote] = []
        payload = resp.json_body.get("payload") if isinstance(resp.json_body, Mapping) else {}
        strikes = payload.get("strikes") if isinstance(payload, Mapping) else {}
        if isinstance(strikes, Mapping):
            for _st, legs in list(strikes.items())[:3]:
                if not isinstance(legs, Mapping):
                    continue
                for leg_k in ("CE", "PE"):
                    if isinstance(legs.get(leg_k), Mapping):
                        leg = legs[leg_k]
                        quotes.append(self._parse_groww_quote(str(leg.get("trading_symbol", leg_k)), "index_option", leg))
        return quotes, {"http_status": resp.status, "error": resp.error, "rows_parsed": len(quotes)}

    def probe_ws_and_rate_limits(self, creds: NseBrokerCredentials) -> dict[str, Any]:
        return {
            "ws_authorize_http_status": None,
            "ws_authorized_uri_present": False,
            "note": "Verify Groww WebSocket feed endpoint & subscription cap against live API docs",
        }

    def probe_historical_and_expired(
        self,
        creds: NseBrokerCredentials,
        *,
        sample_instrument_key: str,
        underlying_key: str,
        as_of_date: date,
    ) -> dict[str, Any]:
        resp = self.client.get(
            f"{self.BASE_URL}/v1/historical/candle/range",
            headers=self._headers(creds),
            params={
                "exchange": "NSE",
                "segment": "FNO",
                "trading_symbol": sample_instrument_key,
                "start_time": f"{(as_of_date - timedelta(days=5)).isoformat()} 09:15:00",
                "end_time": f"{as_of_date.isoformat()} 15:30:00",
                "interval_in_minutes": "5",
            },
        )
        candles = []
        if isinstance(resp.json_body, Mapping) and isinstance(resp.json_body.get("payload"), Mapping):
            c = resp.json_body["payload"].get("candles")
            if isinstance(c, list):
                candles = c
        return {
            "historical_bars_http_status": resp.status,
            "historical_bars_count": len(candles),
            "historical_depth_available": False,
            "expired_contracts_http_status": None,
            "expired_contracts_count": 0,
            "expired_contracts_error": "Expired-contract endpoint unverified on Groww; check live docs",
        }


class ZerodhaDataAdapter(NseBrokerAdapter):
    """Read-only Zerodha Kite Connect v3 market-data adapter (GET market-data endpoints ONLY)."""

    broker_name = "zerodha"
    BASE_URL = "https://api.kite.trade"

    def has_credentials(self, creds: NseBrokerCredentials) -> bool:
        return bool(creds.zerodha_api_key and creds.zerodha_access_token)

    def credential_env_hint(self) -> str:
        return "OPTIONS_NSE_ZERODHA_API_KEY + OPTIONS_NSE_ZERODHA_ACCESS_TOKEN"

    def _headers(self, creds: NseBrokerCredentials) -> dict[str, str]:
        return {
            "X-Kite-Version": "3",
            "Authorization": f"token {creds.zerodha_api_key or ''}:{creds.zerodha_access_token or ''}",
            "User-Agent": "options-n0-probe/1.0",
        }

    @staticmethod
    def _parse_kite_quote(symbol: str, kind: str, payload: Mapping[str, Any] | None) -> NormalizedOptionQuote:
        body = payload if isinstance(payload, Mapping) else {}
        depth = body.get("depth") if isinstance(body.get("depth"), Mapping) else {}
        buys = depth.get("buy") if isinstance(depth.get("buy"), list) else []
        sells = depth.get("sell") if isinstance(depth.get("sell"), list) else []
        tb = buys[0] if buys and isinstance(buys[0], Mapping) else None
        ts = sells[0] if sells and isinstance(sells[0], Mapping) else None

        bid, bid_st = _classify_float(tb, ("price",))
        ask, ask_st = _classify_float(ts, ("price",))
        bs, bs_st = _classify_float(tb, ("quantity",))
        as_, as_st = _classify_float(ts, ("quantity",))
        qts, ts_st = _classify_str_ts(body, ("timestamp", "last_trade_time"))
        oi, oi_st = _classify_float(body, ("oi",))
        vol, vol_st = _classify_float(body, ("volume",))
        iv, iv_st = _classify_float(body, ("iv", "implied_volatility"))

        return NormalizedOptionQuote(
            broker="zerodha",
            symbol=symbol,
            instrument_kind=kind,
            bid=bid,
            ask=ask,
            bid_size=bs,
            ask_size=as_,
            quote_ts=qts,
            open_interest=oi,
            volume=vol,
            iv=iv,
            greeks=None,
            field_status={
                "bid": bid_st,
                "ask": ask_st,
                "bid_size": bs_st,
                "ask_size": as_st,
                "quote_ts": ts_st,
                "open_interest": oi_st,
                "volume": vol_st,
                "iv": iv_st,
                "greeks": "ABSENT_IN_RESPONSE",
            },
        )

    def probe_live_quotes(
        self,
        creds: NseBrokerCredentials,
        *,
        index_symbol: str,
        stock_symbol: str,
    ) -> tuple[list[NormalizedOptionQuote], dict[str, Any]]:
        resp = self.client.get(
            f"{self.BASE_URL}/quote",
            headers=self._headers(creds),
            params={"i": index_symbol},
        )
        resp2 = self.client.get(
            f"{self.BASE_URL}/quote",
            headers=self._headers(creds),
            params={"i": stock_symbol},
        )
        d1 = resp.json_body.get("data") if isinstance(resp.json_body, Mapping) else {}
        d2 = resp2.json_body.get("data") if isinstance(resp2.json_body, Mapping) else {}
        quotes = [
            self._parse_kite_quote(index_symbol, "index_option", d1.get(index_symbol) if isinstance(d1, Mapping) else None),
            self._parse_kite_quote(stock_symbol, "stock_option", d2.get(stock_symbol) if isinstance(d2, Mapping) else None),
        ]
        return quotes, {"http_statuses": [resp.status, resp2.status], "errors": [resp.error, resp2.error]}

    def probe_option_chain(
        self,
        creds: NseBrokerCredentials,
        *,
        underlying_key: str,
        expiry_date: date,
    ) -> tuple[list[NormalizedOptionQuote], dict[str, Any]]:
        # Kite Connect exposes /instruments/NFO CSV + /quote (no native option-chain-with-Greeks endpoint)
        resp = self.client.get(
            f"{self.BASE_URL}/instruments/NFO",
            headers=self._headers(creds),
        )
        return [], {
            "http_status": resp.status,
            "error": resp.error,
            "note": "Kite Connect has no native option-chain-with-IV/Greeks endpoint; must assemble via /instruments/NFO + /quote and compute IV locally",
        }

    def probe_ws_and_rate_limits(self, creds: NseBrokerCredentials) -> dict[str, Any]:
        return {
            "ws_authorize_http_status": None,
            "ws_authorized_uri_present": False,
            "documented_ceiling": "Kite Ticker documents up to 3,000 instruments per WS connection (verify live)",
        }

    def probe_historical_and_expired(
        self,
        creds: NseBrokerCredentials,
        *,
        sample_instrument_key: str,
        underlying_key: str,
        as_of_date: date,
    ) -> dict[str, Any]:
        resp = self.client.get(
            f"{self.BASE_URL}/instruments/historical/{url_quote(sample_instrument_key, safe='')}/5minute",
            headers=self._headers(creds),
            params={
                "from": (as_of_date - timedelta(days=5)).isoformat(),
                "to": as_of_date.isoformat(),
                "oi": "1",
            },
        )
        candles = []
        if isinstance(resp.json_body, Mapping) and isinstance(resp.json_body.get("data"), Mapping):
            c = resp.json_body["data"].get("candles")
            if isinstance(c, list):
                candles = c
        return {
            "historical_bars_http_status": resp.status,
            "historical_bars_count": len(candles),
            "historical_depth_available": False,
            "expired_contracts_http_status": None,
            "expired_contracts_count": 0,
            "expired_contracts_error": "Kite historical API generally does not retain expired NFO option tokens (verify live)",
        }


def evaluate_criterion1_quotes(quotes: Sequence[NormalizedOptionQuote]) -> tuple[str, str]:
    """Criterion 1: top-of-book bid>0, ask>bid, sizes, timestamps on both index & stock options."""
    if not quotes:
        return "FAIL", "No option quotes returned"
    kinds_ok: set[str] = set()
    for q in quotes:
        if (
            q.bid is not None
            and q.ask is not None
            and q.bid > 0.0
            and q.ask > q.bid
            and q.bid_size is not None
            and q.ask_size is not None
            and q.quote_ts is not None
        ):
            kinds_ok.add(q.instrument_kind)
    diag = aggregate_field_diagnostics(quotes)
    if {"index_option", "stock_option"}.issubset(kinds_ok):
        return "PASS", f"Valid bid/ask/sizes/ts on index & stock options (diag={diag})"
    return "FAIL", f"Missing valid bid/ask/sizes/ts on required kinds (passed_kinds={sorted(kinds_ok)}, diag={diag})"


def evaluate_criterion2_chain(quotes: Sequence[NormalizedOptionQuote]) -> tuple[str, str]:
    """Criterion 2: option chain/snapshot with OI, volume, and IV/Greeks."""
    if not quotes:
        return "FAIL", "No option chain quotes returned"
    diag = aggregate_field_diagnostics(quotes)
    n = len(quotes)
    oi_ok = diag["open_interest"]["PRESENT"] > 0 and diag["open_interest"]["PARSE_FAILED"] == 0
    vol_ok = diag["volume"]["PRESENT"] > 0 and diag["volume"]["PARSE_FAILED"] == 0
    iv_or_gr = diag["iv"]["PRESENT"] > 0 or diag["greeks"]["PRESENT"] > 0
    if oi_ok and vol_ok and iv_or_gr:
        return "PASS", f"OI ({diag['open_interest']['PRESENT']}/{n}), Vol ({diag['volume']['PRESENT']}/{n}), IV ({diag['iv']['PRESENT']}/{n}), Greeks ({diag['greeks']['PRESENT']}/{n})"
    if oi_ok and vol_ok:
        return "PARTIAL", f"OI & Vol present ({n} rows), but native IV/Greeks absent (must compute IV locally)"
    return "FAIL", f"Missing required chain fields (oi={diag['open_interest']}, vol={diag['volume']}, iv={diag['iv']})"


def should_escalate_past_upstox(upstox_report: Mapping[str, Any]) -> bool:
    """Per N0_SPEC.md: run Groww and Zerodha ONLY if Upstox fails any of Criteria 1-5."""
    criteria = upstox_report.get("criteria") or {}
    for cid in ("1_realtime_quotes", "2_option_chain", "3_ws_and_rate_limits", "4_historical_and_expired", "5_auth_and_static_ip"):
        st = str((criteria.get(cid) or {}).get("status", "")).upper()
        if st == "FAIL":
            return True
    return False


def evaluate_nse_quote_accuracy_pairs(
    pair_rows: Sequence[Mapping[str, Any]],
    *,
    max_gap_sec: float = NSE_PAIR_MAX_GAP_SEC,
    min_valid_pairs: int = NSE_PAIR_MIN_VALID,
    tick_size: float = DEFAULT_NSE_TICK_INR,
) -> dict[str, Any]:
    """Criterion 8: paired API vs broker-app accuracy with strict 90s rule (never adjust)."""
    valid_ratios: list[float] = []
    valid_pairs = 0
    excluded_pairs = 0
    outside_gt_1_tick = 0
    evaluated: list[dict[str, Any]] = []

    for row in pair_rows:
        gap = row.get("gap_sec")
        app_b = row.get("app_bid")
        app_a = row.get("app_ask")
        api_b = row.get("api_bid")
        api_a = row.get("api_ask")

        excl_reason: str | None = None
        if api_b is None or api_a is None or app_b is None or app_a is None:
            excl_reason = "missing_quote"
        elif gap is None or float(gap) > max_gap_sec:
            excl_reason = f"gap_gt_{int(max_gap_sec)}s"

        ratio: float | None = None
        outside: bool | None = None
        if excl_reason is None:
            app_sp = float(app_a) - float(app_b)
            api_sp = float(api_a) - float(api_b)
            ratio = (api_sp / app_sp) if app_sp > 0.0 else None
            outside = (
                abs(float(api_b) - float(app_b)) > tick_size + 1e-9
                or abs(float(api_a) - float(app_a)) > tick_size + 1e-9
            )
            valid_pairs += 1
            if ratio is not None:
                valid_ratios.append(ratio)
            if outside:
                outside_gt_1_tick += 1
        else:
            excluded_pairs += 1

        evaluated.append(
            {
                **row,
                "valid": excl_reason is None,
                "exclusion_reason": excl_reason,
                "spread_ratio": ratio,
                "outside_by_gt_1_tick": outside,
            }
        )

    valid_ratios.sort()
    med_ratio = percentile(valid_ratios, 0.50) if valid_ratios else None
    if valid_pairs < min_valid_pairs or med_ratio is None:
        verdict = "INCONCLUSIVE_REPEAT"
    else:
        verdict = "MEASURED"

    return {
        "verdict": verdict,
        "total_rows": len(evaluated),
        "valid_pairs": valid_pairs,
        "excluded_pairs": excluded_pairs,
        "median_spread_ratio": med_ratio,
        "share_outside_by_gt_1_tick": (outside_gt_1_tick / valid_pairs) if valid_pairs > 0 else None,
        "rows": evaluated,
    }


def parse_nse_pair_line(line: str) -> tuple[str, float, float]:
    """Parse ``INSTRUMENT_KEY APP_BID APP_ASK`` for Criterion 8; raise ValueError if malformed."""
    tokens = line.strip().split()
    if len(tokens) != 3:
        raise ValueError(
            "Malformed line: expected 'INSTRUMENT_KEY APP_BID APP_ASK' (e.g. NSE_FO|43210 120.50 121.00)"
        )
    symbol = tokens[0].strip()
    if not symbol:
        raise ValueError("Malformed line: empty instrument key")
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


def _adapter_for_broker(broker: str, client: GuardedNseDataHttpClient) -> NseBrokerAdapter:
    b = broker.strip().lower()
    if b == "upstox":
        return UpstoxDataAdapter(client)
    if b == "groww":
        return GrowwDataAdapter(client)
    if b == "zerodha":
        return ZerodhaDataAdapter(client)
    raise ValueError(f"Unsupported NSE broker {broker!r}; expected upstox, groww, or zerodha")


def run_nse_pair_interactive(
    *,
    broker: str = "upstox",
    pairs_path: Path | None = None,
    flags: OptionsFlags | None = None,
    creds: NseBrokerCredentials | None = None,
    http_client: ReadOnlyHttpClient | None = None,
    input_stream: Any = None,
    output_stream: Any = None,
    now_fn: Callable[[], datetime] | None = None,
) -> list[dict[str, Any]]:
    """Criterion 8 interactive loop: read ``SYMBOL APP_BID APP_ASK``, fetch broker API immediately."""
    assert_no_forbidden_nse_imports()
    cfg = flags or load_flags()
    verify_startup_safety(cfg)
    if not cfg.nse_enabled:
        raise RuntimeError("Blocked: OPTIONS_NSE_ENABLED=false (set OPTIONS_NSE_ENABLED=true)")
    broker_creds = creds or load_nse_credentials()
    adapter = _adapter_for_broker(broker, GuardedNseDataHttpClient(http_client))
    if not adapter.has_credentials(broker_creds):
        raise RuntimeError(f"Missing credentials ({adapter.credential_env_hint()}) for {broker}")

    out_path = pairs_path or Path(f"options/var/nse_pairs_{adapter.broker_name}.jsonl")
    in_io = input_stream if input_stream is not None else sys.stdin
    out_io = output_stream if output_stream is not None else sys.stdout
    clock = now_fn or (lambda: datetime.now(UTC))
    is_tty = bool(hasattr(in_io, "isatty") and in_io.isatty())

    if is_tty:
        out_io.write(
            f"N0 Criterion 8 interactive pairing ({adapter.broker_name}, market-data GET only).\n"
            "Enter: INSTRUMENT_KEY APP_BID APP_ASK  ('q' or Ctrl-D to finish)\n"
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

        app_ts_utc = clock().astimezone(UTC)
        app_ts_ist = app_ts_utc.astimezone(NSE_TZ)
        try:
            symbol, app_bid, app_ask = parse_nse_pair_line(stripped)
        except ValueError as exc:
            out_io.write(f"REJECTED: {exc}\n")
            out_io.flush()
            continue

        api_req_utc = clock().astimezone(UTC)
        q, resp = adapter.fetch_single_quote(broker_creds, symbol)
        gap_sec = abs((api_req_utc - app_ts_utc).total_seconds())
        api_bid = q.bid if q is not None else None
        api_ask = q.ask if q is not None else None
        app_spr = app_ask - app_bid
        api_spr = (api_ask - api_bid) if (api_bid is not None and api_ask is not None) else None
        ratio = (api_spr / app_spr) if (app_spr > 0.0 and api_spr is not None) else None
        valid = api_bid is not None and api_ask is not None and gap_sec <= NSE_PAIR_MAX_GAP_SEC
        excl_reason = (
            None
            if valid
            else ("missing_quote" if (api_bid is None or api_ask is None) else f"gap_gt_{int(NSE_PAIR_MAX_GAP_SEC)}s")
        )

        rec = {
            "broker": adapter.broker_name,
            "symbol": symbol,
            "app_bid": app_bid,
            "app_ask": app_ask,
            "app_spread": app_spr,
            "app_ts_ist": app_ts_ist.isoformat(timespec="seconds"),
            "api_req_ts_ist": api_req_utc.astimezone(NSE_TZ).isoformat(timespec="seconds"),
            "api_req_ts_utc": api_req_utc.isoformat(),
            "api_quote_ts": q.quote_ts if q is not None else None,
            "api_bid": api_bid,
            "api_ask": api_ask,
            "api_spread": api_spr,
            "gap_sec": gap_sec,
            "spread_ratio": ratio,
            "valid": valid,
            "exclusion_reason": excl_reason,
            "http_status": resp.status if resp is not None else None,
        }
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with out_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec) + "\n")
            fh.flush()
        recorded.append(rec)

        lbl = "VALID" if valid else f"INVALID ({excl_reason})"
        api_ba = f"{api_bid:.2f}/{api_ask:.2f}" if (api_bid is not None and api_ask is not None) else "N/A"
        ratio_s = f"{ratio:.2f}x" if ratio is not None else "N/A"
        out_io.write(
            f"[{lbl}] {symbol} | app={app_bid:.2f}/{app_ask:.2f} | api={api_ba} | "
            f"gap={gap_sec:.2f}s | ratio={ratio_s} | req_ist={rec['api_req_ts_ist']}\n"
        )
        out_io.flush()
    return recorded


def summarize_nse_pairs_jsonl(pairs_path: Path) -> dict[str, Any]:
    """Mechanically summarize Criterion 8 pairs JSONL using the 90-second rule (no adjusting)."""
    rows: list[dict[str, Any]] = []
    if pairs_path.is_file():
        for raw_line in pairs_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if line:
                rows.append(json.loads(line))
    summary = evaluate_nse_quote_accuracy_pairs(rows)
    summary["pairs_path"] = str(pairs_path)
    return summary


def format_nse_pairs_summary(summary: Mapping[str, Any]) -> str:
    med_s = f"{summary['median_spread_ratio']:.2f}x" if summary.get("median_spread_ratio") is not None else "N/A"
    out_s = (
        f"{summary['share_outside_by_gt_1_tick'] * 100.0:.1f}%"
        if summary.get("share_outside_by_gt_1_tick") is not None
        else "N/A"
    )
    lines = [
        "=== N0 Criterion 8: NSE Broker API vs App Paired Accuracy ===",
        f"Pairs file            : {summary.get('pairs_path', 'N/A')}",
        f"Valid pairs (<=90s)   : {summary['valid_pairs']} (excluded: {summary['excluded_pairs']})",
        f"Median spread ratio   : {med_s} (API / app)",
        f"Outside > 1 tick (0.05): {out_s}",
        f"Verdict               : {summary['verdict']}",
        "",
        "| Symbol | App Bid/Ask | API Bid/Ask | Gap (s) | Ratio | Outside >1 Tick | Valid |",
        "|---|---|---|---:|---:|---|---|",
    ]
    for r in summary.get("rows", []):
        app_ba = f"{r['app_bid']:.2f}/{r['app_ask']:.2f}" if (r.get("app_bid") is not None and r.get("app_ask") is not None) else "N/A"
        api_ba = f"{r['api_bid']:.2f}/{r['api_ask']:.2f}" if (r.get("api_bid") is not None and r.get("api_ask") is not None) else "N/A"
        gap_s = f"{float(r['gap_sec']):.2f}s" if r.get("gap_sec") is not None else "N/A"
        rat_s = f"{float(r['spread_ratio']):.2f}x" if r.get("spread_ratio") is not None else "N/A"
        val_s = "VALID" if r.get("valid") else f"EXCLUDED ({r.get('exclusion_reason')})"
        lines.append(f"| `{r.get('symbol')}` | {app_ba} | {api_ba} | {gap_s} | {rat_s} | `{r.get('outside_by_gt_1_tick')}` | {val_s} |")
    return "\n".join(lines)


def score_nse_stability_report(stab: Mapping[str, Any]) -> tuple[str, str]:
    """Mechanically score Criterion 7 stability JSON (full NSE session 09:15-15:30 IST)."""
    total = int(stab.get("total_checks") or 0)
    ok = int(stab.get("successful_checks") or 0)
    unrec = int(stab.get("unrecovered_drops") or 0)
    max_gap = float(stab.get("max_gap_sec") or 0.0)
    full_sess = bool(stab.get("full_session_covered"))
    uptime = (ok / total) if total > 0 else 0.0
    ev = (
        f"checks={ok}/{total} (uptime={uptime * 100.0:.1f}%), "
        f"disconnects={stab.get('disconnect_events', 0)}, recovered={stab.get('recovered_events', 0)}, "
        f"unrecovered={unrec}, max_gap={max_gap:.1f}s, full_session={full_sess}"
    )
    if total == 0:
        return "BLOCKED", "No stability checks recorded"
    if unrec > 0 or uptime < 0.95:
        return "FAIL", ev
    if full_sess and uptime >= 0.99:
        return "PASS", ev
    return "PARTIAL", f"{ev} (partial session only — full 09:15-15:30 IST required for PASS)"


def run_nse_session_stability_test(
    *,
    broker: str = "upstox",
    symbol: str | None = None,
    interval_sec: float = 60.0,
    max_polls: int | None = None,
    out_path: Path | None = None,
    flags: OptionsFlags | None = None,
    creds: NseBrokerCredentials | None = None,
    http_client: ReadOnlyHttpClient | None = None,
    now_fn: Callable[[], datetime] | None = None,
    sleeper: Callable[[float], None] | None = None,
) -> dict[str, Any]:
    """Criterion 7: poll read-only market data across NSE session (09:15-15:30 IST), logging drops & reconnects."""
    assert_no_forbidden_nse_imports()
    cfg = flags or load_flags()
    verify_startup_safety(cfg)
    if not cfg.nse_enabled:
        raise RuntimeError("Blocked: OPTIONS_NSE_ENABLED=false (set OPTIONS_NSE_ENABLED=true)")
    broker_creds = creds or load_nse_credentials()
    adapter = _adapter_for_broker(broker, GuardedNseDataHttpClient(http_client))
    if not adapter.has_credentials(broker_creds):
        raise RuntimeError(f"Missing credentials ({adapter.credential_env_hint()}) for {broker}")

    clock = now_fn or (lambda: datetime.now(UTC))
    sleep_fn = sleeper or time_mod.sleep
    start_ist = clock().astimezone(NSE_TZ)
    target_sym = symbol
    if not target_sym:
        disc_idx, _, _ = adapter.discover_active_option_contracts(broker_creds, as_of_date=start_ist.date())
        target_sym = disc_idx or "NSE_FO|NIFTY_SAMPLE"

    total_checks = 0
    ok_checks = 0
    disconnect_events = 0
    recovered_events = 0
    in_drop = False
    drop_started_utc: datetime | None = None
    max_gap_sec = 0.0
    first_ok_ist: datetime | None = None
    last_ok_ist: datetime | None = None

    while True:
        now_utc = clock().astimezone(UTC)
        now_ist = now_utc.astimezone(NSE_TZ)
        if not is_nse_market_hours(now_ist):
            break
        total_checks += 1
        q, resp = adapter.fetch_single_quote(broker_creds, target_sym)
        healthy = bool(
            q is not None
            and q.bid is not None
            and q.ask is not None
            and (resp is None or resp.status == 200)
        )
        if healthy:
            ok_checks += 1
            if first_ok_ist is None:
                first_ok_ist = now_ist
            last_ok_ist = now_ist
            if in_drop and drop_started_utc is not None:
                gap = (now_utc - drop_started_utc).total_seconds()
                max_gap_sec = max(max_gap_sec, gap)
                recovered_events += 1
                in_drop = False
                drop_started_utc = None
        else:
            if not in_drop:
                disconnect_events += 1
                in_drop = True
                drop_started_utc = now_utc

        if max_polls is not None and total_checks >= max_polls:
            break
        sleep_fn(interval_sec)

    end_utc = clock().astimezone(UTC)
    if in_drop and drop_started_utc is not None:
        max_gap_sec = max(max_gap_sec, (end_utc - drop_started_utc).total_seconds())
    unrecovered = disconnect_events - recovered_events
    full_session = bool(
        first_ok_ist is not None
        and last_ok_ist is not None
        and first_ok_ist.time() <= time(9, 25)
        and last_ok_ist.time() >= time(15, 20)
    )
    report = {
        "broker": adapter.broker_name,
        "symbol": target_sym,
        "session_date_ist": start_ist.date().isoformat(),
        "started_ist": start_ist.isoformat(timespec="seconds"),
        "ended_ist": end_utc.astimezone(NSE_TZ).isoformat(timespec="seconds"),
        "interval_sec": interval_sec,
        "total_checks": total_checks,
        "successful_checks": ok_checks,
        "uptime_pct": (ok_checks / total_checks) if total_checks > 0 else 0.0,
        "disconnect_events": disconnect_events,
        "recovered_events": recovered_events,
        "unrecovered_drops": unrecovered,
        "max_gap_sec": max_gap_sec,
        "full_session_covered": full_session,
    }
    st, ev = score_nse_stability_report(report)
    report["status"] = st
    report["evidence"] = ev

    dest = out_path or Path(f"options/var/nse_stability_{adapter.broker_name}.json")
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def probe_single_broker(
    adapter: NseBrokerAdapter,
    *,
    flags: OptionsFlags,
    creds: NseBrokerCredentials,
    now_ist: datetime | None = None,
    raw_dir: Path = DEFAULT_N0_RAW_DIR,
    index_symbol: str | None = None,
    stock_symbol: str | None = None,
    underlying_key: str = "NSE_INDEX|Nifty 50",
    expiry_date: date | None = None,
    stability_file: Path | None = None,
    pairs_file: Path | None = None,
) -> dict[str, Any]:
    """Run N0 read-only probe for one broker adapter using identical normalized output schema."""
    assert_no_forbidden_nse_imports()
    verify_startup_safety(flags)

    ist_now = (now_ist or datetime.now(NSE_TZ)).astimezone(NSE_TZ)
    in_hours = is_nse_market_hours(ist_now)
    broker = adapter.broker_name
    base_cost = BROKER_COST_BASELINE.get(broker, "Verify against official pricing page")

    if not flags.nse_enabled:
        blocker = "Blocked: OPTIONS_NSE_ENABLED=false (set OPTIONS_NSE_ENABLED=true to run N0 probe)"
        return _blocked_broker_report(broker, ist_now, in_hours, blocker, base_cost)

    if not in_hours:
        blocker = (
            f"Outside NSE regular market hours (Mon-Fri 09:15-15:30 IST); "
            f"run_ts_ist={ist_now.isoformat()}. Off-hours data is never judged."
        )
        return _blocked_broker_report(broker, ist_now, in_hours, blocker, base_cost)

    if not adapter.has_credentials(creds):
        blocker = f"Missing credentials ({adapter.credential_env_hint()}) in local gitignored .env"
        return _blocked_broker_report(broker, ist_now, in_hours, blocker, base_cost)

    # Record redacted raw dumps into gitignored options/nse/research/reports/raw/<broker>/
    recorder = RawRecordingHttpClient(adapter.client, raw_dir=raw_dir / broker)
    adapter_with_rec = adapter.__class__(GuardedNseDataHttpClient(recorder))

    # Auto-discover live active NIFTY + RELIANCE option keys when caller didn't override
    resolved_idx = index_symbol
    resolved_stk = stock_symbol
    resolved_exp = expiry_date
    if resolved_idx is None or resolved_stk is None or resolved_exp is None:
        disc_idx, disc_stk, disc_exp = adapter_with_rec.discover_active_option_contracts(
            creds, as_of_date=ist_now.date(), index_underlying=underlying_key
        )
        resolved_idx = resolved_idx or disc_idx or "NSE_FO|NIFTY_SAMPLE"
        resolved_stk = resolved_stk or disc_stk or "NSE_FO|RELIANCE_SAMPLE"
        resolved_exp = resolved_exp or disc_exp or (ist_now.date() + timedelta(days=14))

    quotes1, meta1 = adapter_with_rec.probe_live_quotes(
        creds, index_symbol=resolved_idx, stock_symbol=resolved_stk
    )
    c1_st, c1_ev = evaluate_criterion1_quotes(quotes1)

    quotes2, meta2 = adapter_with_rec.probe_option_chain(
        creds, underlying_key=underlying_key, expiry_date=resolved_exp
    )
    c2_st, c2_ev = evaluate_criterion2_chain(quotes2)

    ws_meta = adapter_with_rec.probe_ws_and_rate_limits(creds)
    c3_st = "PASS" if ws_meta.get("ws_authorized_uri_present") else "BLOCKED"
    c3_ev = f"ws_auth={ws_meta}"

    hist_meta = adapter_with_rec.probe_historical_and_expired(
        creds,
        sample_instrument_key=resolved_idx,
        underlying_key=underlying_key,
        as_of_date=ist_now.date(),
    )
    bars_ok = (hist_meta.get("historical_bars_count") or 0) > 0
    exp_ok = (hist_meta.get("expired_contracts_count") or 0) > 0
    if bars_ok and exp_ok:
        c4_st = "PASS"
    elif bars_ok:
        c4_st = "PARTIAL"
    else:
        c4_st = "FAIL"
    c4_ev = f"bars={hist_meta.get('historical_bars_count')} (HTTP {hist_meta.get('historical_bars_http_status')}), depth={hist_meta.get('historical_depth_available')}, expired={hist_meta.get('expired_contracts_count')} (HTTP {hist_meta.get('expired_contracts_http_status')})"

    auth_err = meta1.get("static_ip_header_or_error")
    c5_st = "FAIL" if auth_err else "PARTIAL"
    c5_ev = (
        f"Auth/IP rejection observed: {auth_err}"
        if auth_err
        else "Token accepted on live market-data call; verify daily expiry, unattended EC2 login, and static-IP rule empirically"
    )

    # Criterion 7 (stability artifact if present)
    c7_st, c7_ev = "BLOCKED", "Full-session (09:15-15:30 IST) reconnect test not yet executed (run --stability-run)"
    if stability_file is not None and stability_file.is_file():
        stab_obj = json.loads(stability_file.read_text(encoding="utf-8"))
        c7_st, c7_ev = score_nse_stability_report(stab_obj)

    # Criterion 8 (paired app accuracy artifact if present)
    c8_st, c8_ev = "BLOCKED", "Paired broker-app reading (90s rule, >=8 valid pairs) not yet supplied (run --pair-interactive)"
    if pairs_file is not None and pairs_file.is_file():
        p_summ = summarize_nse_pairs_jsonl(pairs_file)
        if p_summ["verdict"] == "MEASURED":
            c8_st = "PASS"
        else:
            c8_st = "BLOCKED"
        c8_ev = (
            f"verdict={p_summ['verdict']}, valid_pairs={p_summ['valid_pairs']} "
            f"(excluded={p_summ['excluded_pairs']}), median_ratio={p_summ['median_spread_ratio']}, "
            f"outside_gt_1_tick={p_summ['share_outside_by_gt_1_tick']}"
        )

    return {
        "broker": broker,
        "run_ts_ist": ist_now.isoformat(),
        "in_nse_market_hours": in_hours,
        "resolved_contracts": {
            "index_symbol": resolved_idx,
            "stock_symbol": resolved_stk,
            "expiry_date": resolved_exp.isoformat(),
        },
        "raw_files_saved": [str(p) for p in recorder.saved_files],
        "field_diagnostics_quotes": aggregate_field_diagnostics(quotes1),
        "field_diagnostics_chain": aggregate_field_diagnostics(quotes2),
        "criteria": {
            "1_realtime_quotes": {"status": c1_st, "evidence": c1_ev},
            "2_option_chain": {"status": c2_st, "evidence": c2_ev},
            "3_ws_and_rate_limits": {"status": c3_st, "evidence": c3_ev},
            "4_historical_and_expired": {"status": c4_st, "evidence": c4_ev},
            "5_auth_and_static_ip": {"status": c5_st, "evidence": c5_ev},
            "6_cost": {"status": "INFO", "evidence": base_cost},
            "7_session_stability": {"status": c7_st, "evidence": c7_ev},
            "8_quote_accuracy": {"status": c8_st, "evidence": c8_ev},
        },
        "meta": {"quotes": meta1, "chain": meta2, "ws": ws_meta, "historical": hist_meta},
    }


def _blocked_broker_report(
    broker: str,
    ist_now: datetime,
    in_hours: bool,
    blocker: str,
    base_cost: str,
) -> dict[str, Any]:
    return {
        "broker": broker,
        "run_ts_ist": ist_now.isoformat(),
        "in_nse_market_hours": in_hours,
        "raw_files_saved": [],
        "field_diagnostics_quotes": {},
        "field_diagnostics_chain": {},
        "criteria": {
            "1_realtime_quotes": {"status": "BLOCKED", "evidence": blocker},
            "2_option_chain": {"status": "BLOCKED", "evidence": blocker},
            "3_ws_and_rate_limits": {"status": "BLOCKED", "evidence": blocker},
            "4_historical_and_expired": {"status": "BLOCKED", "evidence": blocker},
            "5_auth_and_static_ip": {"status": "BLOCKED", "evidence": blocker},
            "6_cost": {"status": "INFO", "evidence": base_cost},
            "7_session_stability": {"status": "BLOCKED", "evidence": blocker},
            "8_quote_accuracy": {"status": "BLOCKED", "evidence": blocker},
        },
        "meta": {},
    }


def run_n0_bakeoff(
    *,
    flags: OptionsFlags | None = None,
    creds: NseBrokerCredentials | None = None,
    http_client: ReadOnlyHttpClient | None = None,
    now_ist: datetime | None = None,
    raw_dir: Path = DEFAULT_N0_RAW_DIR,
    force_all_brokers: bool = False,
    index_symbol: str | None = None,
    stock_symbol: str | None = None,
    underlying_key: str = "NSE_INDEX|Nifty 50",
    expiry_date: date | None = None,
    stability_file: Path | None = None,
    pairs_file: Path | None = None,
) -> dict[str, Any]:
    """Run N0 bake-off: Upstox first; Groww & Zerodha ONLY if Upstox fails Criteria 1-5."""
    cfg = flags or load_flags()
    broker_creds = creds or load_nse_credentials()
    guarded = GuardedNseDataHttpClient(http_client)

    upstox = probe_single_broker(
        UpstoxDataAdapter(guarded),
        flags=cfg,
        creds=broker_creds,
        now_ist=now_ist,
        raw_dir=raw_dir,
        index_symbol=index_symbol,
        stock_symbol=stock_symbol,
        underlying_key=underlying_key,
        expiry_date=expiry_date,
        stability_file=stability_file,
        pairs_file=pairs_file,
    )
    reports: dict[str, dict[str, Any]] = {"upstox": upstox}

    escalated = force_all_brokers or should_escalate_past_upstox(upstox)
    if escalated:
        reports["groww"] = probe_single_broker(
            GrowwDataAdapter(guarded),
            flags=cfg,
            creds=broker_creds,
            now_ist=now_ist,
            raw_dir=raw_dir,
            index_symbol=index_symbol,
            stock_symbol=stock_symbol,
            underlying_key=underlying_key,
            expiry_date=expiry_date,
        )
        reports["zerodha"] = probe_single_broker(
            ZerodhaDataAdapter(guarded),
            flags=cfg,
            creds=broker_creds,
            now_ist=now_ist,
            raw_dir=raw_dir,
            index_symbol=index_symbol,
            stock_symbol=stock_symbol,
            underlying_key=underlying_key,
            expiry_date=expiry_date,
        )
    else:
        ist_now = (now_ist or datetime.now(NSE_TZ)).astimezone(NSE_TZ)
        skip_reason = "Not run yet: N0_SPEC.md tests Upstox first (INR 0); escalate only if Upstox fails Criteria 1-5."
        reports["groww"] = _blocked_broker_report(
            "groww", ist_now, is_nse_market_hours(ist_now), skip_reason, BROKER_COST_BASELINE["groww"]
        )
        reports["zerodha"] = _blocked_broker_report(
            "zerodha", ist_now, is_nse_market_hours(ist_now), skip_reason, BROKER_COST_BASELINE["zerodha"]
        )

    return {
        "run_ts_ist": upstox["run_ts_ist"],
        "escalated_past_upstox": escalated,
        "brokers": reports,
    }


def render_n0_bakeoff_markdown(bakeoff: Mapping[str, Any]) -> str:
    """Render side-by-side N0 broker bake-off table, per-criterion verdicts, and recommendation."""
    brokers = bakeoff["brokers"]
    up = brokers["upstox"]["criteria"]
    gr = brokers["groww"]["criteria"]
    ze = brokers["zerodha"]["criteria"]

    criterion_labels = [
        ("1_realtime_quotes", "1. Real-time bid/ask (stock & index, ts, sizes)"),
        ("2_option_chain", "2. Option chain / snapshot (OI, volume, IV/Greeks)"),
        ("3_ws_and_rate_limits", "3. WebSocket capacity & REST rate limits"),
        ("4_historical_and_expired", "4. Historical option data (bars, depth, expired)"),
        ("5_auth_and_static_ip", "5. Auth, daily re-login, EC2 & static-IP rule"),
        ("6_cost", "6. Monthly cost & brokerage conditions"),
        ("7_session_stability", "7. Full-session stability (09:15–15:30 IST)"),
        ("8_quote_accuracy", "8. Quote accuracy (paired app reading, 90s rule)"),
    ]

    lines = [
        "# N0 NSE Broker Bake-Off Report",
        "",
        f"- **Generated (IST):** `{bakeoff['run_ts_ist']}`",
        f"- **Escalated past Upstox (Criteria 1–5 failure):** `{bakeoff['escalated_past_upstox']}`",
        "- **Pre-written criteria:** `options/docs/N0_SPEC.md`",
        "- **Scope:** Read-only market-data probing ONLY. No strategy code, no backtests, no returns, no order/GTT/portfolio calls.",
        "",
        "---",
        "",
        "## Side-by-Side Comparison Table",
        "",
        "| Criterion | Upstox (Primary — ₹0) | Groww (Escalation Only) | Zerodha Kite Connect (Escalation Only) |",
        "|---|---|---|---|",
    ]

    for key, label in criterion_labels:
        u_cell = f"`{up[key]['status']}` — {str(up[key]['evidence']).replace('|', '/')}"
        g_cell = f"`{gr[key]['status']}` — {str(gr[key]['evidence']).replace('|', '/')}"
        z_cell = f"`{ze[key]['status']}` — {str(ze[key]['evidence']).replace('|', '/')}"
        lines.append(f"| **{label}** | {u_cell} | {g_cell} | {z_cell} |")

    lines.extend(["", "## One-Line Verdict per Criterion", ""])
    for key, label in criterion_labels:
        lines.append(f"- **{label}:** Upstox=`{up[key]['status']}` | Groww=`{gr[key]['status']}` | Zerodha=`{ze[key]['status']}`")

    up_1_5 = [up[k]["status"] for k, _ in criterion_labels[:5]]
    if all(s == "PASS" for s in up_1_5):
        rec = "Upstox passed Criteria 1–5 at ₹0/month; complete Criteria 7 (full-session stability) and 8 (paired app accuracy) before selecting Upstox and running the H1a-NSE feasibility estimate."
    elif any(s == "FAIL" for s in up_1_5):
        rec = "Upstox failed at least one of Criteria 1–5; review Groww and Zerodha live probe columns above before selecting a paid feed."
    else:
        rec = "PENDING LIVE PROBE: Upstox Criteria 1–5 are currently `BLOCKED` (enable `OPTIONS_NSE_ENABLED=true`, supply `OPTIONS_NSE_UPSTOX_ACCESS_TOKEN` in local `.env`, and run during NSE regular hours 09:15–15:30 IST / 11:45–18:00 SGT). Do not pay for Groww or Zerodha until Upstox is tested live."

    lines.extend(
        [
            "",
            "## Recommendation",
            "",
            f"- **{rec}**",
            "- **Hard Gate:** No NSE strategy code or NSE pre-registration until N0 completes and the owner reviews this bake-off + the subsequent `H1a-NSE` feasibility estimate.",
            "",
        ]
    )
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="N0 Read-Only NSE Broker Market-Data Bake-Off")
    parser.add_argument("--broker", default="upstox", choices=("upstox", "groww", "zerodha"))
    parser.add_argument("--index-symbol", default=None, help="Override active index option key")
    parser.add_argument("--stock-symbol", default=None, help="Override active stock option key")
    parser.add_argument("--underlying-key", default="NSE_INDEX|Nifty 50")
    parser.add_argument("--expiry-date", default=None, help="Override expiry YYYY-MM-DD")
    parser.add_argument("--pair-interactive", action="store_true", help="Criterion 8: interactive app-vs-API pairing (90s rule)")
    parser.add_argument("--pair-summary", action="store_true", help="Criterion 8: mechanical summary of pairs JSONL")
    parser.add_argument("--pairs-file", type=Path, default=None)
    parser.add_argument("--stability-run", action="store_true", help="Criterion 7: NSE session stability & reconnect runner")
    parser.add_argument("--stability-symbol", default=None)
    parser.add_argument("--stability-interval-sec", type=float, default=60.0)
    parser.add_argument("--stability-max-polls", type=int, default=None)
    parser.add_argument("--stability-file", type=Path, default=None)
    parser.add_argument("--raw-dir", type=Path, default=DEFAULT_N0_RAW_DIR)
    parser.add_argument("--output", type=Path, default=DEFAULT_N0_BAKEOFF_DOC)
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--all-brokers", action="store_true", help="Probe all 3 brokers regardless of Upstox outcome")
    args = parser.parse_args(argv)

    if args.pair_interactive:
        run_nse_pair_interactive(broker=args.broker, pairs_path=args.pairs_file)
        return 0

    if args.pair_summary:
        pf = args.pairs_file or Path(f"options/var/nse_pairs_{args.broker}.jsonl")
        print(format_nse_pairs_summary(summarize_nse_pairs_jsonl(pf)))
        return 0

    if args.stability_run:
        rep = run_nse_session_stability_test(
            broker=args.broker,
            symbol=args.stability_symbol,
            interval_sec=args.stability_interval_sec,
            max_polls=args.stability_max_polls,
            out_path=args.stability_file,
        )
        print(json.dumps(rep, indent=2))
        return 0

    exp_d = date.fromisoformat(args.expiry_date) if args.expiry_date else None
    result = run_n0_bakeoff(
        raw_dir=args.raw_dir,
        force_all_brokers=args.all_brokers,
        index_symbol=args.index_symbol,
        stock_symbol=args.stock_symbol,
        underlying_key=args.underlying_key,
        expiry_date=exp_d,
        stability_file=args.stability_file,
        pairs_file=args.pairs_file,
    )
    md = render_n0_bakeoff_markdown(result)
    if args.write:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(md, encoding="utf-8")
        print(f"Wrote N0 bake-off report to {args.output}")
    else:
        print(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
