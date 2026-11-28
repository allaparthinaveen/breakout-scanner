"""Fail-safe feature flags and startup safety guards for the options engine.

Design rules:
- Zero import side effects (does not read disk or mutate os.environ on import).
- All operational flags default to OFF / shadow / paper / dry-run.
- OPTIONS_MODE=live and any non-paper OPTIONS_ALPACA_ENV are refused unconditionally.
- Startup safety refuses any imported trading/order-placement client module.
- Reads only OPTIONS_* keys so legacy ALPACA_* / TELEGRAM_* variables are ignored.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping

ALLOWED_MODES: frozenset[str] = frozenset({"shadow", "paper"})
ALLOWED_ALPACA_ENVS: frozenset[str] = frozenset({"paper"})
ALLOWED_ALPACA_FEEDS: frozenset[str] = frozenset({"indicative", "opra"})

FORBIDDEN_TRADING_MODULE_PREFIXES: tuple[str, ...] = (
    "alpaca.trading",
    "alpaca_trade_api",
)

_TRUE_VALUES: frozenset[str] = frozenset({"1", "true", "yes", "on"})
_FALSE_VALUES: frozenset[str] = frozenset({"0", "false", "no", "off", ""})


class OptionsConfigError(ValueError):
    """Raised when options flags or runtime safety checks fail."""


def _parse_dotenv(path: Path) -> dict[str, str]:
    """Minimal stdlib .env parser with no side effects."""
    parsed: dict[str, str] = {}
    if not path.is_file():
        return parsed

    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue

        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not key:
            continue

        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].rstrip()

        parsed[key] = value
    return parsed


def _parse_bool(raw: str | None, *, default: bool, name: str) -> bool:
    if raw is None:
        return default
    normalized = raw.strip().lower()
    if normalized in _TRUE_VALUES:
        return True
    if normalized in _FALSE_VALUES:
        return False
    raise OptionsConfigError(f"Invalid boolean for {name}: {raw!r}")


def _clean_optional_str(raw: str | None) -> str | None:
    if raw is None:
        return None
    stripped = raw.strip()
    return stripped if stripped else None


def _parse_choice(
    raw: str | None,
    *,
    default: str,
    allowed: frozenset[str],
    name: str,
) -> str:
    value = default if (raw is None or not raw.strip()) else raw.strip().lower()
    if value not in allowed:
        allowed_str = ", ".join(sorted(allowed))
        raise OptionsConfigError(
            f"Refused {name}={value!r}; allowed values: {allowed_str}"
        )
    return value


@dataclass(frozen=True)
class OptionsFlags:
    """Immutable validated configuration for the options signal engine."""

    enabled: bool = False
    us_enabled: bool = False
    nse_enabled: bool = False
    mode: str = "shadow"
    h1a_enabled: bool = False
    h1b_enabled: bool = False
    h2_enabled: bool = False
    h3_enabled: bool = False
    stream_enabled: bool = False
    telegram_enabled: bool = False
    dry_run_alerts: bool = True
    telegram_bot_token: str | None = field(default=None, repr=False)
    telegram_chat_id: str | None = None
    alpaca_key_id: str | None = field(default=None, repr=False)
    alpaca_secret: str | None = field(default=None, repr=False)
    alpaca_env: str = "paper"
    alpaca_data_feed: str = "indicative"
    data_dir: Path = Path("options/var")

    def __post_init__(self) -> None:
        if self.mode not in ALLOWED_MODES:
            allowed_str = ", ".join(sorted(ALLOWED_MODES))
            raise OptionsConfigError(
                f"Refused OPTIONS_MODE={self.mode!r}; allowed values: {allowed_str}"
            )
        if self.alpaca_env not in ALLOWED_ALPACA_ENVS:
            allowed_str = ", ".join(sorted(ALLOWED_ALPACA_ENVS))
            raise OptionsConfigError(
                f"Refused OPTIONS_ALPACA_ENV={self.alpaca_env!r}; allowed values: {allowed_str}"
            )
        if self.alpaca_data_feed not in ALLOWED_ALPACA_FEEDS:
            allowed_str = ", ".join(sorted(ALLOWED_ALPACA_FEEDS))
            raise OptionsConfigError(
                f"Refused OPTIONS_ALPACA_DATA_FEED={self.alpaca_data_feed!r}; allowed values: {allowed_str}"
            )

    @property
    def us_active(self) -> bool:
        return self.enabled and self.us_enabled

    @property
    def nse_active(self) -> bool:
        return self.enabled and self.nse_enabled

    @property
    def any_lane_active(self) -> bool:
        return self.us_active or self.nse_active

    @property
    def alerts_outbox_dir(self) -> Path:
        return self.data_dir / "alerts_outbox"

    @property
    def can_send_telegram(self) -> bool:
        return self.enabled and self.telegram_enabled and not self.dry_run_alerts


def assert_no_trading_client_imported(
    loaded_modules: Mapping[str, object] | None = None,
) -> None:
    """Fail startup if any order-placement/trading client module is loaded (R5)."""
    modules = sys.modules if loaded_modules is None else loaded_modules
    offenders = sorted(
        mod_name
        for mod_name in modules
        if any(
            mod_name == prefix or mod_name.startswith(f"{prefix}.")
            for prefix in FORBIDDEN_TRADING_MODULE_PREFIXES
        )
    )
    if offenders:
        raise OptionsConfigError(
            "Refused startup: forbidden trading client module(s) imported: "
            + ", ".join(offenders)
        )


def verify_startup_safety(
    flags: OptionsFlags,
    *,
    loaded_modules: Mapping[str, object] | None = None,
) -> None:
    """Run all R5 startup safety checks (shadow/paper only, paper env, no trading client)."""
    if flags.mode not in ALLOWED_MODES:
        raise OptionsConfigError(f"Refused OPTIONS_MODE={flags.mode!r}")
    if flags.alpaca_env not in ALLOWED_ALPACA_ENVS:
        raise OptionsConfigError(f"Refused OPTIONS_ALPACA_ENV={flags.alpaca_env!r}")
    assert_no_trading_client_imported(loaded_modules=loaded_modules)


def load_flags(
    env: Mapping[str, str] | None = None,
    dotenv_path: Path | str | None = None,
) -> OptionsFlags:
    """Load and validate OPTIONS_* feature flags without side effects.

    - When ``env`` is provided, reads only from ``env`` (and optional ``dotenv_path``
      as lower-precedence defaults) without touching ``os.environ`` or CWD ``.env``.
    - When ``env`` is ``None``, loads CWD ``.env`` (or ``dotenv_path``) if present
      and overlays ``os.environ``.
    """
    merged: dict[str, str] = {}
    if env is None:
        env_file = Path(dotenv_path) if dotenv_path is not None else Path(".env")
        merged.update(_parse_dotenv(env_file))
        merged.update(os.environ)
    else:
        if dotenv_path is not None:
            merged.update(_parse_dotenv(Path(dotenv_path)))
        merged.update(env)

    data_dir_raw = _clean_optional_str(merged.get("OPTIONS_DATA_DIR"))
    data_dir = Path(data_dir_raw) if data_dir_raw is not None else Path("options/var")

    return OptionsFlags(
        enabled=_parse_bool(merged.get("OPTIONS_ENABLED"), default=False, name="OPTIONS_ENABLED"),
        us_enabled=_parse_bool(merged.get("OPTIONS_US_ENABLED"), default=False, name="OPTIONS_US_ENABLED"),
        nse_enabled=_parse_bool(merged.get("OPTIONS_NSE_ENABLED"), default=False, name="OPTIONS_NSE_ENABLED"),
        mode=_parse_choice(
            merged.get("OPTIONS_MODE"),
            default="shadow",
            allowed=ALLOWED_MODES,
            name="OPTIONS_MODE",
        ),
        h1a_enabled=_parse_bool(merged.get("OPTIONS_H1A_ENABLED"), default=False, name="OPTIONS_H1A_ENABLED"),
        h1b_enabled=_parse_bool(merged.get("OPTIONS_H1B_ENABLED"), default=False, name="OPTIONS_H1B_ENABLED"),
        h2_enabled=_parse_bool(merged.get("OPTIONS_H2_ENABLED"), default=False, name="OPTIONS_H2_ENABLED"),
        h3_enabled=_parse_bool(merged.get("OPTIONS_H3_ENABLED"), default=False, name="OPTIONS_H3_ENABLED"),
        stream_enabled=_parse_bool(
            merged.get("OPTIONS_STREAM_ENABLED"), default=False, name="OPTIONS_STREAM_ENABLED"
        ),
        telegram_enabled=_parse_bool(
            merged.get("OPTIONS_TELEGRAM_ENABLED"), default=False, name="OPTIONS_TELEGRAM_ENABLED"
        ),
        dry_run_alerts=_parse_bool(
            merged.get("OPTIONS_DRY_RUN_ALERTS"), default=True, name="OPTIONS_DRY_RUN_ALERTS"
        ),
        telegram_bot_token=_clean_optional_str(merged.get("OPTIONS_TELEGRAM_BOT_TOKEN")),
        telegram_chat_id=_clean_optional_str(merged.get("OPTIONS_TELEGRAM_CHAT_ID")),
        alpaca_key_id=_clean_optional_str(merged.get("OPTIONS_ALPACA_KEY_ID")),
        alpaca_secret=_clean_optional_str(merged.get("OPTIONS_ALPACA_SECRET")),
        alpaca_env=_parse_choice(
            merged.get("OPTIONS_ALPACA_ENV"),
            default="paper",
            allowed=ALLOWED_ALPACA_ENVS,
            name="OPTIONS_ALPACA_ENV",
        ),
        alpaca_data_feed=_parse_choice(
            merged.get("OPTIONS_ALPACA_DATA_FEED"),
            default="indicative",
            allowed=ALLOWED_ALPACA_FEEDS,
            name="OPTIONS_ALPACA_DATA_FEED",
        ),
        data_dir=data_dir,
    )
