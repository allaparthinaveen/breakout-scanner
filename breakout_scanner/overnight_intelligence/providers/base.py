"""
Provider abstractions and America/New_York <-> Asia/Singapore session clock
with holiday and DST awareness.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime, date, time as dt_time, timezone
from typing import Dict, List, Optional, Sequence
from zoneinfo import ZoneInfo

import pandas as pd

from ..models import ExtendedHoursQuote, NewsArticle, SessionPhase

NY_TZ = ZoneInfo("America/New_York")
SGT_TZ = ZoneInfo("Asia/Singapore")


class USMarketClock:
    """
    Authoritative US equity session clock using America/New_York internally
    and Asia/Singapore for display, respecting NYSE holidays and DST transitions.
    """

    def __init__(self) -> None:
        self._xnys = None
        try:
            import exchange_calendars as xcals
            self._xnys = xcals.get_calendar("XNYS")
        except Exception:
            self._xnys = None

    def to_ny(self, dt: Optional[datetime] = None) -> datetime:
        base = dt or datetime.now(timezone.utc)
        if base.tzinfo is None:
            base = base.replace(tzinfo=timezone.utc)
        return base.astimezone(NY_TZ)

    def to_sgt(self, dt: Optional[datetime] = None) -> datetime:
        base = dt or datetime.now(timezone.utc)
        if base.tzinfo is None:
            base = base.replace(tzinfo=timezone.utc)
        return base.astimezone(SGT_TZ)

    def is_us_trading_day(self, d: date) -> bool:
        if d.weekday() >= 5:
            return False
        if self._xnys is not None:
            try:
                return bool(self._xnys.is_session(pd.Timestamp(d)))
            except Exception:
                pass
        return True

    def trading_session_date(self, dt: Optional[datetime] = None) -> str:
        """
        Maps an overnight timestamp (>= 20:00 ET) to the upcoming trading date if
        next day is a trading day; otherwise returns NY date string YYYY-MM-DD.
        """
        ny = self.to_ny(dt)
        d = ny.date()
        if ny.time() >= dt_time(20, 0):
            # Overnight session belongs to next trading session
            nxt = pd.Timestamp(d) + pd.Timedelta(days=1)
            for _ in range(7):
                if self.is_us_trading_day(nxt.date()):
                    return nxt.date().isoformat()
                nxt += pd.Timedelta(days=1)
        return d.isoformat()

    def session_phase(self, dt: Optional[datetime] = None) -> SessionPhase:
        ny = self.to_ny(dt)
        t = ny.time()
        d = ny.date()

        # Overnight 20:00-23:59 Sunday -> belongs to Monday session if Monday trades
        if t >= dt_time(20, 0):
            nxt = (pd.Timestamp(d) + pd.Timedelta(days=1)).date()
            if self.is_us_trading_day(nxt):
                return SessionPhase.OVERNIGHT
            return SessionPhase.CLOSED

        if not self.is_us_trading_day(d):
            return SessionPhase.CLOSED

        if dt_time(0, 0) <= t < dt_time(4, 0):
            return SessionPhase.OVERNIGHT
        if dt_time(4, 0) <= t < dt_time(9, 30):
            return SessionPhase.PREMARKET
        if dt_time(9, 30) <= t < dt_time(16, 0):
            return SessionPhase.REGULAR
        return SessionPhase.AFTERHOURS

    def format_dual_timestamp(self, dt: Optional[datetime] = None) -> str:
        ny = self.to_ny(dt)
        sgt = self.to_sgt(dt)
        return f"{ny.strftime('%Y-%m-%d %H:%M %Z')} | {sgt.strftime('%Y-%m-%d %H:%M SGT')}"


class ExtendedHoursDataProvider(ABC):
    """Abstract interface for real extended-hours / pre-market / L1 quote providers."""

    @property
    @abstractmethod
    def provider_name(self) -> str:
        raise NotImplementedError

    @abstractmethod
    def is_configured(self) -> bool:
        raise NotImplementedError

    @abstractmethod
    def fetch_extended_quotes(
        self,
        symbols: Sequence[str],
        now_utc: Optional[datetime] = None,
    ) -> Dict[str, ExtendedHoursQuote]:
        raise NotImplementedError

    def fetch_intraday_bars(
        self,
        symbol: str,
        interval: str = "5m",
        lookback_bars: int = 80,
    ) -> Optional[pd.DataFrame]:
        return None


class NewsDataProvider(ABC):
    """Abstract interface for timestamped company & macro news providers."""

    @property
    @abstractmethod
    def provider_name(self) -> str:
        raise NotImplementedError

    @abstractmethod
    def is_configured(self) -> bool:
        raise NotImplementedError

    @abstractmethod
    def fetch_company_news(
        self,
        symbol: str,
        lookback_hours: int = 36,
        now_utc: Optional[datetime] = None,
    ) -> List[NewsArticle]:
        raise NotImplementedError

    def fetch_macro_news(
        self,
        lookback_hours: int = 24,
        now_utc: Optional[datetime] = None,
    ) -> List[NewsArticle]:
        return []
