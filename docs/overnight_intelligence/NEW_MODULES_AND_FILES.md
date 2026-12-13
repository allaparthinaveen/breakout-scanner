# New Modules and Changed Files Inventory

- **Feature Branch:** `feature/overnight-premarket-intelligence`

---

## 1. New Files Added

### Core Package (`breakout_scanner/overnight_intelligence/`)
| File | Responsibility |
|---|---|
| `breakout_scanner/overnight_intelligence/__init__.py` | Public API exports for the overnight/pre-market intelligence package. |
| `breakout_scanner/overnight_intelligence/config.py` | Dataclass configuration schema + YAML/env loader (`OVERNIGHT_INTELLIGENCE_ENABLED`, default `false`). |
| `breakout_scanner/overnight_intelligence/models.py` | Strongly typed equity-only domain models (`DataStatus`, `SessionPhase`, `PreTriggerAlertState` [10 states], `ExtendedHoursQuote`, `NewsArticle`, `NewsCatalyst`, `TechnicalContext`, `RemainingMoveAssessment`, `MarketContextSnapshot`, `OpenConfirmationResult`, `PreMarketOpportunity`). |
| `breakout_scanner/overnight_intelligence/providers/base.py` | `ExtendedHoursDataProvider` & `NewsDataProvider` ABCs + `USMarketClock` (`America/New_York` internal, `Asia/Singapore` display, NYSE holidays & DST). |
| `breakout_scanner/overnight_intelligence/providers/alpaca_provider.py` | Batched Alpaca Data API v2 snapshots/bars + v1beta1 news adapter (`iex`/`sip`/`overnight`, explicit `feed_scope`, zero fabrication). |
| `breakout_scanner/overnight_intelligence/providers/finnhub_provider.py` | Finnhub free-tier (60 rpm paced) company & general news adapter + partial quote adapter (explicitly marks L1 book unavailable). |
| `breakout_scanner/overnight_intelligence/providers/longbridge_provider.py` | Verified Longbridge OpenAPI US LV1 pre-market/overnight + `ContentContext` adapter (returns `UNAVAILABLE` cleanly when credentials/SDK absent). |
| `breakout_scanner/overnight_intelligence/providers/yfinance_fallback.py` | Strictly non-fabricated Yahoo Finance OHLCV/fallback wrapper (`allow_synthetic_fallback=False`). |
| `breakout_scanner/overnight_intelligence/providers/__init__.py` | `CompositeQuoteRouter` and `CompositeNewsRouter`. |
| `breakout_scanner/overnight_intelligence/technical_context.py` | Reuses existing `BreakoutEngine` `Setup` + adds RSI(14), daily ATR(14), intraday VWAP (strict), opening range, next swing resistance, trigger distance. |
| `breakout_scanner/overnight_intelligence/news_intelligence.py` | 11-category catalyst classifier, canonical URL + Jaccard headline dedup, staleness/future-leakage filter, 7-question evaluator. |
| `breakout_scanner/overnight_intelligence/remaining_move.py` | Core `$5 / $7.50 / $10` remaining movement engine, 2–5d ATR/historical envelope, overhead resistance, friction, R:R, and `LATE_CHASE / MOVE_EXHAUSTED` rejection. |
| `breakout_scanner/overnight_intelligence/market_context.py` | `SPY`/`QQQ`/`IWM`/`SMH`/`XLK`/sector ETF context, broad downside risk flag, and company-specific vs. sector/market move attribution. |
| `breakout_scanner/overnight_intelligence/pre_trigger_engine.py` | Configurable proximity tiers (`5%/3%/1%/0%`), 10-state machine, SQLite WAL session-scoped alert deduplication store. |
| `breakout_scanner/overnight_intelligence/open_confirmation.py` | Separate post-9:30 ET regular-session open confirmation evaluator (6 outcomes). |
| `breakout_scanner/overnight_intelligence/ranking.py` | Explainable 10-component ranking model with transparent penalties & zero-opportunity support. |
| `breakout_scanner/overnight_intelligence/telegram_alerts.py` | Dedicated HTML-escaped Telegram formatters (`PRE-MARKET SWING OPPORTUNITY`, `PRE-MARKET EARLY ALERT`, `MARKET-OPEN CONFIRMATION`). |
| `breakout_scanner/overnight_intelligence/orchestrator.py` | `OvernightIntelligenceEngine` two-stage watchlist scanner (fast technical screen → targeted news fetch → ranking → open confirmation). |
| `breakout_scanner/overnight_intelligence/replay_backtest.py` | Strict point-in-time historical replay comparing `existing_scanner_alone`, `new_intelligence_alone`, and `combined_scanner`. |

