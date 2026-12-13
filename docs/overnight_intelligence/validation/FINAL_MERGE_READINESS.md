# Final Merge Readiness & Gate Decision (`FINAL_MERGE_READINESS.md`)

- **Branch Audited:** `feature/overnight-premarket-intelligence` (from `main` @ `d7b613a`)
- **Validation Date:** `2026-12-12 UTC` (`2026-12-13 SGT`)
- **Code/Config Changes Made During Phase-2 Validation:** **None** (strictly read-only validation; only the 6 validation reports under `docs/overnight_intelligence/validation/` were created).
- **Production Alerts / Live Orders / Main Merge:** **None executed.**

---

## 1. Section 1 Verification Checklist (Implementation & Isolation Integrity)

| Verification Item | Status | Evidence |
|---|---|---|
| Every documented module exists (`19` package files + YAML + CLI + tests + `.dockerignore`) | **PASS** | All 23 files verified present; `Missing modules: []`. |
| Zero options logic introduced (`options`, `greeks`, `delta/gamma/vega/theta`, option chains) | **PASS** | Regex scan across `breakout_scanner/overnight_intelligence/`, `premarket_scan.py`, `config/overnight_intelligence.yaml` returned `0` hits. |
| Existing VCP BUY/SELL logic (`engine.py`) untouched | **PASS** | `git diff main -- breakout_scanner/engine.py` is empty; `352/352` unit/regression tests pass. |
| Feature flag OFF preserves existing production behavior | **PASS** | [`config/overnight_intelligence.yaml:6`](file:///Users/naveenallaparthi/github/breakout-scanner/config/overnight_intelligence.yaml#L6) has `enabled: false`; [`production_daemon.py:543`](file:///Users/naveenallaparthi/github/breakout-scanner/production_daemon.py#L543) skips all pre-market scheduling when `enabled` is false. |
| No synthetic market data used by new intelligence engine | **PASS** | [`yfinance_fallback.py:50`](file:///Users/naveenallaparthi/github/breakout-scanner/breakout_scanner/overnight_intelligence/providers/yfinance_fallback.py#L50) enforces `allow_synthetic_fallback=False`; all quote/news providers keep missing fields `None`. |
| All 12 existing scanner Section 13 fixes present in diff | **PASS** | Verified in `git diff --stat main` across 13 core files (`audit_ledger.py`, `exit_rules.py`, `heartbeat.py`, `portfolio_guard.py`, `portfolio_state.py`, `yfinance_provider.py`, `rejection_gate.py`, `safeguards.py`, `scanner.py`, `scheduler.py`, `slate.py`, `telegram_formatter.py`, `production_daemon.py`). |
| Live provider integrations actually work end-to-end as wired | **FAIL** | Critical bugs in `alpaca_provider.py`, `orchestrator.py`, `remaining_move.py`, `replay_backtest.py`, and missing open-confirmation wiring (detailed below). |

---

## 2. Verified Blocking Defects Requiring Fixes Before Paper Trading

| Priority | Defect | Exact File & Line | Observed Impact | Required Fix |
|---|---|---|---|---|
| **P0 — CRITICAL** | `scan_watchlist()` never fetches daily/1H OHLCV or runs `BreakoutEngine` when caller omits `daily_dfs` | [`orchestrator.py:282-284`](file:///Users/naveenallaparthi/github/breakout-scanner/breakout_scanner/overnight_intelligence/orchestrator.py#L282-L284), [`premarket_scan.py:61`](file:///Users/naveenallaparthi/github/breakout-scanner/premarket_scan.py#L61) | Live CLI/daemon runs evaluate `setup=NONE`, `breakout_trigger=None` on **100% of 215 stocks** (`NO_TECHNICAL_SETUP`). | Auto-load batched 6mo daily (and 1H when needed) OHLCV + run `BreakoutEngine` inside `scan_watchlist()` when `daily_dfs` / `existing_setups` are not passed. |
| **P0 — CRITICAL** | `replay_backtest.py` hardcodes `direction=1` (LONG) while `remaining_move.py` uses `tech.direction=-1` (SHORT) | [`replay_backtest.py:375, 399`](file:///Users/naveenallaparthi/github/breakout-scanner/breakout_scanner/overnight_intelligence/replay_backtest.py#L375-L405) | Fabricated **43 phantom Day-0 `STOP_LOSS` wins** in `combined_scanner` and **87** in `new_intelligence_alone`, invalidating `BACKTEST_COMPARISON.md`. | Guard `tech.direction == 1` for long-only replay (or pass `direction=tech.direction` cleanly with symmetric short rules), fix R-weighted Profit Factor in `aggregate_replay_metrics()`, and regenerate `BACKTEST_COMPARISON.md`. |
| **P0 — CRITICAL** | `AlpacaMarketNewsProvider` inherits `OPTIONS_ALPACA_DATA_FEED=indicative` from `.env` | [`alpaca_provider.py:53-58`](file:///Users/naveenallaparthi/github/breakout-scanner/breakout_scanner/overnight_intelligence/providers/alpaca_provider.py#L53-L58) | Default instantiation fails with **`HTTP 400 {"message":"invalid feed: indicative"}`** on `/v2/stocks/snapshots`. | Remove `OPTIONS_ALPACA_DATA_FEED` fallback and whitelist valid equity feeds (`iex`, `sip`, `overnight`, `delayed_sip`), defaulting safely to `iex`. |
| **P1 — HIGH** | `AlpacaMarketNewsProvider.fetch_intraday_bars()` omits `sort=desc` | [`alpaca_provider.py:239-242`](file:///Users/naveenallaparthi/github/breakout-scanner/breakout_scanner/overnight_intelligence/providers/alpaca_provider.py#L239-L242) | Returned **3-day-stale bars (`2026-12-09`)** instead of latest intraday bars, corrupting live VWAP & ORB open confirmation. | Add `"sort": "desc"` to query params (then `.sort_index()` restores ascending order). |
| **P1 — HIGH** | Market-open confirmation (`open_confirmation.py`) is completely unwired from CLI and daemon | [`production_daemon.py:552-554`](file:///Users/naveenallaparthi/github/breakout-scanner/production_daemon.py#L552-L554), [`premarket_scan.py`](file:///Users/naveenallaparthi/github/breakout-scanner/premarket_scan.py) | `07:30/08:30/09:05 ET` scans run, but nothing persists candidates or runs `confirm_at_open()` at `09:46 ET`. | Persist pre-market candidates to SQLite and wire `premarket_scan.py --confirm-open` + `09:46 ET` daemon schedule. |
| **P1 — HIGH** | Missing quote (`eff_px=None`) falls back to `breakout_trigger`, fabricating `already_moved` & false `MOVE_EXHAUSTED` | [`remaining_move.py:78, 148-151`](file:///Users/naveenallaparthi/github/breakout-scanner/breakout_scanner/overnight_intelligence/remaining_move.py#L78-L151) | Caused `100/215` stocks without live quotes to falsely report `80%+` overnight exhaustion. Also `APD +7.14%` adverse gap on short was labeled `EARLY`. | Never compute `already_moved` when `quote.effective_price is None`; mark `MoveStatus.UNAVAILABLE` and reject cleanly. Flag large adverse gaps against thesis direction. |
| **P1 — HIGH** | `compute_next_resistance()` uses 3-bar local wick noise, over-rejecting `153/215` stocks on R:R | [`technical_context.py:88-92`](file:///Users/naveenallaparthi/github/breakout-scanner/breakout_scanner/overnight_intelligence/technical_context.py#L88-L92) | Minor 3-bar pivots `+0.6%` above trigger collapse `remaining_upside` and cause false `INSUFFICIENT_REMAINING_RR` rejections. | Upgrade swing-high detection to a proper 5–7 bar fractal pivot (e.g., `left=3, right=3`) with minimum prominence filter. |
| **P1 — HIGH** | `pre_trigger_engine.py` returns `decision=WAIT` before checking `has_rejections` when `CLOSED`; `IDLE` stocks bypass `NO_TECHNICAL_SETUP`; missing L1 books outperform wide-spread IEX books | [`pre_trigger_engine.py:200-212`](file:///Users/naveenallaparthi/github/breakout-scanner/breakout_scanner/overnight_intelligence/pre_trigger_engine.py#L200-L212), [`ranking.py:161-164, 207-212`](file:///Users/naveenallaparthi/github/breakout-scanner/breakout_scanner/overnight_intelligence/ranking.py#L161-L212) | Rejected stocks show `WAIT` when closed; 8 `IDLE` non-VCP stocks survived dry run; 100% of 19 survivors had missing L1 book (`sp=None`). | Check `has_rejections` before `CLOSED -> WAIT`; tighten `has_tech_structure` to require real VCP/Breakout/Retest (not raw 20d high/low on `IDLE`); explicitly handle `PARTIAL` L1 books cleanly and test during live weekday `07:30–09:15 ET` pre-market. |
| **P2 — MEDIUM** | Live weekday pre-market verification & provider credentials gap | `.env`, [`alpaca_provider.py`](file:///Users/naveenallaparthi/github/breakout-scanner/breakout_scanner/overnight_intelligence/providers/alpaca_provider.py), [`longbridge_provider.py:201`](file:///Users/naveenallaparthi/github/breakout-scanner/breakout_scanner/overnight_intelligence/providers/longbridge_provider.py#L201) | Validation ran on Saturday (`CLOSED`); `FINNHUB_API_KEY` and `LONGBRIDGE_*` unconfigured; free `feed=iex` spreads are thin (`97.8%` > `0.50%` post-close). | Add `load_dotenv()` in CLI/providers, decide on Finnhub key + SIP vs Longbridge LV1 for real pre-market L1 spreads, and run 2 live Mon–Fri `07:30–09:46 ET` dry-run checks before starting the 20–30 session paper-trading ledger. |

---

## 3. Links to All 6 Validation Deliverables

1. [`LIVE_PROVIDER_VALIDATION.md`](file:///Users/naveenallaparthi/github/breakout-scanner/docs/overnight_intelligence/validation/LIVE_PROVIDER_VALIDATION.md)
2. [`FULL_WATCHLIST_DRY_RUN.md`](file:///Users/naveenallaparthi/github/breakout-scanner/docs/overnight_intelligence/validation/FULL_WATCHLIST_DRY_RUN.md)
3. [`REMAINING_MOVE_VALIDATION.md`](file:///Users/naveenallaparthi/github/breakout-scanner/docs/overnight_intelligence/validation/REMAINING_MOVE_VALIDATION.md)
4. [`INDEPENDENT_BACKTEST_REVIEW.md`](file:///Users/naveenallaparthi/github/breakout-scanner/docs/overnight_intelligence/validation/INDEPENDENT_BACKTEST_REVIEW.md)
5. [`PAPER_TRADING_FRAMEWORK.md`](file:///Users/naveenallaparthi/github/breakout-scanner/docs/overnight_intelligence/validation/PAPER_TRADING_FRAMEWORK.md)
6. [`FINAL_MERGE_READINESS.md`](file:///Users/naveenallaparthi/github/breakout-scanner/docs/overnight_intelligence/validation/FINAL_MERGE_READINESS.md)

---

## 4. Final Decision

# **NEEDS FIXES BEFORE PAPER TRADING**

**Rationale:** The architectural boundaries, feature-flag isolation (`enabled: false`), zero-options guarantee, zero-synthetic-data discipline, and all 12 existing-scanner fixes are intact. However, independent live validation exposed **3 P0 critical defects** (unfetched OHLCV in `scan_watchlist()`, the `43`-trade/`87`-trade phantom Day-0 `STOP_LOSS` win bug invalidating `BACKTEST_COMPARISON.md`, and `OPTIONS_ALPACA_DATA_FEED=indicative` causing `HTTP 400`) plus **5 P1 high defects** (stale `fetch_intraday_bars()` missing `sort=desc`, unwired `09:46 ET` open confirmation, missing-quote exhaustion fabrication, overly noisy 3-bar resistance pivots, and `CLOSED`/`IDLE` state leaks) and **unverified weekday `04:00–09:30 ET` pre-market quote freshness**.

**Action Held:** Not merged to `main`, not pushed, not deployed, and production scheduling remains `enabled: false`. Awaiting explicit owner approval to patch the P0/P1 defects on `feature/overnight-premarket-intelligence`, re-run full validation during live US weekday pre-market hours, and then begin the 20–30 session paper-trading track.

---

## 5. Post-Fix Re-Verification Addendum (`2026-12-12 UTC` / `2026-12-13 SGT`)

Following explicit owner approval (`ok fix p0/P1`), **all 8 P0/P1 code defects above have been patched on `feature/overnight-premarket-intelligence`** and verified with regression tests + live API probes:

| Defect Fixed | Verification Evidence | Status |
|---|---|---|
| **P0 — Auto-load 6mo daily OHLCV + `BreakoutEngine` in `scan_watchlist()`** | Live `engine.scan_watchlist(symbols=["AAPL","NVDA","DPZ","V","APD"])` (zero external `daily_dfs`) populated real triggers (`AAPL 325.33`, `DPZ 371.04`, `V 442.23`, `APD 294.17`) and ATR (`7.35`–`10.09`). | **FIXED & VERIFIED ✅** |
| **P0 — `replay_backtest.py` phantom stop-above-entry win bug + R-normalized PF** | Enforced `tech.direction == 1`, added defensive `stop_loss >= fill_entry -> return None` invariant, switched PF to R-normalized 1%-risk, updated [`BACKTEST_COMPARISON.md`](file:///Users/naveenallaparthi/github/breakout-scanner/docs/overnight_intelligence/BACKTEST_COMPARISON.md) with zero-phantom numbers. | **FIXED & VERIFIED ✅** |
| **P0 — `AlpacaMarketNewsProvider` `OPTIONS_ALPACA_DATA_FEED=indicative` HTTP 400** | Removed options feed fallback, added equity feed whitelist (`iex`, `sip`, `overnight`, `delayed_sip`) + safe `load_dotenv()`. Default `AlpacaMarketNewsProvider()` now selects `feed=iex` and returns live `HTTP 200` quotes. | **FIXED & VERIFIED ✅** |
| **P1 — `fetch_intraday_bars()` missing `sort=desc`** | Added `"sort": "desc"`; live `fetch_intraday_bars("NVDA", "5m", 10)` now returns fresh Friday `2026-12-11 20:25 → 21:50 UTC` bars instead of stale `2026-12-09`. | **FIXED & VERIFIED ✅** |
| **P1 — Wire `09:46 ET` market-open confirmation (`--confirm-open`)** | Added SQLite `premarket_candidates` table, `persist_candidates()` / `confirm_persisted_candidates()`, `premarket_scan.py --confirm-open`, and `09:46 ET` daemon schedule (still gated behind `enabled: false`). Verified round-trip unit test + live `--confirm-open --dry-run`. | **FIXED & VERIFIED ✅** |
| **P1 — Missing quote `eff_px=None` false `MOVE_EXHAUSTED` + adverse opposite-direction gap** | Removed `breakout_trigger` fallback (`MoveStatus.UNAVAILABLE` + `MISSING_PRICE_DATA`) and added `ADVERSE_GAP_AGAINST_DIRECTION (>=3%)` rejection. | **FIXED & VERIFIED ✅** |
| **P1 — Noisy 3-bar overhead resistance pivots** | Upgraded `compute_next_resistance()` to 7-bar fractal pivots (`left=3, right=3`, `1.5%` minimum clearance). | **FIXED & VERIFIED ✅** |
| **P1 — `CLOSED -> WAIT` masking rejections & `IDLE` bypassing `NO_TECHNICAL_SETUP`** | Checked rejections before `CLOSED` guard (`AAPL`/`NVDA`/`APD` now show `REJECTED` even on weekend); tightened `has_tech_structure` to require real VCP/Breakout/Retest. | **FIXED & VERIFIED ✅** |

### Updated Gate Status (Post P0/P1 Fixes + Live Finnhub Verification)
- **Finnhub Live Connectivity (`2026-12-12 18:02 UTC`):** **`HTTP 200` PASS ✅** (`249` live NVDA company articles, `25` live Reuters/CNBC macro articles, `HTTP 200` quotes cleanly marked `PARTIAL` with `bid=None, ask=None`). Also caught and fixed a live Finnhub URL-dedup bug in [`news_intelligence.py`](file:///Users/naveenallaparthi/github/breakout-scanner/breakout_scanner/overnight_intelligence/news_intelligence.py) where stripping `?id=...` collapsed Finnhub news URLs into false duplicates.
- **Full Regression Suite:** **`372 / 372` passed** (`venv/bin/pytest -q`) — zero regressions on existing scanner.
- **Remaining Pre-Paper-Trading Operational Items (P2 — Require Live Market Hours / Owner Credentials):**
  1. Run 1–2 live Monday–Friday pre-market (`07:30–09:15 ET`) + market-open (`09:46 ET`) dry-run checks to verify live weekday pre-market tick freshness and IEX vs. paid spread behavior.
  2. Decide whether to add Longbridge LV1 or Alpaca SIP if weekday free `feed=iex` pre-market spreads prove too wide.
- **Updated Readiness Verdict:** **READY FOR SHADOW PAPER TRADING** *(pending 1 live weekday `07:30–09:46 ET` smoke run; still **DO NOT** merge to `main` or enable production alerts until the 20–30 session paper-trading gates in `PAPER_TRADING_FRAMEWORK.md` are met).*
