"""Unit tests for market_calendar.py (sessions, holidays, early closes, expiries, H1a/H1b)."""

from __future__ import annotations

from datetime import date, time

from options.core.market_calendar import (
    NSE_TZ,
    US_TZ,
    add_trading_days,
    h1a_schedule,
    h1b_schedule,
    is_trading_day,
    nse_monthly_expiry,
    select_expiry_after_event,
    session_window,
    us_monthly_expiry,
)
from options.core.types import EarningsEvent, EarningsTiming, Market


def test_us_holidays_and_early_close_sessions() -> None:
    # Thanksgiving 2026 (Thu Nov 26) is closed; Black Friday (Fri Nov 27) closes at 13:00 ET
    assert is_trading_day(Market.US, date(2026, 11, 26)) is False
    assert session_window(Market.US, date(2026, 11, 26)) is None

    bf = session_window(Market.US, date(2026, 11, 27))
    assert bf is not None
    assert bf.is_early_close is True
    assert bf.open_dt.tzinfo == US_TZ
    assert bf.close_dt.time() == time(13, 0)


def test_h1a_schedule_us_amc_bmo_early_close_and_unknown() -> None:
    # US AMC on Tue 2026-05-05 -> enter Tue 15:55 ET, exit Wed 09:45 ET
    amc = EarningsEvent("XYZ", Market.US, date(2026, 5, 5), EarningsTiming.AMC, source="test")
    win_amc = h1a_schedule(amc)
    assert win_amc is not None
    assert win_amc.holds_event is True
    assert win_amc.entry_dt.date() == date(2026, 5, 5)
    assert win_amc.entry_dt.time() == time(15, 55)
    assert win_amc.exit_dt.date() == date(2026, 5, 6)
    assert win_amc.exit_dt.time() == time(9, 45)

    # US BMO on Mon 2026-05-04 -> enter Fri 2026-05-01 15:55 ET, exit Mon 2026-05-04 09:45 ET
    bmo = EarningsEvent("XYZ", Market.US, date(2026, 5, 4), EarningsTiming.BMO, source="test")
    win_bmo = h1a_schedule(bmo)
    assert win_bmo is not None
    assert win_bmo.entry_dt.date() == date(2026, 5, 1)
    assert win_bmo.exit_dt.date() == date(2026, 5, 4)

    # Early close AMC on Black Friday 2026-11-27 -> enter 12:55 ET, exit Mon 2026-11-30 09:45 ET
    bf_amc = EarningsEvent("XYZ", Market.US, date(2026, 11, 27), EarningsTiming.AMC, source="test")
    win_bf = h1a_schedule(bf_amc)
    assert win_bf is not None
    assert win_bf.entry_dt.time() == time(12, 55)
    assert win_bf.exit_dt.date() == date(2026, 11, 30)

    # Unknown timing -> None (must reject)
    unk = EarningsEvent("XYZ", Market.US, date(2026, 5, 5), EarningsTiming.UNKNOWN)
    assert h1a_schedule(unk) is None


def test_h1a_schedule_nse_ist_timings() -> None:
    amc = EarningsEvent("INFY", Market.NSE, date(2026, 5, 5), EarningsTiming.AMC, source="nse_filing")
    win = h1a_schedule(amc)
    assert win is not None
    assert win.entry_dt.tzinfo == NSE_TZ
    assert win.entry_dt.time() == time(15, 15)
    assert win.exit_dt.date() == date(2026, 5, 6)
    assert win.exit_dt.time() == time(9, 30)


def test_h1b_schedule_exits_before_event_and_us_only() -> None:
    amc = EarningsEvent("XYZ", Market.US, date(2026, 5, 12), EarningsTiming.AMC, source="test")
    win = h1b_schedule(amc, lead_trading_days=5)
    assert win is not None
    assert win.holds_event is False
    assert win.exit_dt.date() == date(2026, 5, 12)
    assert win.exit_dt.time() == time(15, 55)
    assert win.entry_dt.date() == add_trading_days(Market.US, date(2026, 5, 12), -5)
    assert win.entry_dt.time() == time(15, 55)

    nse_event = EarningsEvent("INFY", Market.NSE, date(2026, 5, 12), EarningsTiming.AMC)
    assert h1b_schedule(nse_event) is None


def test_monthly_expiries_and_event_expiry_selection() -> None:
    # April 2025 3rd Friday is Good Friday (Apr 18, 2025) -> rolls back to Thu Apr 17
    assert us_monthly_expiry(2025, 4) == date(2025, 4, 17)
    # May 2026 3rd Friday is May 15, 2026
    assert us_monthly_expiry(2026, 5) == date(2026, 5, 15)

    # NSE monthly expiry supports configurable weekday + holiday rollback
    assert nse_monthly_expiry(2026, 5, expiry_weekday=1) == date(2026, 5, 26)
    assert (
        nse_monthly_expiry(2026, 5, expiry_weekday=1, extra_holidays={date(2026, 5, 26)})
        == date(2026, 5, 25)
    )

    # Event on May 5: May 8 is only 3 days after (< 5), May 15 is 10 days after (weekly allowed US)
    expiries = [date(2026, 5, 5), date(2026, 5, 8), date(2026, 5, 12), date(2026, 5, 26)]
    assert select_expiry_after_event(expiries, date(2026, 5, 5), min_calendar_days_after=5) == date(2026, 5, 12)

    # NSE monthly-only skips weekly May 12 and picks monthly May 26
    is_monthly = {date(2026, 5, 12): False, date(2026, 5, 26): True}
    assert (
        select_expiry_after_event(
            expiries,
            date(2026, 5, 5),
            min_calendar_days_after=5,
            monthly_only=True,
            is_monthly_map=is_monthly,
        )
        == date(2026, 5, 26)
    )
