# Implementation Summary — Overnight & Pre-Market US Stock Intelligence

- **Repository:** `allaparthinaveen/breakout-scanner`
- **Feature Branch:** `feature/overnight-premarket-intelligence` (created off `main` @ `d7b613a`; `main` untouched)
- **Scope:** US stock BUY/SELL swing trading (`2–5 trading days`, configurable `$5 / $7.50 / $10` remaining movement analysis). **Zero options logic; zero live broker orders; 100% backward compatible.**

---

## 1. Executive Highlights

1. **New Modular Intelligence Engine (`breakout_scanner/overnight_intelligence/`):**
   - Scans the existing **`215`-stock US watchlist** (`config/us_watchlist.txt`) before regular market open (`America/New_York` internal, `Asia/Singapore` display, NYSE holidays & DST aware).
   - **Pluggable Zero-Fabrication Providers:** Finnhub (free 60 rpm primary news), Alpaca (batched 50-symbol snapshots + Benzinga news using existing `.env` keys; explicitly tags `feed=iex` limitations), Longbridge OpenAPI (ready US LV1 pre-market/overnight + `ContentContext` adapter), and Yahoo Finance fallback (`allow_synthetic_fallback=False`).
   - **Remaining `$5 / $7.50 / $10` Movement Engine (`remaining_move.py`):** Computes 2–5d ATR/historical movement envelope, overnight move already consumed, overhead resistance, execution friction, R:R, and enforces **`LATE_CHASE / MOVE_EXHAUSTED`** rejection while scoring/labeling `$5`, `$7.50`, and `$10` realism across price tiers (`$30` vs `$300`).
   - **News & Catalyst Engine (`news_intelligence.py`):** 11 catalyst categories, canonical URL + headline similarity dedup, staleness & future-leakage filter, 7-question evaluation, and strict **no-news-only BUY/SELL** guard.
   - **Pre-Trigger Alert Engine (`pre_trigger_engine.py`):** Configurable `5% / 3% / 1% / 0%` proximity tiers, 10-state machine, SQLite WAL session-scoped dedup resetting each US trading day.
   - **Separate Market-Open Confirmation (`open_confirmation.py`):** Pre-market triggers NEVER auto-confirm; post-09:30 ET evaluation outputs one of 6 explicit outcomes (`CONFIRMED BUY`, `CONFIRMED SELL`, `WAIT FOR RETEST`, `WAIT FOR CONFIRMATION`, `MOVE EXHAUSTED`, `REJECTED`).
   - **Explainable Ranking & Telegram Alerts:** 10-component transparent scoring (zero uncalibrated probability claims, `0` opportunities valid, max `5`/day) + dedicated HTML-escaped Telegram cards (`2–5 trading days`).

2. **Verified Section 13 Existing Scanner Bug Fixes (12 Fixes):**
   - Live MTM real OHLCV DataFrames + `cfg` + `TIME_STOP_10D` Telegram whitelist; TP1 `shares==1` double-count fix; `safeguards.*` spread/volume config reading; realized daily loss deducted from `DailyRiskBudgetEngine`; opt-in `MarketFrictionEngine` enforcement; non-synthetic quote metadata in `YFinanceProvider`; Telegram exception token redaction + 2× retry without dedup poisoning; secondary HTML formatter escaping (`M&M.NS`); `HeartbeatMonitor.check_health()` unhealthy status check; `scanner.py` `MarketSessionManager` & `import sys` fixes; locked `fsync()` writes on `audit_ledger.py` & `portfolio_state.py`; `.dockerignore`; removed lookahead `mfe_r` proxy & fake 50/30/20 regime slicing in `tools/run_ablation_study.py`.

3. **Verification Results:**
   - **Test Suite:** **352 / 352 PASSED** (`339` existing + `13` new tests; `0` failures).
   - **Point-in-Time Historical Replay (`15` real US stocks, `2023-11-21 → 2026-10-20`, `730` trading days):**
     - `existing_scanner_alone`: `60` trades · `51.67%` WR · PF `0.777` · `+0.109R` · Max DD `7.04%` · `5.0%` late entry
     - `new_intelligence_alone`: `326` trades · `59.20%` WR · PF `1.533` · `+0.269R` · Max DD `7.07%` · `0.0%` late entry
     - **`combined_scanner`:** **`170` trades · `62.94%` WR · PF `1.653` · `+0.347R` · Max DD `6.24%` · `0.0%` late entry** *(with honest survivorship & daily-open-proxy caveats documented in `BACKTEST_COMPARISON.md`)*.

---

## 2. Deliverable Document Index (`docs/overnight_intelligence/`)
1. `IMPLEMENTATION_SUMMARY.md` *(this file)*
2. `ARCHITECTURE_CHANGES.md`
3. `NEW_MODULES_AND_FILES.md`
4. `DATA_PROVIDER_EVALUATION.md`
5. `NEWS_INTELLIGENCE_DESIGN.md`
6. `PREMARKET_ALERT_DESIGN.md`
7. `RISK_AND_SAFETY_REVIEW.md`
8. `TEST_RESULTS.md`
9. `BACKTEST_COMPARISON.md`
10. `DEPLOYMENT_AND_ROLLBACK.md`

---

## 3. Outstanding Decisions Requiring Human Approval Before Merge to `main`
1. **Add `FINNHUB_API_KEY` to `.env`** (free registration at finnhub.io) to enable primary company/macro news ingestion (currently falls back to Alpaca Benzinga news via existing `.env` keys).
2. **Pre-Market L1 Liquidity Upgrade Choice:** Decide whether to keep Alpaca free `feed=iex` (explicitly tagged as IEX-only thin pre-market liquidity), activate **Longbridge OpenAPI** (free consolidated US LV1 pre-market + overnight up to 500 symbols — adapter already built), or upgrade Alpaca to `feed=sip` (`$99/mo`).
3. **Dry-Run Sign-Off & Merge Approval:** Run `./venv/bin/python premarket_scan.py --symbols NVDA,MSFT,AMD,AVGO,META --dry-run` during US pre-market hours (`07:30–09:15 ET` / `20:30–22:15 SGT`), review live output, and approve merge of `feature/overnight-premarket-intelligence` → `main` (deployment remains strictly manual).
