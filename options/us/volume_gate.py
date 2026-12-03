"""FINAL entry-time volume liquidity gate replacing absent OI (H0-US-v2 / H1a-US-v2 / H1b-US-v2).

Rules (frozen in H0-US-v2.json):
- Uses snapshot ``dailyBar`` and ``prevDailyBar`` (no trading-host OI calls).
- Session-date verification is MANDATORY:
  - ``dailyBar.t`` (in America/New_York) must equal the entry session date ``S``.
  - ``prevDailyBar.t`` (in America/New_York) must equal the immediately preceding
    regular US trading session ``S-1`` (from ``options.core.market_calendar.prev_trading_day``).
  - Note: Alpaca places the most recent traded session into ``dailyBar`` when a contract
    has not traded yet on day ``S``. If ``dailyBar.t`` equals ``S-1``, today's volume is
    strictly ``0`` (never forward-filled!), while ``dailyBar.v`` may represent ``S-1``.
    Any bar older than ``S-1`` or missing contributes ``0``.
- Per-leg thresholds (from frozen registry, default 200 / 200 / 10):
  - ``prev_session_vol >= min_prev_session_vol`` (200)
  - ``curr_session_vol >= min_curr_session_vol`` (200)
  - ``curr_session_trades >= min_curr_session_trades`` (10)
- Both call and put legs of an ATM straddle must pass independently.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Mapping

from options.core.market_calendar import US_TZ, prev_trading_day
from options.core.types import Market


@dataclass(frozen=True)
class LegVolumeGateResult:
    """Volume gate evaluation for a single option leg snapshot."""

    symbol: str
    passed: bool
    session_date: date
    prev_session_date: date
    curr_session_vol: int
    prev_session_vol: int
    curr_session_trades: int
    rejection_reasons: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "passed": self.passed,
            "session_date": self.session_date.isoformat(),
            "prev_session_date": self.prev_session_date.isoformat(),
            "curr_session_vol": self.curr_session_vol,
            "prev_session_vol": self.prev_session_vol,
            "curr_session_trades": self.curr_session_trades,
            "rejection_reasons": list(self.rejection_reasons),
        }


@dataclass(frozen=True)
class StraddleVolumeGateResult:
    """Combined volume gate outcome across both call and put legs."""

    passed: bool
    call_result: LegVolumeGateResult
    put_result: LegVolumeGateResult

    @property
    def rejection_reasons(self) -> tuple[str, ...]:
        out: list[str] = []
        for prefix, res in (("call", self.call_result), ("put", self.put_result)):
            for r in res.rejection_reasons:
                out.append(f"{prefix}:{r}")
        return tuple(out)

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "call": self.call_result.to_dict(),
            "put": self.put_result.to_dict(),
            "rejection_reasons": list(self.rejection_reasons),
        }


def _parse_bar_session_date_et(bar: Mapping[str, Any] | None) -> date | None:
    if not isinstance(bar, Mapping):
        return None
    raw_t = bar.get("t", bar.get("timestamp"))
    if not raw_t:
        return None
    try:
        dt = datetime.fromisoformat(str(raw_t).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.date()
    return dt.astimezone(US_TZ).date()


def _parse_nonneg_int(bar: Mapping[str, Any] | None, keys: tuple[str, ...]) -> int:
    if not isinstance(bar, Mapping):
        return 0
    for k in keys:
        v = bar.get(k)
        if v is None or isinstance(v, bool):
            continue
        try:
            n = int(v)
            return n if n >= 0 else 0
        except (TypeError, ValueError):
            continue
    return 0


def evaluate_leg_volume_gate(
    symbol: str,
    raw_snapshot: Mapping[str, Any] | None,
    *,
    entry_session_date: date,
    min_prev_session_vol: int,
    min_curr_session_vol: int,
    min_curr_session_trades: int,
) -> LegVolumeGateResult:
    """Evaluate date-verified volume gate on one Alpaca option snapshot."""
    prev_sess = prev_trading_day(Market.US, entry_session_date)

    daily_bar = (
        raw_snapshot.get("dailyBar") or raw_snapshot.get("daily_bar")
        if isinstance(raw_snapshot, Mapping)
        else None
    )
    prev_bar = (
        raw_snapshot.get("prevDailyBar") or raw_snapshot.get("prev_daily_bar")
        if isinstance(raw_snapshot, Mapping)
        else None
    )

    curr_vol = 0
    curr_trades = 0
    prev_vol = 0

    daily_date = _parse_bar_session_date_et(daily_bar)
    prev_date = _parse_bar_session_date_et(prev_bar)

    # Strictly match session dates: never forward-fill stale bars
    if daily_date == entry_session_date:
        curr_vol = _parse_nonneg_int(daily_bar, ("v", "volume"))
        curr_trades = _parse_nonneg_int(daily_bar, ("n", "trade_count"))
    elif daily_date == prev_sess:
        # Contract has not traded yet on entry_session_date -> today=0; dailyBar holds S-1
        prev_vol = _parse_nonneg_int(daily_bar, ("v", "volume"))

    if prev_date == prev_sess:
        prev_vol = _parse_nonneg_int(prev_bar, ("v", "volume"))

    reasons: list[str] = []
    if curr_vol < min_curr_session_vol:
        reasons.append(f"curr_vol_{curr_vol}_lt_{min_curr_session_vol}")
    if prev_vol < min_prev_session_vol:
        reasons.append(f"prev_vol_{prev_vol}_lt_{min_prev_session_vol}")
    if curr_trades < min_curr_session_trades:
        reasons.append(f"curr_trades_{curr_trades}_lt_{min_curr_session_trades}")

    return LegVolumeGateResult(
        symbol=symbol,
        passed=len(reasons) == 0,
        session_date=entry_session_date,
        prev_session_date=prev_sess,
        curr_session_vol=curr_vol,
        prev_session_vol=prev_vol,
        curr_session_trades=curr_trades,
        rejection_reasons=tuple(reasons),
    )


def evaluate_straddle_volume_gate(
    *,
    call_symbol: str,
    call_snapshot: Mapping[str, Any] | None,
    put_symbol: str,
    put_snapshot: Mapping[str, Any] | None,
    entry_session_date: date,
    min_prev_session_vol: int,
    min_curr_session_vol: int,
    min_curr_session_trades: int,
) -> StraddleVolumeGateResult:
    """Evaluate volume gate independently on both call and put legs."""
    c_res = evaluate_leg_volume_gate(
        call_symbol,
        call_snapshot,
        entry_session_date=entry_session_date,
        min_prev_session_vol=min_prev_session_vol,
        min_curr_session_vol=min_curr_session_vol,
        min_curr_session_trades=min_curr_session_trades,
    )
    p_res = evaluate_leg_volume_gate(
        put_symbol,
        put_snapshot,
        entry_session_date=entry_session_date,
        min_prev_session_vol=min_prev_session_vol,
        min_curr_session_vol=min_curr_session_vol,
        min_curr_session_trades=min_curr_session_trades,
    )
    return StraddleVolumeGateResult(
        passed=c_res.passed and p_res.passed,
        call_result=c_res,
        put_result=p_res,
    )
