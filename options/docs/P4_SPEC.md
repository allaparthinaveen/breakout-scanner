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
| Max symbols per snapshot batch | `TBD-AFTER-PROBE` (from P2.2 Item 4) | Open |
| Selected `implied_move_method` | `TBD-AFTER-PROBE` (`A: iv_event_extraction` vs `B: horizon_matched_price` via `method_selector.py`) | Open |
| v2 registry IDs & `config_hash` | `H1a-US-v2` (`TBD-AFTER-PROBE`), `H1b-US-v2` (`TBD-AFTER-PROBE`) | Open |
| Frozen trading universe & hash | `S&P 500 ∪ Nasdaq-100` (`TBD-AFTER-PROBE` constituent list date + SHA-256) | Open |
| `forward_start_date` | `2027-01-04` (draft; user confirms at signing) | Open |
| Open interest liquidity gate | `TBD-AFTER-PROBE` (from P2.2 Item 6; do not call trading host without approval) | Open |
| Indicative vs broker cost gate | On 10 live 5+DTE contracts (two batches of 5): exclude any pair `> 90s` apart (never adjust); `< 8` valid pairs → `inconclusive, repeat`. With `>= 8` valid pairs, median Alpaca/Moomoo dollar-spread ratio `<= 1.5x` → indicative accepted as conservative cost proxy (`PROVISIONAL` cap stays); `> 1.5x` → H0 & FULL judged only on broker quotes and price OPRA first. Applied mechanically, one-shot. *(Disclosure: `1.5x` was set after observing `1.76x` on the 2026-11-30 8-contract 0DTE ~9-min-offset check, so it is not purely blind.)* | Open (`TBD-AFTER-PROBE`) |
| H2 status | `BLOCKED_NO_IV_HISTORY` (daily ATM 30DTE IV capture only) | Frozen |

## 3. P4 Build List & Capture Cadence

1. **Event Capture (H1a-US-v2 & H1b-US-v2):**
   - Log **all** upcoming earnings events in the frozen universe; apply implied-move & liquidity filters at analysis time (preserves unfiltered controls and exact rejection rates).
   - Capture entry and exit REST snapshots per v2 schedule (`H1a`: entry `<= 15:55 ET` last session pre-event, exit `>= 09:45 ET` first session post-event; `H1b`: entry 5 trading days prior at `15:55 ET`, exit `15:55 ET` pre-event, event NOT held).
   - Contract selection per frozen v2 registry (`5+ DTE`, never 0DTE; Method A pre-event expiry requirement if Method A selected).
2. **Earnings Revalidation (`options/core/data_quality.py`):**
   - Fetch event date & BMO/AMC timing from named source on the **morning of the entry session** (`< 12:00 ET`) AND **right before the entry snapshot** (`<= 30 min` before `15:55 ET`).
   - Both fetches must match and be `BMO` or `AMC` (never `UNKNOWN`). Any mismatch, missing fetch, unnamed source, or `UNKNOWN` -> **REJECT** and log rejection reason. Store `source`, `morning_fetched_ts`, and `pre_entry_fetched_ts` on every row.
3. **H0 Spread Sampling (5x / trading day):**
   - Sample ATM `5+ DTE` and `~30 DTE` straddles for the fixed 40-name list (`options/research/universe_probe_40.json`) 5 times per regular US trading day using batched snapshot calls under the `<= 150 calls/min` limiter.
4. **Daily ATM ~30DTE IV Capture (H2 History Builder):**
   - Once daily near close (`15:45–15:55 ET`), capture ATM `~30 DTE` call/put IV & quote snapshots for the 40-name list into the runtime store (`options/var/` or `OPTIONS_DATA_DIR`) so H2 IV percentiles can be evaluated honestly in the future.
5. **Write-Once SQLite Ledger (`<OPTIONS_DATA_DIR>/ledger_us.sqlite`):**
   - Write-once rows keyed by `signal_id` (SQLite triggers block `UPDATE`/`DELETE`; idempotent insert prevents duplicates on restart).
   - Every row stores all Section 6.4 fields **plus** `implied_move_method` and `config_hash`: `signal_id`, `experiment_id`, `strategy_id`, `strategy_version`, `config_hash`, `implied_move_method`, `market`, `underlying`, `contracts_json`, `data_feed`, `data_quality_status`, `quote_timestamps_json`, `entry_assumption`, `exit_assumption`, `scenario_fills_json` (`MID`, `P75`, `FULL`, `STRESS2X`), `simulated_costs_json`, `rejection_reason`, `created_ts`.

## 4. Burn-In, Operational Gate & Qualification Guardrails
- **Operational Gate:** **2 full trading weeks** of clean local capture (zero fabricated fields, zero duplicate rows across restarts, rate limit respected, earnings revalidation functioning, all rejection counts logged). Proves stability only, never profitability.
- **Burn-In Exclusion:** The 2-week operational gate — and every row captured strictly before `forward_start_date` — is counted as **burn-in** only. `options/core/stats.py` (`evaluate_qualification(..., forward_start_date=...)`) excludes all pre-start rows from every qualification statistic and reports `burn_in_count` separately.
- **No Premature Reads:** Forward qualification is evaluated only at pre-registered checkpoints (interim descriptive ~March 2027; decision ~June 2027), judged strictly on `FULL` + `STRESS2X` fills (`n < 30` metrics rendered `"n<30, not interpretable"`).
