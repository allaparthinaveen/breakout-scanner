"""Market sessions, holidays, early closes, expiries, and earnings timing windows.

Covers US (America/New_York) and NSE (Asia/Kolkata).
Holiday tables cover 2024-2027 US NYSE holidays/early closes and major NSE holidays;
callers may supply verified annual holiday sets via optional parameters.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Collection, Mapping, Sequence
from zoneinfo import ZoneInfo

from options.core.types import EarningsEvent, EarningsTiming, Market

US_TZ = ZoneInfo("America/New_York")
NSE_TZ = ZoneInfo("Asia/Kolkata")

US_REGULAR_OPEN = time(9, 30)
US_REGULAR_CLOSE = time(16, 0)
US_EARLY_CLOSE = time(13, 0)

NSE_REGULAR_OPEN = time(9, 15)
NSE_REGULAR_CLOSE = time(15, 30)

# US NYSE full-day market holidays (2024-2027)
US_HOLIDAYS: frozenset[date] = frozenset(
    {
        # 2024
        date(2024, 1, 1),
        date(2024, 1, 15),
        date(2024, 2, 19),
        date(2024, 3, 29),
        date(2024, 5, 27),
        date(2024, 6, 19),
        date(2024, 7, 4),
        date(2024, 9, 2),
        date(2024, 11, 28),
        date(2024, 12, 25),
        # 2025
        date(2025, 1, 1),
        date(2025, 1, 9),   # National Day of Mourning (Jimmy Carter)
        date(2025, 1, 20),
        date(2025, 2, 17),
        date(2025, 4, 18),
        date(2025, 5, 26),
        date(2025, 6, 19),
        date(2025, 7, 4),
        date(2025, 9, 1),
        date(2025, 11, 27),
        date(2025, 12, 25),
        # 2026
        date(2026, 1, 1),
        date(2026, 1, 19),
        date(2026, 2, 16),
        date(2026, 4, 3),
        date(2026, 5, 25),
        date(2026, 6, 19),
        date(2026, 7, 3),   # Independence Day observed
        date(2026, 9, 7),
        date(2026, 11, 26),
        date(2026, 12, 25),
        # 2027
        date(2027, 1, 1),
        date(2027, 1, 18),
        date(2027, 2, 15),
        date(2027, 3, 26),
        date(2027, 5, 31),
        date(2027, 6, 18),  # Juneteenth observed
        date(2027, 7, 5),   # Independence Day observed
        date(2027, 9, 6),
        date(2027, 11, 25),
        date(2027, 12, 24), # Christmas observed
    }
)

# US NYSE scheduled 13:00 ET early closes (2024-2027)
US_EARLY_CLOSES: frozenset[date] = frozenset(
    {
        # 2024
        date(2024, 7, 3),
        date(2024, 11, 29),
        date(2024, 12, 24),
        # 2025
        date(2025, 7, 3),
        date(2025, 11, 28),
        date(2025, 12, 24),
        # 2026
        date(2026, 11, 27),
        date(2026, 12, 24),
        # 2027
        date(2027, 11, 26),
    }
)

# Fixed national NSE holidays; verify full annual NSE circular each year and pass overrides as needed.
NSE_FIXED_HOLIDAYS: frozenset[date] = frozenset(
    {
        date(2024, 1, 26),
        date(2024, 8, 15),
        date(2024, 10, 2),
        date(2024, 12, 25),
        date(2025, 1, 26),
        date(2025, 8, 15),
        date(2025, 10, 2),
        date(2025, 12, 25),
        date(2026, 1, 26),
        date(2026, 8, 15),
        date(2026, 10, 2),
        date(2026, 12, 25),
        date(2027, 1, 26),
        date(2027, 8, 15),
        date(2027, 10, 2),
        date(2027, 12, 25),
    }
)


@dataclass(frozen=True)
class SessionWindow:
    """Timezone-aware regular session bounds."""

    market: Market
    session_date: date
    open_dt: datetime
    close_dt: datetime
    is_early_close: bool = False


@dataclass(frozen=True)
class TradeScheduleWindow:
    """Entry and exit timestamps for an options trade lifecycle."""

    market: Market
    entry_dt: datetime
    exit_dt: datetime
    holds_event: bool


def timezone_for_market(market: Market) -> ZoneInfo:
    return US_TZ if market == Market.US else NSE_TZ


def _holidays_for(
    market: Market, extra_holidays: Collection[date] | None = None
) -> frozenset[date]:
    base = US_HOLIDAYS if market == Market.US else NSE_FIXED_HOLIDAYS
    if not extra_holidays:
        return base
    return base.union(extra_holidays)


def is_trading_day(
    market: Market,
    d: date,
    *,
    extra_holidays: Collection[date] | None = None,
) -> bool:
    if d.weekday() >= 5:  # Saturday=5, Sunday=6
        return False
    return d not in _holidays_for(market, extra_holidays)


def next_trading_day(
    market: Market,
    d: date,
    *,
    extra_holidays: Collection[date] | None = None,
) -> date:
    cur = d + timedelta(days=1)
    while not is_trading_day(market, cur, extra_holidays=extra_holidays):
        cur += timedelta(days=1)
    return cur


def prev_trading_day(
    market: Market,
    d: date,
    *,
    extra_holidays: Collection[date] | None = None,
) -> date:
    cur = d - timedelta(days=1)
    while not is_trading_day(market, cur, extra_holidays=extra_holidays):
        cur -= timedelta(days=1)
    return cur


def add_trading_days(
    market: Market,
    d: date,
    n: int,
    *,
    extra_holidays: Collection[date] | None = None,
) -> date:
    cur = d
    if n == 0:
        return cur
    step = next_trading_day if n > 0 else prev_trading_day
    for _ in range(abs(n)):
        cur = step(market, cur, extra_holidays=extra_holidays)
    return cur


def session_window(
    market: Market,
    d: date,
    *,
    extra_holidays: Collection[date] | None = None,
    extra_early_closes: Collection[date] | None = None,
) -> SessionWindow | None:
    """Return regular session window or None if ``d`` is a weekend/holiday."""
    if not is_trading_day(market, d, extra_holidays=extra_holidays):
        return None
    tz = timezone_for_market(market)
    if market == Market.US:
        early_set = US_EARLY_CLOSES.union(extra_early_closes or ())
        is_early = d in early_set
        close_t = US_EARLY_CLOSE if is_early else US_REGULAR_CLOSE
        return SessionWindow(
            market=market,
            session_date=d,
            open_dt=datetime.combine(d, US_REGULAR_OPEN, tzinfo=tz),
            close_dt=datetime.combine(d, close_t, tzinfo=tz),
            is_early_close=is_early,
        )
    return SessionWindow(
        market=market,
        session_date=d,
        open_dt=datetime.combine(d, NSE_REGULAR_OPEN, tzinfo=tz),
        close_dt=datetime.combine(d, NSE_REGULAR_CLOSE, tzinfo=tz),
        is_early_close=False,
    )


def us_monthly_expiry(
    year: int,
    month: int,
    *,
    extra_holidays: Collection[date] | None = None,
) -> date:
    """Standard US monthly option expiry: 3rd Friday (rolled back if holiday)."""
    first = date(year, month, 1)
    offset_to_friday = (4 - first.weekday()) % 7
    third_friday = first + timedelta(days=offset_to_friday + 14)
    if is_trading_day(Market.US, third_friday, extra_holidays=extra_holidays):
        return third_friday
    return prev_trading_day(Market.US, third_friday, extra_holidays=extra_holidays)


def nse_monthly_expiry(
    year: int,
    month: int,
    *,
    expiry_weekday: int = 1,
    extra_holidays: Collection[date] | None = None,
) -> date:
    """Last configured weekday of the month, rolled back if holiday.

    Note: NSE F&O expiry weekday changed under 2025 SEBI/NSE circulars
    (Tuesday=1 vs legacy Thursday=3). Confirm expiry_weekday against the
    exchange contract master / registry for the target series.
    """
    if not 0 <= expiry_weekday <= 4:
        raise ValueError(f"expiry_weekday must be 0..4, got {expiry_weekday}")
    if month == 12:
        last_day = date(year + 1, 1, 1) - timedelta(days=1)
    else:
        last_day = date(year, month + 1, 1) - timedelta(days=1)
    offset_back = (last_day.weekday() - expiry_weekday) % 7
    candidate = last_day - timedelta(days=offset_back)
    if is_trading_day(Market.NSE, candidate, extra_holidays=extra_holidays):
        return candidate
    return prev_trading_day(Market.NSE, candidate, extra_holidays=extra_holidays)


def select_expiry_after_event(
    available_expiries: Sequence[date],
    event_date: date,
    *,
    min_calendar_days_after: int = 5,
    monthly_only: bool = False,
    is_monthly_map: Mapping[date, bool] | None = None,
) -> date | None:
    """Select nearest listed expiry >= ``min_calendar_days_after`` days after event (never 0DTE)."""
    candidates: list[date] = []
    for exp in available_expiries:
        if (exp - event_date).days < min_calendar_days_after:
            continue
        if monthly_only:
            if is_monthly_map is None or not is_monthly_map.get(exp, False):
                continue
        candidates.append(exp)
    return min(candidates) if candidates else None


def h1a_schedule(
    event: EarningsEvent,
    *,
    extra_holidays: Collection[date] | None = None,
    extra_early_closes: Collection[date] | None = None,
) -> TradeScheduleWindow | None:
    """Compute H1a entry/exit window (holds through announcement) per Section 6.5.

    - AMC on date D: enter last regular session <= D (15:55 ET / 15:15 IST),
      exit first regular session after D (09:45 ET / 09:30 IST).
    - BMO on date D: enter last regular session before D (15:55 ET / 15:15 IST),
      exit first regular session >= D (09:45 ET / 09:30 IST).
    - Unknown timing or missing date -> None (must reject).
    """
    if event.earnings_date is None or event.timing == EarningsTiming.UNKNOWN:
        return None

    market = event.market
    d = event.earnings_date

    if event.timing == EarningsTiming.AMC:
        entry_day = (
            d
            if is_trading_day(market, d, extra_holidays=extra_holidays)
            else prev_trading_day(market, d, extra_holidays=extra_holidays)
        )
        exit_day = next_trading_day(market, d, extra_holidays=extra_holidays)
    else:  # BMO
        entry_day = prev_trading_day(market, d, extra_holidays=extra_holidays)
        exit_day = (
            d
            if is_trading_day(market, d, extra_holidays=extra_holidays)
            else next_trading_day(market, d, extra_holidays=extra_holidays)
        )

    entry_win = session_window(
        market,
        entry_day,
        extra_holidays=extra_holidays,
        extra_early_closes=extra_early_closes,
    )
    exit_win = session_window(
        market,
        exit_day,
        extra_holidays=extra_holidays,
        extra_early_closes=extra_early_closes,
    )
    assert entry_win is not None and exit_win is not None

    if market == Market.US:
        entry_dt = entry_win.close_dt - timedelta(minutes=5)   # 15:55 ET (12:55 on early close)
        exit_dt = exit_win.open_dt + timedelta(minutes=15)     # 09:45 ET
    else:
        entry_dt = entry_win.close_dt - timedelta(minutes=15)  # 15:15 IST
        exit_dt = exit_win.open_dt + timedelta(minutes=15)     # 09:30 IST

    return TradeScheduleWindow(
        market=market,
        entry_dt=entry_dt,
        exit_dt=exit_dt,
        holds_event=True,
    )


def h1b_schedule(
    event: EarningsEvent,
    *,
    lead_trading_days: int = 5,
    extra_holidays: Collection[date] | None = None,
    extra_early_closes: Collection[date] | None = None,
) -> TradeScheduleWindow | None:
    """Compute H1b volatility run-up window (US only; exits BEFORE announcement).

    Entry: ``lead_trading_days`` trading days before the H1a entry session at close-5m (15:55 ET).
    Exit: last regular session before announcement at close-5m (15:55 ET). Event is NOT held.
    """
    if event.market != Market.US:
        return None
    h1a = h1a_schedule(
        event,
        extra_holidays=extra_holidays,
        extra_early_closes=extra_early_closes,
    )
    if h1a is None:
        return None

    exit_dt = h1a.entry_dt
    entry_day = add_trading_days(
        Market.US,
        exit_dt.date(),
        -lead_trading_days,
        extra_holidays=extra_holidays,
    )
    entry_win = session_window(
        Market.US,
        entry_day,
        extra_holidays=extra_holidays,
        extra_early_closes=extra_early_closes,
    )
    assert entry_win is not None
    entry_dt = entry_win.close_dt - timedelta(minutes=5)

    return TradeScheduleWindow(
        market=Market.US,
        entry_dt=entry_dt,
        exit_dt=exit_dt,
        holds_event=False,
    )
