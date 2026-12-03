"""Strict read-only market-data import & URL guards for N0 NSE broker probes.

Hard rules:
- Market-data endpoints ONLY. Never import or call any order, GTT, basket,
  holdings, positions, margins, funds, or portfolio module or endpoint.
- Never import legacy scanner (``breakout_scanner``), US lane (``options.us``),
  or broker execution SDKs (``upstox_client``, ``kiteconnect``, ``growwapi``).
"""

from __future__ import annotations

import sys
from typing import Any, Mapping
from urllib.parse import urlparse

from options.research.probe_alpaca import HttpResponse, ReadOnlyHttpClient, UrllibReadOnlyClient

FORBIDDEN_NSE_MODULE_PREFIXES: tuple[str, ...] = (
    "breakout_scanner",
    "options.us",
    "options.alerts",
    "alpaca.trading",
    "alpaca_trade_api",
    "upstox_client",
    "kiteconnect",
    "growwapi",
)

# Any URL path segment matching one of these is unconditionally refused.
FORBIDDEN_URL_PATH_SEGMENTS: frozenset[str] = frozenset(
    {
        "order",
        "orders",
        "gtt",
        "portfolio",
        "holdings",
        "positions",
        "margins",
        "funds",
        "basket",
        "baskets",
        "charges",
        "convert",
        "trade",
        "trades",
        "cancel",
        "modify",
        "place",
        "place-order",
        "multi-order",
    }
)

ALLOWED_NSE_DATA_HOSTS: frozenset[str] = frozenset(
    {
        "api.upstox.com",
        "api-hft.upstox.com",
        "api.kite.trade",
        "api.groww.in",
    }
)


class NseMarketDataGuardError(RuntimeError):
    """Raised when forbidden modules or non-market-data endpoints are accessed in N0."""


def assert_no_forbidden_nse_imports(
    loaded_modules: Mapping[str, Any] | None = None,
) -> None:
    """Refuse execution if any execution SDK, legacy scanner, or cross-lane module is loaded."""
    mods = loaded_modules if loaded_modules is not None else sys.modules
    found = [
        name
        for name in mods
        if any(
            name == prefix or name.startswith(f"{prefix}.")
            for prefix in FORBIDDEN_NSE_MODULE_PREFIXES
        )
    ]
    if found:
        raise NseMarketDataGuardError(
            f"Forbidden module(s) loaded in N0 market-data probe: {', '.join(sorted(found))}"
        )


def assert_market_data_only_url(url: str) -> None:
    """Refuse any non-HTTPS URL, unknown host, or order/GTT/portfolio/trading path segment."""
    parsed = urlparse(url)
    if parsed.scheme.lower() != "https":
        raise NseMarketDataGuardError(f"Non-HTTPS URL refused in N0 probe: {url}")
    host = (parsed.hostname or "").lower()
    if host not in ALLOWED_NSE_DATA_HOSTS:
        raise NseMarketDataGuardError(
            f"Unrecognized broker host {host!r} refused in N0 probe: {url}"
        )
    segments = [seg.strip().lower() for seg in parsed.path.split("/") if seg.strip()]
    bad = [seg for seg in segments if seg in FORBIDDEN_URL_PATH_SEGMENTS]
    if bad:
        raise NseMarketDataGuardError(
            f"Forbidden order/GTT/portfolio endpoint segment(s) {bad} refused: {url}"
        )


class GuardedNseDataHttpClient:
    """Strictly read-only GET HTTP client enforcing N0 market-data URL and import guards."""

    def __init__(self, inner: ReadOnlyHttpClient | None = None) -> None:
        self._inner: ReadOnlyHttpClient = inner or UrllibReadOnlyClient()

    def get(
        self,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        params: Mapping[str, str] | None = None,
        timeout_sec: float = 15.0,
    ) -> HttpResponse:
        assert_no_forbidden_nse_imports()
        assert_market_data_only_url(url)
        return self._inner.get(url, headers=headers, params=params, timeout_sec=timeout_sec)
