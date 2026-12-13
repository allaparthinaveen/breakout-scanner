"""
Alpaca Market Data & News Provider (US Equities: snapshots, L1 quotes, extended bars, Benzinga news).
Strictly read-only market-data GET calls; zero order endpoints; zero synthetic fabrication.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence
import logging
import os
import time

from dotenv import find_dotenv, load_dotenv
import pandas as pd
import requests

from .base import ExtendedHoursDataProvider, NewsDataProvider, USMarketClock
from ..models import DataStatus, ExtendedHoursQuote, NewsArticle, SessionPhase

logger = logging.getLogger("overnight_intelligence.alpaca")

_VALID_EQUITY_FEEDS = frozenset({"iex", "sip", "overnight", "delayed_sip"})


def _ensure_dotenv_loaded() -> None:
    env_path = find_dotenv(usecwd=True)
    if env_path:
        load_dotenv(env_path, override=False)
    elif (Path.cwd() / ".env").is_file():
        load_dotenv(Path.cwd() / ".env", override=False)


class AlpacaMarketNewsProvider(ExtendedHoursDataProvider, NewsDataProvider):
    """
    Batched US equity snapshot + news provider backed by Alpaca Data API v2 / v1beta1.
    Supports feed=iex (free, thin extended-hours liquidity), feed=sip (paid consolidated),
    and feed=overnight (free BOATS overnight). Always tags feed_scope explicitly.
    """

    DATA_BASE_URL = "https://data.alpaca.markets"

    def __init__(
        self,
        api_key: Optional[str] = None,
        api_secret: Optional[str] = None,
        feed: Optional[str] = None,
        timeout_sec: float = 10.0,
        http_get: Optional[Callable[..., Any]] = None,
        clock: Optional[USMarketClock] = None,
    ) -> None:
        _ensure_dotenv_loaded()
        self.api_key = (
            api_key
            or os.getenv("ALPACA_API_KEY")
            or os.getenv("APCA_API_KEY_ID")
            or os.getenv("OPTIONS_ALPACA_KEY_ID")
        )
        self.api_secret = (
            api_secret
            or os.getenv("ALPACA_SECRET_KEY")
            or os.getenv("APCA_API_SECRET_KEY")
            or os.getenv("OPTIONS_ALPACA_SECRET")
        )
        # Strictly whitelist valid US equity feeds; never inherit OPTIONS_ALPACA_DATA_FEED (e.g. "indicative")
        raw_feed = (feed or os.getenv("ALPACA_DATA_FEED") or "iex").strip().lower()
        if raw_feed not in _VALID_EQUITY_FEEDS:
            logger.warning(f"[alpaca] Invalid equity feed '{raw_feed}'; falling back safely to 'iex'")
            raw_feed = "iex"
        self.feed = raw_feed
        self.timeout_sec = float(timeout_sec)
        self._http_get = http_get or requests.get
        self.clock = clock or USMarketClock()

    @property
    def provider_name(self) -> str:
        return "alpaca"

    def is_configured(self) -> bool:
        return bool(self.api_key and self.api_secret)

    def _headers(self) -> Dict[str, str]:
        return {
            "APCA-API-KEY-ID": self.api_key or "",
            "APCA-API-SECRET-KEY": self.api_secret or "",
            "Accept": "application/json",
        }

    def _safe_get(self, path: str, params: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        if not self.is_configured():
            return None
        url = f"{self.DATA_BASE_URL}{path}"
        for attempt in range(1, 3):
            try:
                resp = self._http_get(url, headers=self._headers(), params=params, timeout=self.timeout_sec)
                if getattr(resp, "status_code", 0) == 200:
                    return resp.json()
                if getattr(resp, "status_code", 0) == 429 and attempt < 2:
                    time.sleep(1.5)
                    continue
                logger.warning(f"[alpaca] GET {path} returned HTTP {getattr(resp, 'status_code', 'ERR')}")
                return None
            except Exception as exc:
                if attempt < 2:
                    time.sleep(0.75)
                    continue
                logger.warning(f"[alpaca] GET {path} failed: {type(exc).__name__}")
                return None
        return None

    @staticmethod
    def _parse_iso(ts: Optional[str]) -> Optional[datetime]:
        if not ts:
            return None
        try:
            clean = ts.replace("Z", "+00:00")
            dt = datetime.fromisoformat(clean)
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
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

        if not self.is_configured() or not symbols:
            for sym in symbols:
                results[sym] = ExtendedHoursQuote(
                    symbol=sym,
                    provider=self.provider_name,
                    session_phase=phase,
                    as_of_utc=now,
                    feed_scope=self.feed,
                    quote_status=DataStatus.UNAVAILABLE,
                    volume_status=DataStatus.UNAVAILABLE,
                    notes=["Alpaca credentials not configured"],
                )
            return results

        # Choose feed: overnight feed during OVERNIGHT phase when using free tier
        req_feed = "overnight" if (phase == SessionPhase.OVERNIGHT and self.feed == "iex") else self.feed

        # Batch up to 50 symbols per REST snapshot call (stays well under 200 req/min)
        sym_list = [str(s).strip().upper() for s in symbols if str(s).strip()]
        for i in range(0, len(sym_list), 50):
            batch = sym_list[i : i + 50]
            payload = self._safe_get(
                "/v2/stocks/snapshots",
                {"symbols": ",".join(batch), "feed": req_feed},
            ) or {}

            for sym in batch:
                snap = payload.get(sym) if isinstance(payload, dict) else None
                if not isinstance(snap, dict):
                    results[sym] = ExtendedHoursQuote(
                        symbol=sym,
                        provider=self.provider_name,
                        session_phase=phase,
                        as_of_utc=now,
                        feed_scope=req_feed,
                        quote_status=DataStatus.UNAVAILABLE,
                        volume_status=DataStatus.UNAVAILABLE,
                        notes=[f"No Alpaca snapshot returned on feed={req_feed}"],
                    )
                    continue

                latest_quote = snap.get("latestQuote") or {}
                latest_trade = snap.get("latestTrade") or {}
                prev_bar = snap.get("prevDailyBar") or {}
                daily_bar = snap.get("dailyBar") or {}
                min_bar = snap.get("minuteBar") or {}

                bid = float(latest_quote["bp"]) if latest_quote.get("bp") not in (None, 0) else None
                ask = float(latest_quote["ap"]) if latest_quote.get("ap") not in (None, 0) else None
                bid_size = float(latest_quote["bs"]) if latest_quote.get("bs") is not None else None
                ask_size = float(latest_quote["as"]) if latest_quote.get("as") is not None else None
                trade_px = float(latest_trade["p"]) if latest_trade.get("p") not in (None, 0) else None
                prev_close = float(prev_bar["c"]) if prev_bar.get("c") not in (None, 0) else None
                q_ts = self._parse_iso(latest_quote.get("t")) or self._parse_iso(latest_trade.get("t"))

                notes: List[str] = []
                if req_feed == "iex":
                    notes.append("Alpaca free feed=iex reflects IEX exchange only (~2-3% of US extended-hours volume)")

                has_valid_book = bid is not None and ask is not None and bid > 0 and ask > 0 and bid < ask
                q_status = DataStatus.AVAILABLE if has_valid_book else (
                    DataStatus.PARTIAL if trade_px is not None else DataStatus.UNAVAILABLE
                )
                if q_ts is not None and (now - q_ts).total_seconds() > 300 and phase in (SessionPhase.PREMARKET, SessionPhase.REGULAR):
                    q_status = DataStatus.STALE
                    notes.append(f"Quote timestamp stale ({int((now - q_ts).total_seconds())}s old)")

                pm_vol = None
                reg_vol = None
                pm_high = None
                pm_low = None
                if phase == SessionPhase.PREMARKET:
                    # Only report actual observed volume; never invent
                    if daily_bar.get("v") is not None:
                        pm_vol = float(daily_bar["v"])
                    elif min_bar.get("v") is not None:
                        pm_vol = float(min_bar["v"])
                    pm_high = float(daily_bar["h"]) if daily_bar.get("h") else None
                    pm_low = float(daily_bar["l"]) if daily_bar.get("l") else None
                elif daily_bar.get("v") is not None:
                    reg_vol = float(daily_bar["v"])

                vol_status = DataStatus.AVAILABLE if (pm_vol is not None or reg_vol is not None) else DataStatus.UNAVAILABLE

                results[sym] = ExtendedHoursQuote(
                    symbol=sym,
                    provider=self.provider_name,
                    session_phase=phase,
                    as_of_utc=q_ts or now,
                    prev_close=prev_close,
                    overnight_price=trade_px if phase == SessionPhase.OVERNIGHT else None,
                    premarket_price=trade_px if phase == SessionPhase.PREMARKET else None,
                    premarket_high=pm_high,
                    premarket_low=pm_low,
                    last_price=trade_px,
                    bid=bid if has_valid_book else None,
                    ask=ask if has_valid_book else None,
                    bid_size=bid_size if has_valid_book else None,
                    ask_size=ask_size if has_valid_book else None,
                    premarket_volume=pm_vol,
                    regular_volume=reg_vol,
                    feed_scope=req_feed,
                    quote_status=q_status,
                    volume_status=vol_status,
                    notes=notes,
                )

        return results

    def fetch_intraday_bars(
        self,
        symbol: str,
        interval: str = "5m",
        lookback_bars: int = 80,
    ) -> Optional[pd.DataFrame]:
        if not self.is_configured():
            return None
        tf_map = {"1m": "1Min", "5m": "5Min", "15m": "15Min", "1h": "1Hour"}
        tf = tf_map.get(interval.lower(), "5Min")
        start_utc = (datetime.now(timezone.utc) - timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
        payload = self._safe_get(
            f"/v2/stocks/{symbol.upper()}/bars",
            {
                "timeframe": tf,
                "start": start_utc,
                "limit": lookback_bars,
                "feed": self.feed,
                "adjustment": "raw",
                "sort": "desc",
            },
        )
        bars = (payload or {}).get("bars") or []
        if not bars:
            return None
        rows = []
        for b in bars:
            ts = self._parse_iso(b.get("t"))
            if ts is None:
                continue
            rows.append({
                "Timestamp": ts,
                "Open": float(b["o"]),
                "High": float(b["h"]),
                "Low": float(b["l"]),
                "Close": float(b["c"]),
                "Volume": float(b["v"]),
            })
        if not rows:
            return None
        df = pd.DataFrame(rows).set_index("Timestamp").sort_index()
        return df

    def fetch_company_news(
        self,
        symbol: str,
        lookback_hours: int = 36,
        now_utc: Optional[datetime] = None,
    ) -> List[NewsArticle]:
        if not self.is_configured():
            return []
        now = now_utc or datetime.now(timezone.utc)
        start = (now - timedelta(hours=lookback_hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
        payload = self._safe_get(
            "/v1beta1/news",
            {"symbols": symbol.upper(), "start": start, "limit": 15, "sort": "desc"},
        )
        items = (payload or {}).get("news") or []
        out: List[NewsArticle] = []
        for item in items:
            pub = self._parse_iso(item.get("created_at") or item.get("updated_at"))
            if pub is None:
                continue
            out.append(
                NewsArticle(
                    symbol=symbol.upper(),
                    headline=str(item.get("headline") or "").strip(),
                    summary=str(item.get("summary") or "").strip(),
                    source=str(item.get("source") or "alpaca_benzinga").strip(),
                    url=str(item.get("url") or "").strip(),
                    published_at_utc=pub,
                    provider=self.provider_name,
                    related_symbols=[str(s).upper() for s in (item.get("symbols") or [])],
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
        start = (now - timedelta(hours=lookback_hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
        payload = self._safe_get(
            "/v1beta1/news",
            {"symbols": "SPY,QQQ,SMH", "start": start, "limit": 15, "sort": "desc"},
        )
        items = (payload or {}).get("news") or []
        out: List[NewsArticle] = []
        for item in items:
            pub = self._parse_iso(item.get("created_at") or item.get("updated_at"))
            if pub is None:
                continue
            out.append(
                NewsArticle(
                    symbol="MACRO",
                    headline=str(item.get("headline") or "").strip(),
                    summary=str(item.get("summary") or "").strip(),
                    source=str(item.get("source") or "alpaca_benzinga").strip(),
                    url=str(item.get("url") or "").strip(),
                    published_at_utc=pub,
                    provider=self.provider_name,
                    related_symbols=[str(s).upper() for s in (item.get("symbols") or [])],
                )
            )
        return out