### Configuration, CLI, Tests & Security
| File | Responsibility |
|---|---|
| `config/overnight_intelligence.yaml` | Externalized thresholds & provider preferences (`enabled: false` by default). |
| `premarket_scan.py` | Standalone CLI runner (`--dry-run`, `--symbols`, `--notify`). |
| `tests/test_overnight_intelligence.py` | Unit, holiday/DST, provider, replay, and Section 13 bug-fix regression tests. |
| `.dockerignore` | Prevents `.env`, `.git/`, `venv/`, `data/`, `logs/`, `options/` from entering Docker images. |
| `docs/overnight_intelligence/*.md` | All 10 required implementation, design, validation, and rollout documents. |

---

## 2. Modified Existing Files (Surgical, Backward-Compatible Only)

| File | Exact Change |
|---|---|
| `breakout_scanner/providers/yfinance_provider.py` | Added `allow_synthetic_fallback` flag + explicit `is_synthetic_spread`, `quote_data_status`, `volume_data_status`. |
| `breakout_scanner/safeguards.py` | Read `safeguards.max_spread_pct` & `min_liquidity_volume` first (fallback to `risk.*`). |
| `breakout_scanner/rejection_gate.py` | Added opt-in `use_statutory_friction` toggle to enforce `MarketFrictionEngine`. |
| `breakout_scanner/portfolio_guard.py` | Included `realized_daily_pnl` losses in `current_daily_risk`. |
| `breakout_scanner/slate.py` | Threaded optional `realized_daily_pnl` into `DailyRiskBudgetEngine.allocate_slate()`. |
| `breakout_scanner/portfolio_state.py` | Locked `load()`, added `os.fsync()` in `save()`, whitelisted `"TIME_STOP_10D"` exit events. |
| `breakout_scanner/exit_rules.py` | Fixed `shares == 1` TP1 scaling double-count bug. |
| `breakout_scanner/scanner.py` | Retained `last_scan_dfs` for live MTM; fixed `MarketSession` → `MarketSessionManager` and missing `import sys`. |
| `breakout_scanner/scheduler.py` | Passed `symbol_dfs` + `cfg` to `update_market_data()`, passed `realized_daily_pnl` to slate, redacted Telegram exception tokens, added 2× retry without poisoning dedup on failure. |
| `breakout_scanner/heartbeat.py` | Fixed `check_health()` to mark `STOPPED`/`DEGRADED`/`ERROR` unhealthy. |
| `breakout_scanner/telegram_formatter.py` | Added `html.escape()` to secondary HTML formatters (`format_instant_alert_html`, `format_daily_briefing_html`, `format_actionable_slate_html`). |
| `breakout_scanner/audit_ledger.py` | Added `fcntl.flock` + `os.fsync()` on writes. |
| `tools/run_ablation_study.py` | Removed future-`mfe_r` lookahead proxy and fake 50/30/20 regime slicing. |
| `production_daemon.py` | Redacted Telegram heartbeat error strings; added strictly feature-flagged optional pre-market schedule hook (`enabled: false` by default). |
| `.env.example` | Documented optional `OVERNIGHT_INTELLIGENCE_ENABLED`, `FINNHUB_API_KEY`, `ALPACA_*`, and `LONGBRIDGE_*` variables. |
