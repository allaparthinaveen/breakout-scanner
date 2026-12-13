# Test Results & Regression Verification

- **Branch:** `feature/overnight-premarket-intelligence`
- **Python Runtime:** `Python 3.11.1` (`venv`), `pytest 9.2.0`
- **Execution Date:** `2026-12-11`

---

## 1. Full Test Suite Execution

### Command
```bash
venv/bin/pytest -q tests/
```

### Actual Recorded Output
```text
........................................................................ [ 20%]
........................................................................ [ 40%]
........................................................................ [ 61%]
........................................................................ [ 81%]
................................................................         [100%]
352 passed, 46 warnings in 50.84s
```

- **Total Tests Executed:** **352** (`339` pre-existing scanner tests + `13` new overnight intelligence & Section 13 bug-fix tests)
- **Passed:** **352 / 352 (100%)**
- **Failed:** **0**
- **Warnings:** `46` pre-existing `Pandas4Warning` deprecation notices from `exchange_calendars 4.13.2` on `pandas 3.1.1`.

---

## 2. New Test Suite Breakdown (`tests/test_overnight_intelligence.py`)

### Command
```bash
venv/bin/pytest -q tests/test_overnight_intelligence.py
```

### Actual Recorded Output
```text
13 passed, 4 warnings in 11.01s
```

| Test Case | Verified Behaviors |
|---|---|
| `test_overnight_gap_and_premarket_trigger_proximity` | Prev close `$100`, trigger `$110`, PM `$106` → `3.77%` distance, `+6.0%` gap, configurable `5% / 3% / 1% / 0%` proximity tier matching. |
| `test_premarket_trigger_crossing_never_auto_confirms` | Pre-market breakout above trigger maps strictly to `OPENING_CONFIRMATION_PENDING` (`WAIT`), never `CONFIRMED_ENTRY`. |
| `test_missing_extended_hours_data_never_fabricates_and_penalizes_confidence` | Missing bid/ask & PM volume remain `None` (`UNAVAILABLE`), apply explicit confidence penalties, never fabricate spreads/volume. |
| `test_stale_quote_rejected` | Stale quote timestamp (`DataStatus.STALE`) produces `STALE_QUOTE` rejection and `PreTriggerAlertState.REJECTED`. |
| `test_news_classification_dedup_staleness_and_future_guard` | Classifies earnings/AI/speculative catalysts, deduplicates canonical URLs & syndicated headlines, drops stale (`>36h`) and future-timestamped articles. |
| `test_news_alone_cannot_create_buy_signal` | Material positive earnings news on an `IDLE` symbol without technical structure is rejected (`NO_TECHNICAL_SETUP`). |
| `test_remaining_move_30_dollar_vs_300_dollar_stock_and_exhaustion` | `$300` stock (`$7.50` ATR) qualifies `$5/$10`; `$30` stock (`$0.90` ATR) marks `$10` unrealistic; `+$15` overnight jump rejected as `LATE_CHASE / MOVE_EXHAUSTED`. |
| `test_market_open_confirmation_continuation_reversal_and_retest` | Verifies post-9:30 ET `CONFIRMED BUY` (continuation + VWAP + tight spread), `REJECTED` (opening-bell fade below PM low), and `WAIT FOR RETEST` (holding pivot). |
| `test_alert_deduplication_and_session_reset` | SQLite WAL store blocks duplicate same-session/same-tier alerts, allows tighter proximity tier (`3%` → `1%`), and resets cleanly on next trading day. |
| `test_us_market_holidays_and_dst_transitions` | Christmas (`2026-12-25`) → `CLOSED`; Winter `EST` vs Summer `EDT` session phase shift at `13:30 UTC`; dual `ET | SGT` formatting; Sunday `20:30 ET` overnight mapped to Monday session. |
| `test_provider_adapters_and_telegram_formatting` | Verified mocked `AlpacaMarketNewsProvider`, `FinnhubNewsProvider`, unconfigured `LongbridgeProvider` (clean `UNAVAILABLE`), orchestrator, and HTML Telegram formatters (`2-5 trading days`). |
| `test_point_in_time_historical_replay_three_modes_and_no_future_news` | Verified 3-mode replay (`existing_scanner_alone`, `new_intelligence_alone`, `combined_scanner`) and proved future-dated negative news does not leak backward into earlier entries. |
| `test_section13_bugfix_regressions` | Verified all Section 13 fixes: `HeartbeatMonitor.check_health()` `STOPPED` detection, `shares==1` TP1 close, `safeguards.*` liquidity reading, realized daily loss budget deduction, non-synthetic `YFinanceProvider` quote flag, `M&amp;M.NS` HTML escaping, and non-lookahead ablation decomposition. |
