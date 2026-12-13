"""
YFinance Fallback Provider for OHLCV & strictly non-fabricated quote fallback.
Never fabricates bid/ask spreads, pre-market volume, or extended-hours prices.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Dict, Optional, Sequence

import pandas as pd

from breakout_scanner.providers.yfinance_provider import YFinanceProvider
from .base import ExtendedHoursDataProvider, USMarketClock
from ..models import DataStatus, ExtendedHoursQuote


class YFinanceFallbackProvider(ExtendedHoursDataProvider):
    """
    Wraps existing YFinanceProvider with allow_synthetic_fallback=False so
    missing L1 bid/ask and extended-hours volume remain explicitly UNAVAILABLE.
    """

    def __init__(
        self,
        base_provider: Optional[YFinanceProvider] = None,
        clock: Optional[USMarketClock] = None,
    ) -> None:
        self.base_provider = base_provider or YFinanceProvider()
        self.clock = clock or USMarketClock()

    @property
    def provider_name(self) -> str:
        return "yfinance"

    def is_configured(self) -> bool:
        return True

    def fetch_extended_quotes(
        self,
        symbols: Sequence[str],
        now_utc: Optional[datetime] = None,
    ) -> Dict[str, ExtendedHoursQuote]:
        now = now_utc or datetime.now(timezone.utc)
        phase = self.clock.session_phase(now)
        results: Dict[str, ExtendedHoursQuote] = {}

        for raw_sym in symbols:
            sym = str(raw_sym).strip().upper()
            q = self.base_provider.get_ticker_quote(sym, allow_synthetic_fallback=False)
            last_px = q.get("last_price")
            bid = q.get("bid")
            ask = q.get("ask")
            vol = q.get("volume")
            has_book = bid is not None and ask is not None and bid > 0 and ask > 0 and bid < ask

            results[sym] = ExtendedHoursQuote(
                symbol=sym,
                provider=self.provider_name,
                session_phase=phase,
                as_of_utc=now,
                last_price=float(last_px) if last_px else None,
                bid=float(bid) if has_book else None,
                ask=float(ask) if has_book else None,
                regular_volume=float(vol) if vol is not None else None,
                feed_scope="yfinance_fallback_no_l1_book",
                quote_status=DataStatus.AVAILABLE if has_book else (
                    DataStatus.PARTIAL if last_px else DataStatus.UNAVAILABLE
                ),
                volume_status=DataStatus.AVAILABLE if vol is not None else DataStatus.UNAVAILABLE,
                notes=[
                    "Yahoo Finance fallback: L1 bid/ask and extended-hours volume unavailable unless returned live"
                ],
            )
        return results

    def fetch_intraday_bars(
        self,
        symbol: str,
        interval: str = "5m",
        lookback_bars: int = 80,
    ) -> Optional[pd.DataFrame]:
        df = self.base_provider.candles(symbol, period="5d", interval=interval)
        if df is None or df.empty:
            return None
        return df.tail(lookback_bars)
