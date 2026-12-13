# Risk, Safety & Existing Bug Remediation Review (Section 13)

## 1. Non-Negotiable Safety Boundaries Preserved
- **Zero live order execution:** Strictly read-only market-data and news `GET` calls; zero broker order endpoints imported or called.
- **Zero options logic:** Pure US equity BUY/SELL swing intelligence (`2-5 trading days`).
- **Existing VCP / BUY / SELL / Risk controls preserved:** Existing `BreakoutEngine`, `TradeRejectionGate`, `DailyRiskBudgetEngine`, `ProductionSafeguards`, and `PortfolioStateManager` remain authoritative and backward-compatible.
- **News cannot bypass technicals:** `allow_news_only_signals: false` enforced in `ranking.py` (`NO_TECHNICAL_SETUP` hard rejection).
- **Pre-market never auto-confirms entries:** Crossing a breakout level pre-market maps strictly to `OPENING_CONFIRMATION_PENDING`; regular-session `open_confirmation.py` (post-09:30 ET) is required to reach `CONFIRMED_ENTRY`.
- **Feature-flagged OFF by default:** `config/overnight_intelligence.yaml` (`enabled: false`) and `OVERNIGHT_INTELLIGENCE_ENABLED=false` ensure zero change to production EC2 until explicitly approved and enabled.

---

## 2. Critical Existing Scanner Bugs Fixed on Feature Branch

| # | Bug (Verified in Audit) | Fix Implemented | Regression Test |
|---|---|---|---|
| 1 | **Synthetic spreads & fabricated `volume=100000`** (`yfinance_provider.py:190-247`) | Added `allow_synthetic_fallback` flag + explicit `is_synthetic_spread`, `quote_data_status`, `volume_data_status`. Overnight intelligence always passes `allow_synthetic_fallback=False`. | `test_section13_bugfix_regressions` |
| 2 | **Ignored `safeguards.*` liquidity limits** (`safeguards.py:147,153`) | `check_liquidity_spread()` now reads `safeguards.max_spread_pct` & `safeguards.min_liquidity_volume` first, falling back to `risk.*`. | `test_section13_bugfix_regressions` |
| 3 | **Discarded `MarketFrictionEngine` statutory costs** (`rejection_gate.py:108`) | Added opt-in `use_statutory_friction` toggle (`max(setup.friction_r, statutory.friction_r)`); `remaining_move.py` always applies `MarketFrictionEngine` + actual quote spread. | `test_portfolio_risk_budget.py` |
| 4 | **Realized daily losses ignored in `DailyRiskBudgetEngine`** (`portfolio_guard.py:266`) | Added `realized_daily_pnl` parameter to `allocate_slate()` & `evaluate_setups()` and threaded from `scheduler.py`; realized losses now reduce remaining daily risk budget. | `test_section13_bugfix_regressions` |
| 5 | **Live MTM scalar fallback & dropped `TIME_STOP_10D` exits** (`scheduler.py:548`, `portfolio_state.py:388`) | `scanner.py` retains `last_scan_dfs`; `scheduler.py` passes `symbol_dfs` + `cfg` to `update_market_data()`; whitelisted `"TIME_STOP_10D"`; locked `load()` + added `os.fsync()` in `save()`. | `test_single_source_positions_parity.py`, `test_stage1_production_safety.py` |
| 6 | **TP1 single-share double-count** (`exit_rules.py:186,194`) | Fixed `shares == 1` branch to close cleanly (`remaining_shares = 0`, `status = CLOSED`, `exit_reason = TP1_FULL_EXIT`). | `test_section13_bugfix_regressions` |
| 7 | **Lookahead `mfe_r` proxy & fake 50/30/20 regime slices** (`tools/run_ablation_study.py:273-301`) | Removed both synthetic fallbacks; untagged trades route transparently to `Unscored (Missing PIT Score)` / `Unknown Regime`. | `test_section13_bugfix_regressions`, `test_phase3_ablation.py` |
| 8 | **Telegram token leak in exception logs & failed-send dedup lock** (`scheduler.py:338-384`, `production_daemon.py:326-346`) | Redacted all Telegram errors via `redact_secrets()`, added 2× retry on transient HTTP 429/5xx, stopped locking `report_signature` in dedup when delivery fails. | `test_scheduler.py` |
| 9 | **Unescaped HTML in secondary Telegram formatters** (`telegram_formatter.py:749-953`) | Added `html.escape()` on symbols, sectors, and rejection reasons (`M&M.NS`, `< 50`). | `test_section13_bugfix_regressions` |
| 10 | **`HeartbeatMonitor.check_health()` false-healthy bug** (`heartbeat.py:136-141`) | Returns `healthy=False` whenever `status` is `STOPPED`, `DEGRADED`, `ERROR`, or `FAILED`. | `test_section13_bugfix_regressions` |
| 11 | **Swallowed `ImportError` / `NameError` in `scanner.py`** (`lines 599, 694`) | Fixed `MarketSession` → `MarketSessionManager` and added `import sys` for real `stale_data_flag` & `process_rss_mb`. | `test_run_logging.py` |
| 12 | **Unlocked JSONL ledger & missing `.dockerignore`** (`audit_ledger.py:386`, `Dockerfile:31`) | Added `fcntl.flock` + `os.fsync()` in `audit_ledger.py`; added `.dockerignore` excluding `.env` & `.git/`. | `test_audit_ledger.py` |

---

## 3. Remaining Known Safety Limitations (Transparent Disclosure)
- **Alpaca Free Tier (`feed=iex`):** Extended-hours volume & spreads reflect IEX only (~2–3% US volume). Real consolidated pre-market liquidity requires either Longbridge OpenAPI US LV1 (free with account) or Alpaca `feed=sip` (`$99/mo`).
- **Sector Map Coverage:** `breakout_scanner/sectors.py` still covers ~160 curated tickers (unmapped US tickers fall back to `SPY` for attribution); expanding full 215-ticker sector metadata is recommended in a follow-up PR.
- **Static YAML Equity:** Real account equity still comes from YAML profiles since no live broker balance API is connected.
