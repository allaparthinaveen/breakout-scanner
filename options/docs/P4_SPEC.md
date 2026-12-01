# P4 Shadow Observation Specification — DRAFT

> **STATUS: `DRAFT` — Do NOT start P4 implementation until P2.2 live market-hours probe completes, Method A/B is selected, v2 registry hashes are finalized, and user signs `options/registry/SIGNATURE.json`.**

---

## 1. Mission & Hard Boundaries
- **Scope:** Standalone US shadow/paper REST snapshot logger (`python -m options.us.run`). No Telegram alerts yet (P5), no WebSocket stream (P6), no order placement or trading-host calls ever (R5).
- **Isolation:** Imports strictly `options.core.*` (and `options.alerts.*` only in P5). Never imports `breakout_scanner`, `options.nse`, or any Alpaca trading client. All switches in `.env` default OFF (`OPTIONS_ENABLED=false`, `OPTIONS_US_ENABLED=false`, `OPTIONS_MODE=shadow`).
- **Frozen Parameters Only (R9):** Every threshold, timing, and universe member is loaded from frozen SHA-256 verified files in `options/registry/`. **Runner refuses to start** if any registry JSON fails SHA-256 verification or mismatches the `config_hash` previously recorded in the SQLite ledger (`options/core/ledger.py`).

## 2. Frozen Decisions & Open Fields (`TBD-AFTER-PROBE`)

| Item | Draft / Frozen Value | Status |
|---|---|---|
| Branch & isolation base | `options-scanner` vs tag `main-pre-options` | Frozen |
| Data host & feed | `https://data.alpaca.markets` (`indicative` Basic plan) | Frozen |
| Rate limiter ceiling | `<= 150 calls/min` (`options/core/rate_limiter.py`), `Retry-After` + 429 exp backoff | Frozen |
| Max symbols per snapshot batch | `100` (verified `HTTP 200` in P2.2 Item 4: 10, 25, 50, 100 all returned `HTTP 200`) | Verified (P2.2) |
| Selected `implied_move_method` | **`B` (`horizon_matched_price`)** — selected mechanically by `options/core/method_selector.py` on P2.2 40-name probe (`66/76 = 86.84% < 95.0%` pre+post sane IV) | Selected (P2.2) |
| v2 registry IDs & `config_hash` | `H0-US-v2` (sole US decision test, `TBD-UNTIL-SIGN`), `H1a-US-v2` (descriptive-only `DEV`, `TBD-UNTIL-SIGN`), `H1b-US-v2` (descriptive-only `DEV`, `TBD-UNTIL-SIGN`) — not created until user signs; all v1 registry JSONs stay byte-identical | Pending sign-off |
| Frozen trading universe & hash | `S&P 500 ∪ Nasdaq-100` (`options/research/universe_us_sp500_ndx100.json`, effective `2026-12-01`, `518` tickers / `515` unique companies; canonical SHA-256 `80e706a814daa6e454f92bc1578c728ef01214e01e073cdcf9214193d0ffc790`) | Draft frozen (pending sign-off) |
| `forward_start_date` & burn-in timeline | `2027-01-04` (draft; **can only move later, with a logged reason**). Mandatory 2-week operational burn-in must finish **before `2027-01-04`**. `H0-US-v2` window: `2027-01-04`–`2027-03-31` (`>= 30` valid gated events, else `INSUFFICIENT_DATA` and extend to next season). | Draft (pending sign-off) |
| Open interest replacement liquidity gate | **`DRAFT — PENDING USER REVIEW`:** `openInterest` is `0/142` (`ABSENT_IN_RESPONSE`) in Alpaca data-host snapshots (trading host NOT called per R5). First-principles replacement per leg at `15:55 ET` entry using date-verified `dailyBar` & `prevDailyBar`: `prev_session_vol >= 200` AND `curr_session_vol >= 200` AND `curr_session_trades (n) >= 10` (missing or stale-date bar = `0`, never forward-filled). Not tuned to DEV data. | Draft (pending sign-off) |
| Indicative vs broker cost gate (P2.2 Item 2) | **STATUS: `DEFERRED` (not passed).** **Standing disclosure:** Alpaca indicative spreads are unvalidated against broker quotes, results are directional only, and the pairing test (or OPRA) is mandatory before any result is called more than directional, before any `QUALIFIED` consideration, and before any real-money discussion. **Pre-verdict requirement:** Pairing test or OPRA must finish by **`2027-01-31`** or before the `H0-US-v2` verdict (whichever comes first); if median Alpaca/broker spread ratio `> 1.5x`, H0 verdict is **`INCONCLUSIVE` pending broker/OPRA evidence (never `FAIL`)**. `--pair-interactive` / `--summary` tooling retained; bad captures quarantined in `options/var/quarantine/`. | **`DEFERRED`** |
| H2 status | `BLOCKED_NO_IV_HISTORY` (daily ATM 30DTE IV capture only) | Frozen |

