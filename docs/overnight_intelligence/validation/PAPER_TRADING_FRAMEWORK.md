# Paper Trading Validation Framework (`PAPER_TRADING_FRAMEWORK.md`)

- **Target Duration:** **20–30 consecutive US regular trading sessions** (4–6 calendar weeks, covering at least one CPI/FOMC macro cycle and one earnings mini-cycle).
- **Scope:** Full **215-stock** US watchlist (`config/us_watchlist.txt`), **strictly US equities BUY/SELL swing trading (2–5 trading day hold)**, **zero live broker orders**, **zero options**.
- **Prerequisite Gate:** Paper trading **MUST NOT** start until the blocking defects in [`FINAL_MERGE_READINESS.md`](file:///Users/naveenallaparthi/github/breakout-scanner/docs/overnight_intelligence/validation/FINAL_MERGE_READINESS.md) are fixed and re-verified during at least 2 live weekday pre-market sessions (`07:30–09:46 ET`).

---

## 1. Experimental Design: Head-to-Head Shadow Evaluation

Run **two parallel shadow tracks** every US trading day on the identical 215-stock watchlist so incremental edge is measured cleanly without confounding changes:

| Track | Schedule (America/New_York \| Asia/Singapore EST / EDT) | Signal Source | Entry Rule (Paper Fill Model) |
|---|---|---|---|
| **Track A — Existing Scanner (Control)** | Hourly candle closes (`10:31, 11:31, …, 16:01 ET`) | Unchanged production `BreakoutEngine` (`us_production.yaml`) | Next-bar open + actual L1 half-spread (or `10 bps` fallback if L1 unavailable) + `MarketFrictionEngine` statutory fees |
| **Track B — Overnight/Pre-Market + Open Confirmation (Treatment)** | Pre-market scans: `07:30, 08:30, 09:05 ET` (`20:30, 21:30, 22:05 SGT` EST)<br>Open confirmation: `09:46 ET` (`22:46 SGT` EST) | `OvernightIntelligenceEngine` + `evaluate_market_open_confirmation()` (capped at `<=5` alerts/day; `0` alerts/day valid) | **Pre-market alerts are NEVER auto-entered.** Paper entry only if `09:46 ET` returns `CONFIRMED BUY` / `CONFIRMED SELL` (or retest trigger fill after `WAIT FOR RETEST`). Fill = `09:46 ET` ask (long) / bid (short) + slippage buffer. |

---

## 2. Per-Alert & Per-Trade Mandatory Telemetry Schema

Every alert emitted by Track B (including `APPROACHING`, `WATCH`, `WAIT`, `CONFIRMED`, and `REJECTED/LATE_CHASE` counterfactuals) MUST be appended atomically to `data/paper_trading/premarket_ledger.jsonl` (or SQLite table `paper_eval_ledger`) with the exact fields below:

### A. Pre-Market Alert Snapshot (Captured at Alert Time)
| Column | Type | Description |
|---|---|---|
| `session_date` | `YYYY-MM-DD` | US trading session date (`America/New_York`) |
| `alert_id` | `str` | Unique deterministic key (`session_date:symbol:state:tier`) |
| `symbol` | `str` | US equity ticker |
| `direction` | `+1 \| -1` | `LONG` or `SHORT` |
| `alert_ts_et` / `alert_ts_sgt` | `ISO-8601` | Exact dual-timezone alert timestamp |
| `alert_state` | `str` | `OVERNIGHT_DETECTED` / `PREMARKET_OPPORTUNITY` / `APPROACHING_TRIGGER` / `TRIGGER_REACHED` / `OPENING_CONFIRMATION_PENDING` / `LATE_CHASE` |
| `decision` | `str` | `WATCH` / `APPROACHING` / `WAIT` / `CONFIRMED` / `REJECTED` |
| `prev_close` | `float` | Previous regular-session close |
| `overnight_price` | `float \| null` | BOATS / Longbridge overnight price (never fabricated) |
| `alert_price` | `float` | Actual pre-market quote price at alert emission |
| `alert_bid` / `alert_ask` / `alert_spread_pct` | `float \| null` | Actual L1 quote at alert time |
| `feed_scope` | `str` | `iex` / `sip` / `overnight` / `longbridge_lv1` |
| `breakout_trigger` | `float` | Existing scanner VCP/breakout trigger |
| `trigger_distance_pct` | `float` | Distance to trigger at alert time |
| `setup_type` | `str` | `VCP` / `Breakout` / `Retest` |
| `news_catalyst_category` / `news_source` / `news_pub_ts` | `str` | Material catalyst metadata (or `NONE`) |
| `expected_5d_usd` / `remaining_upside_usd` | `float` | Predicted 5-day movement envelope and remaining headroom |
| `rem_5_avail` / `rem_75_avail` / `rem_10_avail` | `bool` | Pre-trade `$5`, `$7.50`, `$10` availability flags |
| `move_status` | `str` | `EARLY` / `DEVELOPING` / `LATE` / `EXHAUSTED` |
| `ranking_score` | `float` | Uncalibrated 0–100 component score + component JSON |
| `planned_stop` / `planned_tp1` / `planned_tp2` | `float` | Pre-trade structural/ATR stop and targets |

### B. Market-Open Confirmation & Execution Tracking (Captured at `09:46 ET` + Intraday)
| Column | Type | Description |
|---|---|---|
| `open_price_0930` | `float` | Actual regular-session 09:30 ET open |
| `open_confirm_ts_et` | `ISO-8601` | `09:46 ET` confirmation timestamp |
| `open_confirm_outcome` | `str` | `CONFIRMED BUY` / `CONFIRMED SELL` / `WAIT FOR RETEST` / `WAIT FOR CONFIRMATION` / `MOVE EXHAUSTED` / `REJECTED` |
| `actual_entry_opportunity` | `bool` | Whether realistic fill was available within spread cap (`<=0.50%`) and non-chased range after `09:30 ET` |
| `actual_entry_price` | `float \| null` | Observed `09:46 ET` executable ask (long) / bid (short), or `null` if no entry |
| `entry_slippage_vs_alert_usd` | `float \| null` | `actual_entry_price - alert_price` (directional slippage between early warning and executable open) |
| `was_late_entry` | `bool` | `True` if `actual_entry_price` consumed `>=42%` of 5-day envelope or exceeded chase tolerance |
| `existing_scanner_alerted` | `bool` | Did Track A (existing 1H scanner) also signal this symbol on the same day? |
| `lead_time_minutes_vs_existing` | `float \| null` | Minutes earlier Track B alerted vs Track A's first 1H close (`10:31 ET`+) |

### C. 5-Trading-Day Forward Outcome Tracking (Evaluated Nightly Through `T+5`)
| Column | Type | Description |
|---|---|---|
| `mfe_usd` / `mfe_pct` / `mfe_r` | `float` | **Maximum Favorable Excursion** from `actual_entry_price` (and separately from `alert_price`) prior to stop-out or `T+5` close |
| `mae_usd` / `mae_pct` / `mae_r` | `float` | **Maximum Adverse Excursion** prior to exit |
| `hit_5_target` | `bool` | Reached `+$5.00/share` favorable move before stop-out within 5 trading days |
| `hit_75_target` | `bool` | Reached `+$7.50/share` favorable move before stop-out within 5 trading days |
| `hit_10_target` | `bool` | Reached `+$10.00/share` favorable move before stop-out within 5 trading days |
| `time_to_5_hours` / `time_to_5_days` | `float \| null` | Elapsed market hours / trading days from entry to `$5` hit |
| `time_to_75_days` / `time_to_10_days` | `float \| null` | Elapsed trading days to `$7.50` and `$10` hits |
| `stop_loss_hit` | `bool` | Whether stop-loss triggered (including gap-through-stop at `min(Open, stop)`) |
| `exit_reason` | `str` | `TP2_HIT` / `TP1_TRAIL` / `STOP_LOSS` / `STOP_GAP` / `TIME_EXIT_5D` / `FAILED_BREAKOUT` |
| `exit_price` | `float` | Realistic exit fill net of spread & statutory fees |
| `net_pnl_per_share` / `net_r_multiple` | `float` | Net realized per-share P&L and R-multiple |
| `days_held` | `int` | Actual trading days held (`1..5`) |
| `was_false_breakout` | `bool` | Stopped out within `<=2` trading days without reaching `+1.0R` |

---

## 3. Daily & Weekly Operational Cadence

1. **Pre-Market (`07:30`, `08:30`, `09:05 ET`):** Run `premarket_scan.py` in shadow-paper mode (sending alerts ONLY to a dedicated private test/paper Telegram chat or local log — NEVER production alert channel until approved). Log all 215 evaluations + top candidates to SQLite/JSONL.
2. **Market Open (`09:46 ET`):** Run open-confirmation job on all pre-market candidates from that session using live 5-minute opening bars (`09:30–09:45 ET`, fixed `sort=desc`) + live L1 quotes. Record `open_confirm_outcome` and `actual_entry_price`.
3. **Intraday Regular Session (`10:31–16:01 ET`):** Existing production scanner runs untouched (Track A). Link matching symbols by `(session_date, symbol)` to measure exact lead time and price improvement.
4. **Post-Close (`17:00 ET` / `00:15 UTC`):** Update MFE, MAE, `$5/$7.50/$10` hit flags, stop-outs, and `T+5` time exits for all open paper trades across both Track A and Track B.
5. **Weekly Audit (Every Saturday):** Generate side-by-side scorecard comparing Track B vs Track A, stratified by:
   - Stock price tier (`<$100`, `$100–$200`, `$200+`)
   - Quote quality (`AVAILABLE` L1 book vs `PARTIAL` missing book)
   - Catalyst presence (material confirmed news vs technical-only)
   - `LATE_CHASE` counterfactuals (verify rejected stocks actually underperformed or reversed after open!)

---

## 4. Quantitative Scorecard & Promotion Gates (Required Before Any Production Cutover)

At the end of **20–30 US trading sessions** (minimum **`N >= 25`** confirmed paper trades in Track B, or full 30-session audit if selectivity produces fewer):

| Metric | Measurement Definition | Promotion Threshold (Track B vs Track A) |
|---|---|---|
| **Data Integrity / Uptime** | % of scheduled `07:30–09:46 ET` runs with valid live quotes & OHLCV | **`>= 95%`** of sessions; **0** fabricated quotes; **0** duplicate alerts |
| **Alert Selectivity** | Average alerts per session | **`0–5` alerts/day** (explicitly allowing 0-alert days) |
| **Lead-Time Advantage** | Median minutes Track B alerts before Track A 1H close | **`>= 45 min`** earlier with equal or better entry price |
| **R-Normalized Profit Factor** | `sum(winning R) / abs(sum(losing R))` (**NOT** dollar-weighted!) | **`>= 1.25`** AND higher than Track A over the same window |
| **Net Expectancy (R)** | Mean net R-multiple after actual L1 spread + fees | **`> +0.15R`** net of real spread |
| **$5 / $7.50 / $10 Hit Rate (Eligible `$100+` Cohort)** | % of `$5`-flagged trades reaching `+$5` / `+$7.50` / `+$10` within 2–5 trading days | `$5` hit rate **`>= 45%`** on `$5`-available cohort; beats Track A on comparable price tier |
| **Early Stop-Out / False Breakout Rate** | % stopped out in `<= 2` trading days | **`<= 30%`** (must confirm `09:46 ET` open confirmation suppresses opening-bell fades) |
| **Late-Entry Frequency** | % of confirmed entries chasing extended moves (`>=42%` consumed) | **`<= 5%`** (and `LATE_CHASE` rejected cohort must show worse expectancy than accepted cohort) |
| **Holding Period Fidelity** | Median days held on winning trades | **`2.0–5.0` trading days** |

If Track B fails **any** of the above gates after 30 sessions, keep `overnight_intelligence.enabled: false`, analyze failure modes (feed quality, spread threshold, stop width, or catalyst noise), and iterate before any production rollout.
