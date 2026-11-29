"""Core immutable domain types for the isolated options signal engine.

Rule R6: missing quotes, IV, or Greeks stay None. Never synthesize or forward-fill.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from enum import Enum
from typing import Any


class Market(str, Enum):
    US = "US"
    NSE = "NSE"


class OptionRight(str, Enum):
    CALL = "C"
    PUT = "P"


class DataQualityStatus(str, Enum):
    VERIFIED = "VERIFIED"
    INDICATIVE = "INDICATIVE"
    DEGRADED = "DEGRADED"
    REJECTED = "REJECTED"


class DataFeed(str, Enum):
    OPRA = "opra"
    INDICATIVE = "indicative"
    BROKER_VERIFIED = "broker_verified"
    UNKNOWN = "unknown"


class FillScenario(str, Enum):
    MID = "MID"
    P75 = "P75"
    FULL = "FULL"
    STRESS2X = "STRESS2X"


class EarningsTiming(str, Enum):
    BMO = "BMO"
    AMC = "AMC"
    UNKNOWN = "UNKNOWN"


class QualificationLevel(str, Enum):
    INSUFFICIENT_DATA = "INSUFFICIENT_DATA"
    REJECTED = "REJECTED"
    PROVISIONAL = "PROVISIONAL"
    QUALIFIED = "QUALIFIED"


class SignalStatus(str, Enum):
    SIGNAL = "SIGNAL"
    REJECTED = "REJECTED"
    SIMULATED = "SIMULATED"
    CLOSED = "CLOSED"


@dataclass(frozen=True)
class Contract:
    """Single option contract specification."""

    symbol: str
    underlying: str
    market: Market
    expiry: date
    strike: float
    right: OptionRight
    multiplier: int | None
    is_monthly: bool | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "underlying": self.underlying,
            "market": self.market.value,
            "expiry": self.expiry.isoformat(),
            "strike": self.strike,
            "right": self.right.value,
            "multiplier": self.multiplier,
            "is_monthly": self.is_monthly,
        }


@dataclass(frozen=True)
class Greeks:
    """Option Greeks; missing values stay None."""

    delta: float | None = None
    gamma: float | None = None
    theta: float | None = None
    vega: float | None = None
    rho: float | None = None


@dataclass(frozen=True)
class Quote:
    """Single option contract quote snapshot; missing values stay None."""

    contract: Contract
    bid: float | None = None
    ask: float | None = None
    bid_size: int | None = None
    ask_size: int | None = None
    last: float | None = None
    iv: float | None = None
    greeks: Greeks | None = None
    open_interest: int | None = None
    volume: int | None = None
    quote_ts: datetime | None = None
    feed: DataFeed = DataFeed.INDICATIVE

    @property
    def mid(self) -> float | None:
        if self.bid is None or self.ask is None:
            return None
        if self.bid <= 0.0 or self.ask <= self.bid:
            return None
        return (self.bid + self.ask) / 2.0

    @property
    def spread(self) -> float | None:
        if self.bid is None or self.ask is None:
            return None
        return self.ask - self.bid

    @property
    def spread_pct_of_mid(self) -> float | None:
        mid_val = self.mid
        if mid_val is None or mid_val <= 0.0:
            return None
        spread_val = self.spread
        if spread_val is None:
            return None
        return spread_val / mid_val


@dataclass(frozen=True)
class ChainSnapshot:
    """Point-in-time option chain snapshot for one underlying."""

    underlying: str
    market: Market
    spot: float | None
    snapshot_ts: datetime
    quotes: tuple[Quote, ...]
    feed: DataFeed = DataFeed.INDICATIVE
    is_complete: bool = True
    quality_status: DataQualityStatus = DataQualityStatus.INDICATIVE


@dataclass(frozen=True)
class EarningsEvent:
    """Confirmed earnings announcement event."""

    underlying: str
    market: Market
    earnings_date: date | None
    timing: EarningsTiming = EarningsTiming.UNKNOWN
    source: str = ""
    filing_ts: datetime | None = None


@dataclass(frozen=True)
class TradeLeg:
    """Buyer-only trade leg (quantity must be positive)."""

    contract: Contract
    quantity: int

    def __post_init__(self) -> None:
        if self.quantity <= 0:
            raise ValueError(f"Buyer-only leg quantity must be > 0, got {self.quantity}")


@dataclass(frozen=True)
class ExperimentIdentity:
    """Frozen experiment identity attached to every signal and ledger row."""

    experiment_id: str
    strategy_id: str
    strategy_version: str
    config_hash: str


@dataclass(frozen=True)
class Signal:
    """Shadow or paper options signal."""

    signal_id: str
    identity: ExperimentIdentity
    market: Market
    underlying: str
    created_ts: datetime
    legs: tuple[TradeLeg, ...]
    feed: DataFeed
    quality_status: DataQualityStatus
    entry_assumption: str
    exit_assumption: str
    spot_at_signal: float | None = None
    implied_move: float | None = None
    realized_move_median: float | None = None
    status: SignalStatus = SignalStatus.SIGNAL
    rejection_reason: str | None = None
    quote_timestamps: tuple[datetime | None, ...] = ()
    metadata: dict[str, Any] = field(default_factory=dict)
