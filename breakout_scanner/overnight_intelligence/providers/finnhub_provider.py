"""
Finnhub News & Quote Provider (Free Tier: 60 req/min, personal non-commercial use).
Primary company-news & macro-news feed when FINNHUB_API_KEY is configured.
Explicitly marks L1 bid/ask as UNAVAILABLE because /api/v1/quote does not return L1 book.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence
import logging
import os
import time

from dotenv import find_dotenv, load_dotenv
import requests

from .base import ExtendedHoursDataProvider, NewsDataProvider, USMarketClock
from ..models import DataStatus, ExtendedHoursQuote, NewsArticle, SessionPhase

logger = logging.getLogger("overnight_intelligence.finnhub")


class FinnhubNewsProvider(ExtendedHoursDataProvider, NewsDataProvider):
    """
    Finnhub REST adapter for company news, general market news, and last-price quotes.
    Respects 60 calls/minute free-tier rate limit with polite pacing.
    """

    BASE_URL = "https://finnhub.io/api/v1"

    def __init__(
        self,
        api_key: Optional[str] = None,
        timeout_sec: float = 10.0,
        min_call_interval_sec: float = 1.05,
        http_get: Optional[Callable[..., Any]] = None,
        clock: Optional[USMarketClock] = None,
    ) -> None:
        env_path = find_dotenv(usecwd=True)
        if env_path:
            load_dotenv(env_path, override=False)
        elif (Path.cwd() / ".env").is_file():
            load_dotenv(Path.cwd() / ".env", override=False)
        self.api_key = api_key or os.getenv("FINNHUB_API_KEY")
        self.timeout_sec = float(timeout_sec)
        self.min_call_interval_sec = float(min_call_interval_sec)
        self._http_get = http_get or requests.get
        self.clock = clock or USMarketClock()
        self._last_call_mono = 0.0

    @property
    def provider_name(self) -> str:
        return "finnhub"

    def is_configured(self) -> bool:
        return bool(self.api_key)

    def _pace(self) -> None:
        if self.min_call_interval_sec <= 0:
            return
        elapsed = time.monotonic() - self._last_call_mono
        if self._last_call_mono > 0 and elapsed < self.min_call_interval_sec:
            time.sleep(self.min_call_interval_sec - elapsed)
        self._last_call_mono = time.monotonic()

    def _safe_get(self, endpoint: str, params: Dict[str, Any]) -> Any:
        if not self.is_configured():
            return None
        req_params = dict(params)
        req_params["token"] = self.api_key
        url = f"{self.BASE_URL}{endpoint}"
        for attempt in range(1, 3):
            self._pace()
            try:
                resp = self._http_get(url, params=req_params, timeout=self.timeout_sec)
                status = getattr(resp, "status_code", 0)
                if status == 200:
                    return resp.json()
                if status == 429 and attempt < 2:
                    time.sleep(2.0)
                    continue
                logger.warning(f"[finnhub] GET {endpoint} returned HTTP {status}")
                return None
            except Exception as exc:
                if attempt < 2:
                    time.sleep(1.0)
                    continue
                logger.warning(f"[finnhub] GET {endpoint} failed: {type(exc).__name__}")
                return None
        return None

    def fetch_company_news(
        self,
        symbol: str,
        lookback_hours: int = 36,
        now_utc: Optional[datetime] = None,
    ) -> List[NewsArticle]:
        if not self.is_configured():
            return []
        now = now_utc or datetime.now(timezone.utc)
        start_dt = now - timedelta(hours=lookback_hours)
        payload = self._safe_get(
            "/company-news",
            {
                "symbol": symbol.upper(),
                "from": start_dt.strftime("%Y-%m-%d"),
                "to": now.strftime("%Y-%m-%d"),
            },
        )
        if not isinstance(payload, list):
            return []
        out: List[NewsArticle] = []
        for item in payload:
            if not isinstance(item, dict):
                continue
            ts_unix = item.get("datetime")
            if not ts_unix:
                continue
            try:
                pub = datetime.fromtimestamp(float(ts_unix), tz=timezone.utc)
            except Exception:
                continue
            if pub < start_dt:
                continue
            related = [s.strip().upper() for s in str(item.get("related") or "").split(",") if s.strip()]
            out.append(
                NewsArticle(
                    symbol=symbol.upper(),
                    headline=str(item.get("headline") or "").strip(),
                    summary=str(item.get("summary") or "").strip(),
                    source=str(item.get("source") or "finnhub").strip(),
                    url=str(item.get("url") or "").strip(),
                    published_at_utc=pub,
                    provider=self.provider_name,
                    related_symbols=related or [symbol.upper()],
                )
            )
        return out

    def fetch_macro_news(
        self,
        lookback_hours: int = 24,
        now_utc: Optional[datetime] = None,
    ) -> List[NewsArticle]:
        if not self.is_configured():
            return []
        now = now_utc or datetime.now(timezone.utc)
        cutoff = now - timedelta(hours=lookback_hours)
        payload = self._safe_get("/news", {"category": "general"})
        if not isinstance(payload, list):
            return []
        out: List[NewsArticle] = []
        for item in payload[:25]:
            if not isinstance(item, dict) or not item.get("datetime"):
                continue
            try:
                pub = datetime.fromtimestamp(float(item["datetime"]), tz=timezone.utc)
            except Exception:
                continue
            if pub < cutoff:
                continue
            out.append(
                NewsArticle(
                    symbol="MACRO",
                    headline=str(item.get("headline") or "").strip(),
                    summary=str(item.get("summary") or "").strip(),
                    source=str(item.get("source") or "finnhub").strip(),
                    url=str(item.get("url") or "").strip(),
                    published_at_utc=pub,
                    provider=self.provider_name,
                    related_symbols=[],
                )
            )
        return out

    def fetch_extended_quotes(
        self,
        symbols: Sequence[str],
        now_utc: Optional[datetime] = None,
    ) -> Dict[str, ExtendedHoursQuote]:
        now = now_utc or datetime.now(timezone.utc)
        phase = self.clock.session_phase(now)
        results: Dict[str, ExtendedHoursQuote] = {}
        if not self.is_configured():
            for sym in symbols:
                results[sym] = ExtendedHoursQuote(
                    symbol=sym,
                    provider=self.provider_name,
                    session_phase=phase,
                    as_of_utc=now,
                    feed_scope="finnhub_quote",
                    quote_status=DataStatus.UNAVAILABLE,
                    volume_status=DataStatus.UNAVAILABLE,
                    notes=["FINNHUB_API_KEY not configured"],
                )
            return results

        for raw_sym in symbols:
            sym = str(raw_sym).strip().upper()
            q = self._safe_get("/quote", {"symbol": sym})
            if not isinstance(q, dict) or not q.get("c"):
                results[sym] = ExtendedHoursQuote(
                    symbol=sym,
                    provider=self.provider_name,
                    session_phase=phase,
                    as_of_utc=now,
                    feed_scope="finnhub_quote",
                    quote_status=DataStatus.UNAVAILABLE,
                    volume_status=DataStatus.UNAVAILABLE,
                    notes=["Finnhub /quote returned empty"],
                )
                continue
            last_px = float(q["c"])
            prev_c = float(q["pc"]) if q.get("pc") else None
            q_ts = datetime.fromtimestamp(float(q["t"]), tz=timezone.utc) if q.get("t") else now
            results[sym] = ExtendedHoursQuote(
                symbol=sym,
                provider=self.provider_name,
                session_phase=phase,
                as_of_utc=q_ts,
                prev_close=prev_c,
                premarket_price=last_px if phase == SessionPhase.PREMARKET else None,
                last_price=last_px,
                bid=None,
                ask=None,
                premarket_volume=None,
                feed_scope="finnhub_quote_no_l1_book",
                quote_status=DataStatus.PARTIAL,
                volume_status=DataStatus.UNAVAILABLE,
                notes=["Finnhub free /quote provides last price only; L1 bid/ask and premarket volume unavailable"],
            )
        return results
