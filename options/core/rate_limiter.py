"""Data-client sliding-window rate limiter, 429 exponential backoff, and symbol batching (P2.1 #5).

Rules:
- Default cap <= 150 calls/min (safely below Alpaca Basic's 200 calls/min ceiling).
- Honours ``x-ratelimit-remaining``, ``x-ratelimit-reset``, and ``retry-after`` headers.
- Exponential backoff on HTTP 429 with bounded retries.
- Injectable monotonic clock, wall clock, and sleep function for deterministic fake-clock tests.
"""

from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Protocol, Sequence

MAX_ALLOWED_CALLS_PER_MIN: int = 150


class _ResponseLike(Protocol):
    status: int | None
    headers: dict[str, str]
    json_body: Any


class _GetClientLike(Protocol):
    def get(
        self,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        params: Mapping[str, str] | None = None,
        timeout_sec: float = 15.0,
    ) -> Any:
        ...


def parse_retry_after_seconds(headers: Mapping[str, str]) -> float | None:
    """Parse numeric Retry-After header (case-insensitive) into seconds, or None."""
    for key, val in headers.items():
        if key.lower() == "retry-after":
            try:
                sec = float(val.strip())
                return max(0.0, sec)
            except ValueError:
                return None
    return None


def parse_ratelimit_headers(
    headers: Mapping[str, str],
) -> tuple[int | None, int | None, float | None]:
    """Parse (limit, remaining, reset_epoch_sec) from x-ratelimit-* headers."""
    lower = {k.lower(): v for k, v in headers.items()}

    def _int_or_none(k: str) -> int | None:
        raw = lower.get(k)
        if raw is None:
            return None
        try:
            return int(raw.strip())
        except ValueError:
            return None

    def _float_or_none(k: str) -> float | None:
        raw = lower.get(k)
        if raw is None:
            return None
        try:
            return float(raw.strip())
        except ValueError:
            return None

    return (
        _int_or_none("x-ratelimit-limit"),
        _int_or_none("x-ratelimit-remaining"),
        _float_or_none("x-ratelimit-reset"),
    )


