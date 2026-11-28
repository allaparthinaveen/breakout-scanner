"""P0 safety-rail tests for options.core.flags (Plan v3)."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from options.core.flags import (
    OptionsConfigError,
    OptionsFlags,
    assert_no_trading_client_imported,
    load_flags,
    verify_startup_safety,
)


def test_all_flags_default_safe_and_off() -> None:
    flags = load_flags(env={})

    assert flags.enabled is False
    assert flags.us_enabled is False
    assert flags.nse_enabled is False
    assert flags.mode == "shadow"
    assert flags.h1a_enabled is False
    assert flags.h1b_enabled is False
    assert flags.h2_enabled is False
    assert flags.h3_enabled is False
    assert flags.stream_enabled is False
    assert flags.telegram_enabled is False
    assert flags.dry_run_alerts is True
    assert flags.telegram_bot_token is None
    assert flags.telegram_chat_id is None
    assert flags.alpaca_key_id is None
    assert flags.alpaca_secret is None
    assert flags.alpaca_env == "paper"
    assert flags.alpaca_data_feed == "indicative"
    assert flags.data_dir == Path("options/var")
    assert flags.alerts_outbox_dir == Path("options/var/alerts_outbox")
    assert flags.us_active is False
    assert flags.nse_active is False
    assert flags.any_lane_active is False
    assert flags.can_send_telegram is False


@pytest.mark.parametrize("bad_mode", ["live", "LIVE", "Live", "prod", "real", "margin"])
def test_live_and_unknown_modes_refused_even_when_disabled(bad_mode: str) -> None:
    with pytest.raises(OptionsConfigError, match="OPTIONS_MODE"):
        load_flags(env={"OPTIONS_ENABLED": "false", "OPTIONS_MODE": bad_mode})


@pytest.mark.parametrize(
    "good_mode,expected",
    [("shadow", "shadow"), ("SHADOW", "shadow"), ("paper", "paper"), ("Paper", "paper")],
)
def test_shadow_and_paper_modes_allowed(good_mode: str, expected: str) -> None:
    flags = load_flags(env={"OPTIONS_MODE": good_mode})
    assert flags.mode == expected


@pytest.mark.parametrize("bad_env", ["live", "LIVE", "prod", "production", "sandbox", "real"])
def test_non_paper_alpaca_env_refused_even_when_disabled(bad_env: str) -> None:
    with pytest.raises(OptionsConfigError, match="OPTIONS_ALPACA_ENV"):
        load_flags(env={"OPTIONS_ENABLED": "false", "OPTIONS_ALPACA_ENV": bad_env})


def test_direct_dataclass_construction_enforces_safety_invariants() -> None:
    with pytest.raises(OptionsConfigError, match="OPTIONS_MODE"):
        OptionsFlags(mode="live")
    with pytest.raises(OptionsConfigError, match="OPTIONS_ALPACA_ENV"):
        OptionsFlags(alpaca_env="live")
    with pytest.raises(OptionsConfigError, match="OPTIONS_ALPACA_DATA_FEED"):
        OptionsFlags(alpaca_data_feed="sip")


def test_invalid_boolean_and_feed_refused() -> None:
    with pytest.raises(OptionsConfigError, match="OPTIONS_ENABLED"):
        load_flags(env={"OPTIONS_ENABLED": "maybe"})
    with pytest.raises(OptionsConfigError, match="OPTIONS_ALPACA_DATA_FEED"):
        load_flags(env={"OPTIONS_ALPACA_DATA_FEED": "sip"})


def test_master_switch_gates_lanes_and_telegram() -> None:
    off = load_flags(
        env={
            "OPTIONS_ENABLED": "false",
            "OPTIONS_US_ENABLED": "true",
            "OPTIONS_NSE_ENABLED": "true",
            "OPTIONS_TELEGRAM_ENABLED": "true",
            "OPTIONS_DRY_RUN_ALERTS": "false",
        }
    )
    assert off.us_active is False
    assert off.nse_active is False
    assert off.any_lane_active is False
    assert off.can_send_telegram is False

    on = load_flags(
        env={
            "OPTIONS_ENABLED": "true",
            "OPTIONS_US_ENABLED": "true",
            "OPTIONS_TELEGRAM_ENABLED": "true",
            "OPTIONS_DRY_RUN_ALERTS": "false",
        }
    )
    assert on.us_active is True
    assert on.nse_active is False
    assert on.any_lane_active is True
    assert on.can_send_telegram is True


def test_legacy_env_keys_never_bleed_into_options_flags() -> None:
    flags = load_flags(
        env={
            "ALPACA_API_KEY": "legacy-key",
            "ALPACA_SECRET_KEY": "legacy-secret",
            "TELEGRAM_BOT_TOKEN": "legacy-bot",
            "TELEGRAM_CHAT_ID": "legacy-chat",
        }
    )
    assert flags.alpaca_key_id is None
    assert flags.alpaca_secret is None
    assert flags.telegram_bot_token is None
    assert flags.telegram_chat_id is None


def test_dotenv_example_parses_with_safe_defaults() -> None:
    example_path = Path(__file__).resolve().parents[1] / ".env.options.example"
    flags = load_flags(env={}, dotenv_path=example_path)
    assert flags == load_flags(env={})


def test_env_overrides_dotenv_without_mutating_os_environ(tmp_path: Path) -> None:
    dotenv = tmp_path / ".env"
    dotenv.write_text(
        'OPTIONS_ENABLED=false\nOPTIONS_MODE="shadow"\nOPTIONS_ALPACA_KEY_ID=file-key\n'
        "OPTIONS_DATA_DIR=/var/lib/options\n",
        encoding="utf-8",
    )
    before = dict(os.environ)
    flags = load_flags(
        env={"OPTIONS_ENABLED": "true", "OPTIONS_MODE": "paper"},
        dotenv_path=dotenv,
    )
    assert flags.enabled is True
    assert flags.mode == "paper"
    assert flags.alpaca_key_id == "file-key"
    assert flags.data_dir == Path("/var/lib/options")
    assert flags.alerts_outbox_dir == Path("/var/lib/options/alerts_outbox")
    assert dict(os.environ) == before


def test_secrets_are_redacted_in_repr() -> None:
    flags = load_flags(
        env={
            "OPTIONS_TELEGRAM_BOT_TOKEN": "secret-tg-token",
            "OPTIONS_ALPACA_KEY_ID": "secret-key-id",
            "OPTIONS_ALPACA_SECRET": "secret-alpaca-val",
        }
    )
    rendered = repr(flags)
    assert "secret-tg-token" not in rendered
    assert "secret-key-id" not in rendered
    assert "secret-alpaca-val" not in rendered


def test_startup_safety_rejects_trading_client_imports() -> None:
    flags = load_flags(env={})
    verify_startup_safety(flags, loaded_modules={"alpaca.data": object()})

    with pytest.raises(OptionsConfigError, match="alpaca.trading"):
        verify_startup_safety(flags, loaded_modules={"alpaca.trading.client": object()})

    with pytest.raises(OptionsConfigError, match="alpaca_trade_api"):
        assert_no_trading_client_imported(loaded_modules={"alpaca_trade_api": object()})


def test_importing_options_does_not_touch_legacy_or_trading_packages() -> None:
    assert "breakout_scanner" not in sys.modules
    assert_no_trading_client_imported()
