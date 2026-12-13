"""Provider abstractions and composite provider router for Overnight Intelligence."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Dict, List, Optional, Sequence

from .base import ExtendedHoursDataProvider, NewsDataProvider, USMarketClock
from .alpaca_provider import AlpacaMarketNewsProvider
from .finnhub_provider import FinnhubNewsProvider
from .longbridge_provider import LongbridgeProvider
from .yfinance_fallback import YFinanceFallbackProvider
from ..models import DataStatus, ExtendedHoursQuote, NewsArticle


class CompositeQuoteRouter:
    """
    Queries configured quote providers in priority order and merges fields
    without ever fabricating missing bid/ask or volume.
    """

    def __init__(self, providers: Sequence[ExtendedHoursDataProvider]) -> None:
        self.providers = list(providers)

    def fetch_extended_quotes(
        self,
        symbols: Sequence[str],
        now_utc: Optional[datetime] = None,
    ) -> Dict[str, ExtendedHoursQuote]:
        now = now_utc or datetime.now(timezone.utc)
        merged: Dict[str, ExtendedHoursQuote] = {}
        remaining = [str(s).strip().upper() for s in symbols if str(s).strip()]

        for prov in self.providers:
            if not remaining or not prov.is_configured():
                continue
            batch = prov.fetch_extended_quotes(remaining, now_utc=now)
            next_remaining: List[str] = []
            for sym in remaining:
                q = batch.get(sym)
                if q is not None and q.quote_status == DataStatus.AVAILABLE:
                    merged[sym] = q
                else:
                    if q is not None and sym not in merged:
                        merged[sym] = q
                    elif q is not None and merged[sym].quote_status == DataStatus.UNAVAILABLE and q.quote_status != DataStatus.UNAVAILABLE:
                        merged[sym] = q
                    next_remaining.append(sym)
            remaining = next_remaining

        return merged


class CompositeNewsRouter:
    """Queries configured news providers in priority order and aggregates articles."""

    def __init__(self, providers: Sequence[NewsDataProvider]) -> None:
        self.providers = list(providers)

    def fetch_company_news(
        self,
        symbol: str,
        lookback_hours: int = 36,
        now_utc: Optional[datetime] = None,
    ) -> List[NewsArticle]:
        articles: List[NewsArticle] = []
        for prov in self.providers:
            if not prov.is_configured():
                continue
            articles.extend(prov.fetch_company_news(symbol, lookback_hours=lookback_hours, now_utc=now_utc))
        return articles

    def fetch_macro_news(
        self,
        lookback_hours: int = 24,
        now_utc: Optional[datetime] = None,
    ) -> List[NewsArticle]:
        articles: List[NewsArticle] = []
        for prov in self.providers:
            if not prov.is_configured():
                continue
            articles.extend(prov.fetch_macro_news(lookback_hours=lookback_hours, now_utc=now_utc))
        return articles


__all__ = [
    "USMarketClock",
    "ExtendedHoursDataProvider",
    "NewsDataProvider",
    "AlpacaMarketNewsProvider",
    "FinnhubNewsProvider",
    "LongbridgeProvider",
    "YFinanceFallbackProvider",
    "CompositeQuoteRouter",
    "CompositeNewsRouter",
]
