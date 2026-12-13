"""
Longbridge OpenAPI Provider Interface & Adapter (US LV1 Overnight/Pre-Market + ContentContext News).
Verified specs (Longbridge OpenAPI):
- US LV1 real-time quotes cover regular, pre-market, after-hours, and overnight sessions
  (enable overnight via LONGBRIDGE_ENABLE_OVERNIGHT=true).
- Symbol format: `<TICKER>.US` (e.g. `NVDA.US`).
- Limits: up to 500 subscribed symbols, <= 10 calls/sec, <= 5 concurrent requests.
- Strictly read-only (QuoteContext / ContentContext only; zero TradeContext order calls).
- If credentials or the optional `longbridge` SDK are missing, reports UNAVAILABLE without simulating data.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence
import logging
import os

from dotenv import find_dotenv, load_dotenv

from .base import ExtendedHoursDataProvider, NewsDataProvider, USMarketClock
from ..models import DataStatus, ExtendedHoursQuote, NewsArticle, SessionPhase

logger = logging.getLogger("overnight_intelligence.longbridge")


class LongbridgeProvider(ExtendedHoursDataProvider, NewsDataProvider):
    """
    Adapter for Longbridge OpenAPI US LV1 extended-hours quotes and news.
    Requires LONGBRIDGE_APP_KEY, LONGBRIDGE_APP_SECRET, LONGBRIDGE_ACCESS_TOKEN
    and `pip install longbridge`.
    """

    def __init__(
        self,
        app_key: Optional[str] = None,
        app_secret: Optional[str] = None,
        access_token: Optional[str] = None,
        enable_overnight: bool = True,
        quote_ctx: Optional[Any] = None,
        content_ctx: Optional[Any] = None,
        clock: Optional[USMarketClock] = None,
    ) -> None:
        env_path = find_dotenv(usecwd=True)
        if env_path:
            load_dotenv(env_path, override=False)
        elif (Path.cwd() / ".env").is_file():
            load_dotenv(Path.cwd() / ".env", override=False)
        self.app_key = app_key or os.getenv("LONGBRIDGE_APP_KEY")
        self.app_secret = app_secret or os.getenv("LONGBRIDGE_APP_SECRET")
        self.access_token = access_token or os.getenv("LONGBRIDGE_ACCESS_TOKEN")
        self.enable_overnight = enable_overnight
        self._quote_ctx = quote_ctx
        self._content_ctx = content_ctx
        self.clock = clock or USMarketClock()

    @property
    def provider_name(self) -> str:
        return "longbridge"

    def is_configured(self) -> bool:
        if self._quote_ctx is not None:
            return True
        return bool(self.app_key and self.app_secret and self.access_token)

    def _ensure_quote_ctx(self) -> Optional[Any]:
        if self._quote_ctx is not None:
            return self._quote_ctx
        if not self.is_configured():
            return None
        try:
            if self.enable_overnight:
                os.environ.setdefault("LONGBRIDGE_ENABLE_OVERNIGHT", "true")
            from longbridge.openapi import Config, QuoteContext  # type: ignore

            cfg = Config(
                app_key=self.app_key,
                app_secret=self.app_secret,
                access_token=self.access_token,
            )
            self._quote_ctx = QuoteContext(cfg)
            return self._quote_ctx
        except ImportError:
            logger.info("[longbridge] optional `longbridge` SDK not installed; provider unavailable.")
            return None
        except Exception as exc:
            logger.warning(f"[longbridge] failed to initialize QuoteContext: {type(exc).__name__}")
            return None

    @staticmethod
    def to_longbridge_symbol(symbol: str) -> str:
        s = symbol.strip().upper()
        if "." in s:
            return s
        return f"{s}.US"

    @staticmethod
    def _to_float(val: Any) -> Optional[float]:
        if val is None:
            return None
        try:
            f = float(val)
            return f if f > 0 else None
        except Exception:
            return None

    def fetch_extended_quotes(
        self,
        symbols: Sequence[str],
        now_utc: Optional[datetime] = None,
    ) -> Dict[str, ExtendedHoursQuote]:
        now = now_utc or datetime.now(timezone.utc)
        phase = self.clock.session_phase(now)
        results: Dict[str, ExtendedHoursQuote] = {}

        ctx = self._ensure_quote_ctx()
        if ctx is None:
            for sym in symbols:
                results[sym] = ExtendedHoursQuote(
                    symbol=sym,
                    provider=self.provider_name,
                    session_phase=phase,
                    as_of_utc=now,
                    feed_scope="longbridge_lv1",
                    quote_status=DataStatus.UNAVAILABLE,
                    volume_status=DataStatus.UNAVAILABLE,
                    notes=["Longbridge OpenAPI credentials or `longbridge` SDK not configured"],
                )
            return results

        lb_map = {self.to_longbridge_symbol(s): s.strip().upper() for s in symbols}
        lb_syms = list(lb_map.keys())
        try:
            # Batch up to 500 symbols per Longbridge subscription/quote cap
            raw_quotes = []
            for i in range(0, len(lb_syms), 100):
                raw_quotes.extend(ctx.quote(lb_syms[i : i + 100]) or [])
        except Exception as exc:
            logger.warning(f"[longbridge] quote() failed: {type(exc).__name__}")
            raw_quotes = []

        seen = set()
        for q in raw_quotes:
            lb_sym = str(getattr(q, "symbol", "")).upper()
            orig_sym = lb_map.get(lb_sym, lb_sym.replace(".US", ""))
            seen.add(orig_sym)

            prev_c = self._to_float(getattr(q, "prev_close", None))
            last_px = self._to_float(getattr(q, "last_done", None))
            pm = getattr(q, "pre_market_quote", None)
            ov = getattr(q, "overnight_quote", None)

            pm_px = self._to_float(getattr(pm, "last_done", None)) if pm else None
            pm_high = self._to_float(getattr(pm, "high", None)) if pm else None
            pm_low = self._to_float(getattr(pm, "low", None)) if pm else None
            pm_vol = self._to_float(getattr(pm, "volume", None)) if pm else None
            ov_px = self._to_float(getattr(ov, "last_done", None)) if ov else None
            reg_vol = self._to_float(getattr(q, "volume", None))

            # Best bid/ask if depth/quote fields provided
            bid = self._to_float(getattr(q, "bid_price", None))
            ask = self._to_float(getattr(q, "ask_price", None))
            has_book = bid is not None and ask is not None and bid < ask

            results[orig_sym] = ExtendedHoursQuote(
                symbol=orig_sym,
                provider=self.provider_name,
                session_phase=phase,
                as_of_utc=now,
                prev_close=prev_c,
                overnight_price=ov_px,
                premarket_price=pm_px,
                premarket_high=pm_high,
                premarket_low=pm_low,
                last_price=last_px,
                bid=bid if has_book else None,
                ask=ask if has_book else None,
                premarket_volume=pm_vol,
                regular_volume=reg_vol,
                feed_scope="longbridge_lv1",
                quote_status=DataStatus.AVAILABLE if has_book else (
                    DataStatus.PARTIAL if (pm_px or ov_px or last_px) else DataStatus.UNAVAILABLE
                ),
                volume_status=DataStatus.AVAILABLE if (pm_vol is not None or reg_vol is not None) else DataStatus.UNAVAILABLE,
            )

        for orig_sym in lb_map.values():
            if orig_sym not in seen:
                results[orig_sym] = ExtendedHoursQuote(
                    symbol=orig_sym,
                    provider=self.provider_name,
                    session_phase=phase,
                    as_of_utc=now,
                    feed_scope="longbridge_lv1",
                    quote_status=DataStatus.UNAVAILABLE,
                    volume_status=DataStatus.UNAVAILABLE,
                    notes=["Symbol absent in Longbridge quote response"],
                )
        return results

    def fetch_company_news(
        self,
        symbol: str,
        lookback_hours: int = 36,
        now_utc: Optional[datetime] = None,
    ) -> List[NewsArticle]:
        # ContentContext optional integration; returns [] cleanly when unconfigured
        if self._content_ctx is None:
            return []
        try:
            items = self._content_ctx.news(self.to_longbridge_symbol(symbol)) or []
            out: List[NewsArticle] = []
            for item in items:
                pub = getattr(item, "published_at", None)
                if not isinstance(pub, datetime):
                    continue
                if pub.tzinfo is None:
                    pub = pub.replace(tzinfo=timezone.utc)
                out.append(
                    NewsArticle(
                        symbol=symbol.upper(),
                        headline=str(getattr(item, "title", "") or "").strip(),
                        summary=str(getattr(item, "description", "") or "").strip(),
                        source="longbridge_content",
                        url=str(getattr(item, "url", "") or "").strip(),
                        published_at_utc=pub,
                        provider=self.provider_name,
                        related_symbols=[symbol.upper()],
                    )
                )
            return out
        except Exception as exc:
            logger.warning(f"[longbridge] news fetch failed: {type(exc).__name__}")
            return []
