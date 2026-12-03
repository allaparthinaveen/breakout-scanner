"""US earnings fetching, dual-class deduplication, and morning+pre-entry revalidation (P4).

Enforces P2.1 #6 confirmed-earnings discipline via ``options.core.data_quality``:
- Named source required on both fetches.
- Timing must be ``BMO`` or ``AMC`` (never ``UNKNOWN``).
- Morning fetch (< 12:00 ET on entry session) and pre-entry fetch (<= 30m before
  15:55 ET) must agree on both ``earnings_date`` and ``timing``.
- Dual-class company pairs in the frozen S&P 500 U Nasdaq-100 universe
  (GOOG/GOOGL, FOX/FOXA, NWS/NWSA) are deduplicated to one primary ticker per company
  so a corporate announcement is never double-counted.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Callable, Sequence

from options.core.data_quality import (
    ConfirmedEarningsEvent,
    EarningsFetchRecord,
    validate_confirmed_earnings,
)
from options.core.market_calendar import US_TZ
from options.core.types import EarningsTiming, Market
from options.research.probe_alpaca import classify_et_timestamp_timing

UTC = timezone.utc

# Canonical secondary -> primary share-class map for S&P 500 U Nasdaq-100 dual-class pairs
DUAL_CLASS_SECONDARY_TO_PRIMARY: dict[str, str] = {
    "GOOG": "GOOGL",
    "FOX": "FOXA",
    "NWS": "NWSA",
}

EarningsFetcher = Callable[[str], Sequence[EarningsFetchRecord]]


def deduplicate_dual_class_tickers(tickers: Sequence[str]) -> list[str]:
    """Drop secondary share classes when their primary class is already in the universe."""
    present = {t.upper() for t in tickers}
    out: list[str] = []
    for raw in tickers:
        t = raw.upper()
        primary = DUAL_CLASS_SECONDARY_TO_PRIMARY.get(t)
        if primary is not None and primary in present:
            continue
        out.append(t)
    return out


def fetch_yfinance_upcoming_earnings_record(
    ticker: str,
    *,
    now_utc: datetime | None = None,
) -> list[EarningsFetchRecord]:
    """Fetch upcoming US earnings from yfinance as ``EarningsFetchRecord`` objects."""
    import yfinance as yf  # local import

    fetched_ts = (now_utc or datetime.now(UTC)).astimezone(UTC)
    t = yf.Ticker(ticker.replace(".", "-"))
    df = t.get_earnings_dates(limit=8)
    if df is None or getattr(df, "empty", True):
        return []

    records: list[EarningsFetchRecord] = []
    seen: set[date] = set()
    for idx in df.index:
        dt = idx.to_pydatetime() if hasattr(idx, "to_pydatetime") else idx
        if not isinstance(dt, datetime):
            continue
        et_date = dt.astimezone(US_TZ).date() if dt.tzinfo is not None else dt.date()
        if et_date in seen:
            continue
        seen.add(et_date)
        records.append(
            EarningsFetchRecord(
                underlying=ticker.upper(),
                market=Market.US,
                earnings_date=et_date,
                timing=classify_et_timestamp_timing(dt),
                source="yfinance",
                fetched_ts=fetched_ts,
            )
        )
    return records


def revalidate_earnings_for_entry(
    *,
    morning_fetch: EarningsFetchRecord | None,
    pre_entry_fetch: EarningsFetchRecord | None,
    entry_session_date: date,
    entry_cutoff_dt: datetime,
    max_pre_entry_age_min: float = 30.0,
) -> ConfirmedEarningsEvent:
    """Delegate strictly to P2.1 ``validate_confirmed_earnings``."""
    return validate_confirmed_earnings(
        morning_fetch=morning_fetch,
        pre_entry_fetch=pre_entry_fetch,
        entry_session_date=entry_session_date,
        entry_cutoff_dt=entry_cutoff_dt,
        max_pre_entry_age_min=max_pre_entry_age_min,
    )