class SlidingWindowRateLimiter:
    """Thread-safe-style deterministic sliding-window rate limiter (<= 150 calls/min)."""

    def __init__(
        self,
        *,
        max_calls_per_minute: int = MAX_ALLOWED_CALLS_PER_MIN,
        window_seconds: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
        wall_clock: Callable[[], float] = time.time,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        if max_calls_per_minute <= 0 or max_calls_per_minute > MAX_ALLOWED_CALLS_PER_MIN:
            raise ValueError(
                f"max_calls_per_minute must be in [1, {MAX_ALLOWED_CALLS_PER_MIN}], "
                f"got {max_calls_per_minute}"
            )
        self.max_calls_per_minute = max_calls_per_minute
        self.window_seconds = window_seconds
        self._clock = clock
        self._wall_clock = wall_clock
        self._sleeper = sleeper
        self._timestamps: deque[float] = deque()
        self._blocked_until: float = 0.0

    def acquire(self) -> float:
        """Wait if required to honour both sliding window and server rate-limit headers."""
        slept_total = 0.0
        now = self._clock()
        if self._blocked_until > now:
            wait = self._blocked_until - now
            self._sleeper(wait)
            slept_total += wait
            now = self._clock()

        cutoff = now - self.window_seconds
        while self._timestamps and self._timestamps[0] <= cutoff:
            self._timestamps.popleft()

        if len(self._timestamps) >= self.max_calls_per_minute:
            wait = (self._timestamps[0] + self.window_seconds) - now
            if wait > 0.0:
                self._sleeper(wait)
                slept_total += wait
                now = self._clock()
                cutoff = now - self.window_seconds
                while self._timestamps and self._timestamps[0] <= cutoff:
                    self._timestamps.popleft()

        self._timestamps.append(now)
        return slept_total

    def observe_response(
        self, *, status: int | None, headers: Mapping[str, str]
    ) -> float | None:
        """Update internal cooldown from x-ratelimit-* and Retry-After headers.

        Returns server-requested wait seconds if present, else None.
        """
        retry_after = parse_retry_after_seconds(headers)
        _, remaining, reset_epoch = parse_ratelimit_headers(headers)

        now_mono = self._clock()
        server_wait: float | None = None

        if retry_after is not None and retry_after > 0.0:
            server_wait = retry_after

        if remaining is not None and remaining <= 1 and reset_epoch is not None:
            reset_wait = max(0.0, reset_epoch - self._wall_clock())
            if reset_wait > 0.0:
                server_wait = max(server_wait or 0.0, reset_wait)

        if server_wait is not None and server_wait > 0.0:
            self._blocked_until = max(self._blocked_until, now_mono + server_wait)

        if status == 429:
            return server_wait
        return None


@dataclass(frozen=True)
class RateLimitStats:
    """Telemetry captured by RateLimitedHttpClient."""

    total_requests: int
    retries_429: int
    total_sleep_seconds: float


class RateLimitedHttpClient:
    """Read-only HTTP wrapper enforcing <= 150 calls/min + 429 exponential backoff."""

    def __init__(
        self,
        inner: _GetClientLike,
        *,
        limiter: SlidingWindowRateLimiter | None = None,
        max_retries_429: int = 4,
        base_backoff_sec: float = 1.0,
        max_backoff_sec: float = 60.0,
        sleeper: Callable[[float], None] | None = None,
    ) -> None:
        self._inner = inner
        self._limiter = limiter or SlidingWindowRateLimiter()
        self._max_retries_429 = max_retries_429
        self._base_backoff_sec = base_backoff_sec
        self._max_backoff_sec = max_backoff_sec
        self._sleeper = sleeper or self._limiter._sleeper
        self.total_requests: int = 0
        self.retries_429: int = 0
        self.total_sleep_seconds: float = 0.0

    @property
    def stats(self) -> RateLimitStats:
        return RateLimitStats(
            total_requests=self.total_requests,
            retries_429=self.retries_429,
            total_sleep_seconds=self.total_sleep_seconds,
        )

    def get(
        self,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        params: Mapping[str, str] | None = None,
        timeout_sec: float = 15.0,
    ) -> Any:
        attempt = 0
        while True:
            self.total_sleep_seconds += self._limiter.acquire()
            self.total_requests += 1
            resp = self._inner.get(
                url, headers=headers, params=params, timeout_sec=timeout_sec
            )
            server_wait = self._limiter.observe_response(
                status=resp.status, headers=resp.headers
            )
            if resp.status != 429 or attempt >= self._max_retries_429:
                return resp

            exp_wait = min(self._max_backoff_sec, self._base_backoff_sec * (2**attempt))
            wait = max(exp_wait, server_wait or 0.0)
            self._sleeper(wait)
            self.total_sleep_seconds += wait
            self.retries_429 += 1
            attempt += 1


def batch_symbols(symbols: Sequence[str], *, batch_size: int = 50) -> list[list[str]]:
    """Split a symbol list into deduplicated fixed-size batches for snapshot calls."""
    if batch_size <= 0:
        raise ValueError(f"batch_size must be > 0, got {batch_size}")
    deduped = list(dict.fromkeys(symbols))
    return [deduped[i : i + batch_size] for i in range(0, len(deduped), batch_size)]


def fetch_snapshots_batched(
    client: _GetClientLike,
    *,
    base_url: str,
    symbols: Sequence[str],
    headers: Mapping[str, str],
    feed: str = "indicative",
    batch_size: int = 50,
) -> tuple[dict[str, dict[str, Any]], list[Any]]:
    """Fetch option snapshots in symbol batches and merge responses cleanly."""
    merged: dict[str, dict[str, Any]] = {}
    responses: list[Any] = []
    for batch in batch_symbols(symbols, batch_size=batch_size):
        resp = client.get(
            base_url,
            headers=headers,
            params={"symbols": ",".join(batch), "feed": feed},
        )
        responses.append(resp)
        if isinstance(resp.json_body, dict):
            snaps = resp.json_body.get("snapshots")
            if isinstance(snaps, dict):
                for sym, payload in snaps.items():
                    if isinstance(payload, dict):
                        merged[str(sym)] = payload
    return merged, responses
