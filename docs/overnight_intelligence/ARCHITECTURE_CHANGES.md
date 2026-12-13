# Architecture Changes — Overnight & Pre-Market US Stock Intelligence

- **Feature Branch:** `feature/overnight-premarket-intelligence` (branched from `main` @ `d7b613a`)
- **Primary Principle:** Additive, independent modules preserving 100% of existing VCP breakout, retest, BUY/SELL, and risk-management logic. Zero options logic introduced.

---

## 1. High-Level Integration Architecture

```mermaid
flowchart TD
    subgraph Existing["Existing Production Scanner (100% Preserved)"]
        PD["production_daemon.py"] --> MMS["MultiMarketScheduler"]
        MMS --> SS["SessionScheduler.scan_and_alert()"]
        SS --> SCAN["MultiSymbolScanner + BreakoutEngine"]
        SCAN --> PS["PortfolioStateManager + exit_rules.py"]
        PS --> SLATE["SlatePipeline + TradeRejectionGate + DailyRiskBudgetEngine"]
        SLATE --> TG1["format_scan_report_html() -> Telegram"]
    end

    subgraph NewLayer["New Independent Module: breakout_scanner/overnight_intelligence/ (Feature-Flagged)"]
        HOOK["Optional Pre-Market Schedule<br/>07:30 / 08:30 / 09:05 ET<br/>(or CLI premarket_scan.py)"] --> ORCH["OvernightIntelligenceEngine"]
        ORCH --> QPROV["CompositeQuoteRouter<br/>Alpaca -> Longbridge -> YFinance Fallback"]
        ORCH --> NPROV["CompositeNewsRouter<br/>Finnhub -> Alpaca -> Longbridge"]
        ORCH --> MKT["MarketContextSnapshot<br/>SPY / QQQ / IWM / SMH / XLK"]
        ORCH --> TECH["TechnicalContext<br/>Reuses BreakoutEngine + RSI/VWAP/ORB"]
        ORCH --> REM["RemainingMoveAssessment<br/>$5 / $7.50 / $10 + LATE_CHASE / EXHAUSTED"]
        ORCH --> NEWS["NewsIntelligenceSummary<br/>11 Categories + Dedup + No-News-Only Rule"]
        ORCH --> RANK["Explainable 10-Component Ranking"]
        RANK --> PT["PreTriggerAlertEngine<br/>10 States + SQLite WAL Session Dedup"]
        PT --> TG2["Pre-Market & Early-Trigger Telegram Alerts"]
        ORCH --> OPEN["Market-Open Confirmation Engine (Post 09:30 ET)<br/>6 Outcomes -> CONFIRMED BUY/SELL / RETEST / REJECTED"]
    end

    SCAN -. "Reuses Setup & VCP trigger" .-> TECH
```

---

## 2. Surgical Fixes Applied to Existing Scanner (Section 13)

All fixes are backward-compatible and verified by the full regression suite:

1. **Real OHLCV MTM + Profile Config (`breakout_scanner/scanner.py`, `scheduler.py`, `portfolio_state.py`):**
   - `MultiSymbolScanner.scan()` retains `self.last_scan_dfs` and `SessionScheduler.scan_and_alert()` passes `symbol_dfs` + `self.cfg` into `portfolio_state.update_market_data(...)`, eliminating the silent scalar `O=H=L=C=current_price` fallback.
   - Added `"TIME_STOP_10D"` to `portfolio_state.py` exit event whitelist so time exits reach Telegram.
   - Added file-lock on `PortfolioStateManager.load()` and `os.fsync()` on `save()`.
2. **TP1 Single-Share Double-Count Fix (`breakout_scanner/exit_rules.py`):**
   - Fixed `shares == 1` scaling at TP1 so 1-share positions close cleanly (`remaining_shares = 0`) instead of counting 1 share twice.
3. **Realized Daily Loss Budget Accounting (`breakout_scanner/portfolio_guard.py`, `slate.py`, `scheduler.py`):**
   - `DailyRiskBudgetEngine.allocate_slate()` now accepts `realized_daily_pnl` and deducts realized daily losses from the remaining daily risk budget.
4. **Safeguards & Friction Wiring (`breakout_scanner/safeguards.py`, `rejection_gate.py`, `providers/yfinance_provider.py`):**
   - `ProductionSafeguards.check_liquidity_spread()` now reads `safeguards.max_spread_pct` and `safeguards.min_liquidity_volume` before falling back to `risk.*`.
   - `TradeRejectionGate` adds opt-in `use_statutory_friction` to enforce `max(setup.friction_r, MarketFrictionEngine.friction_r)`.
   - `YFinanceProvider.get_ticker_quote()` adds `allow_synthetic_fallback: bool` and explicitly returns `is_synthetic_spread`, `quote_data_status`, and `volume_data_status`.
5. **Security, Telemetry & Lookahead Remediation:**
   - Added `.dockerignore` excluding `.env`, `.git/`, `venv/`, `data/`, `logs/`, `backtest/`, `analysis/`, `options/`.
   - Redacted Telegram bot tokens/URLs in `requests` exception logs (`scheduler.py`, `production_daemon.py`) and added 2× retry without poisoning dedup on delivery failure.
   - Added `html.escape()` to secondary Telegram formatters (`telegram_formatter.py`) so `&`/`<` in tickers like `M&M.NS` never cause HTTP 400.
   - Fixed `HeartbeatMonitor.check_health()` to return `healthy=False` on `STOPPED`/`DEGRADED`/`ERROR`.
   - Fixed `MarketSession` → `MarketSessionManager` and missing `import sys` in `scanner.py`.
   - Added `fcntl.flock` + `fsync()` on `audit_ledger.py`.
   - Removed future-`mfe_r` lookahead proxy and fake 50/30/20 regime slicing in `tools/run_ablation_study.py`.
