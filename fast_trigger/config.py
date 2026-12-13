"""
Fast-Trigger Shadow Module Configuration (Workstream B — US Only, Default OFF).
Controlled exclusively via environment variables (.env); zero impact when disabled.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Tuple
import os

from dotenv import find_dotenv, load_dotenv


def _load_env_once() -> None:
    env_p = find_dotenv(usecwd=True)
    if env_p:
        load_dotenv(env_p, override=False)
    elif (Path.cwd() / ".env").is_file():
        load_dotenv(Path.cwd() / ".env", override=False)


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


@dataclass
class FastTriggerConfig:
    enabled: bool = False                          # Default OFF (FAST_TRIGGER_ENABLED=false)
    market: str = "US"                             # Strictly US only
    poll_interval_sec: int = 300                   # 60..300s (default 5 min)
    data_provider: str = "alpaca"                  # Option 1: "alpaca" (primary, feed=iex) | "yfinance"
    alpaca_feed: str = "iex"
    arm_max_atr_below_pivot: float = 1.0           # Arm CONTRACTION or within 1.0 ATR below pivot
    t3_atr_buffer: float = 0.1                     # T3: pivot + 0.1 * ATR
    hourly_blackout_post_scan_sec: int = 60        # Blackout: scan_start -> scan_end + 60s
    kill_switch_max_scan_duration_s: float = 120.0 # Auto-disable if hourly scan duration rises above this
    kill_switch_max_429_count: int = 3             # Auto-disable if 429 count rises above this
    rate_limit_calls_per_min: int = 30             # Dedicated poller rate limit
    cache_ttl_sec: int = 45
    cost_scenarios_rt: Tuple[float, float] = (0.0005, 0.0010)  # 0.05% and 0.10% round-trip
    data_dir: str = "data/fast_trigger"

    @classmethod
    def from_env(cls) -> "FastTriggerConfig":
        _load_env_once()
        poll_sec = int(os.getenv("FAST_TRIGGER_POLL_INTERVAL_SEC", "300"))
        poll_sec = max(60, min(300, poll_sec))
        raw_feed = os.getenv("FAST_TRIGGER_ALPACA_FEED", "iex").strip().lower()
        if raw_feed not in ("iex", "sip", "delayed_sip"):
            raw_feed = "iex"
        return cls(
            enabled=_env_bool("FAST_TRIGGER_ENABLED", default=False),
            market="US",
            poll_interval_sec=poll_sec,
            data_provider=os.getenv("FAST_TRIGGER_DATA_PROVIDER", "alpaca").strip().lower(),
            alpaca_feed=raw_feed,
            hourly_blackout_post_scan_sec=int(os.getenv("FAST_TRIGGER_BLACKOUT_POST_SEC", "60")),
            kill_switch_max_scan_duration_s=float(os.getenv("FAST_TRIGGER_MAX_SCAN_DURATION_S", "120.0")),
            kill_switch_max_429_count=int(os.getenv("FAST_TRIGGER_MAX_429_COUNT", "3")),
            rate_limit_calls_per_min=int(os.getenv("FAST_TRIGGER_RPM", "30")),
            data_dir=os.getenv("FAST_TRIGGER_DATA_DIR", "data/fast_trigger"),
        )