## 3. P4 Build List & Capture Cadence

1. **Event Capture (H1a-US-v2 & H1b-US-v2):**
   - Log **all** upcoming earnings events in the frozen universe; apply implied-move & liquidity filters at analysis time (preserves unfiltered controls and exact rejection rates).
   - Capture entry and exit REST snapshots per v2 schedule (`H1a`: entry `<= 15:55 ET` last session pre-event, exit `>= 09:45 ET` first session post-event; `H1b`: entry 5 trading days prior at `15:55 ET`, exit `15:55 ET` pre-event, event NOT held).
   - Contract selection per frozen v2 registry (`5+ DTE`, never 0DTE; Method A pre-event expiry requirement if Method A selected).
2. **Earnings Revalidation (`options/core/data_quality.py`):**
   - Fetch event date & BMO/AMC timing from named source on the **morning of the entry session** (`< 12:00 ET`) AND **right before the entry snapshot** (`<= 30 min` before `15:55 ET`).
   - Both fetches must match and be `BMO` or `AMC` (never `UNKNOWN`). Any mismatch, missing fetch, unnamed source, or `UNKNOWN` -> **REJECT** and log rejection reason. Store `source`, `morning_fetched_ts`, and `pre_entry_fetched_ts` on every row.
3. **Intraday Spread Sampling (5x / trading day — INFORMATION-ONLY, NOT PART OF H0 VERDICT):**
   - Sample ATM `5+ DTE` and `~30 DTE` straddles for the fixed 40-name list (`options/research/universe_probe_40.json`) 5 times per regular US trading day using batched snapshot calls under the `<= 150 calls/min` limiter. Strictly information-only telemetry (removed from the `H0-US-v2` pass condition).
4. **Daily ATM ~30DTE IV Capture (H2 History Builder):**
   - Once daily near close (`15:45–15:55 ET`), capture ATM `~30 DTE` call/put IV & quote snapshots for the 40-name list into the runtime store (`options/var/` or `OPTIONS_DATA_DIR`) so H2 IV percentiles can be evaluated honestly in the future.
5. **Write-Once SQLite Ledger (`<OPTIONS_DATA_DIR>/ledger_us.sqlite`):**
   - Write-once rows keyed by `signal_id` (SQLite triggers block `UPDATE`/`DELETE`; idempotent insert prevents duplicates on restart).
   - Every row stores all Section 6.4 fields **plus** `implied_move_method` and `config_hash`: `signal_id`, `experiment_id`, `strategy_id`, `strategy_version`, `config_hash`, `implied_move_method`, `market`, `underlying`, `contracts_json`, `data_feed`, `data_quality_status`, `quote_timestamps_json`, `entry_assumption`, `exit_assumption`, `scenario_fills_json` (`MID`, `P75`, `FULL`, `STRESS2X`), `simulated_costs_json`, `rejection_reason`, `created_ts`.

## 4. Burn-In, Operational Gate & Qualification Guardrails
- **Operational Gate:** **2 full trading weeks** of clean local capture (zero fabricated fields, zero duplicate rows across restarts, rate limit respected, earnings revalidation functioning, all rejection counts logged). Proves stability only, never profitability.
- **Burn-In Exclusion:** The 2-week operational gate — and every row captured strictly before `forward_start_date` — is counted as **burn-in** only. `options/core/stats.py` (`evaluate_qualification(..., forward_start_date=...)`) excludes all pre-start rows from every qualification statistic and reports `burn_in_count` separately.
- **No Premature Reads:** Forward qualification is evaluated only at pre-registered checkpoints (interim descriptive ~March 2027; decision ~June 2027), judged strictly on `FULL` + `STRESS2X` fills (`n < 30` metrics rendered `"n<30, not interpretable"`).
