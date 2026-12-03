# P4 Shadow Observation Specification — US v2 Package (Option 3)

> **STATUS: `SIGNED — US v2 PACKAGE` (`options/registry/SIGNATURE.json`, signed `2026-12-03` by Mr N)**  
> **Scope:** P4 builds the standalone US shadow/paper REST snapshot logger ONLY (`python -m options.us.run`). **No Telegram alerts (P5), no WebSocket stream (P6), no order placement or trading-host calls (R5), no registry edits, and no legacy scanner imports.**

> **STANDING DISCLOSURE (P2.2 Item 2 = `DEFERRED`):**  
> Alpaca indicative spreads are unvalidated against broker quotes, results are directional only, and the pairing test (or OPRA) is mandatory before any result is called more than directional, before any `QUALIFIED` consideration, and before any real-money discussion.

---

## 1. Mission, Option 3 Scope & Hard Boundaries

- **Option 3 Decision Scope (`options/docs/PREREG_OPTIONS_V2.md`, raw SHA-256 `ea8c08e2968a457f3eee759de6be03beb7e4cf7ee1ed0049b3c945a14c250241`):**
  - **`H0-US-v2`** (`6ca2d15e...`) is the **sole US decision test** (`FORWARD` cost gate with hard stop rule).
  - **`H1a-US-v2`** (`54720967...`) and **`H1b-US-v2`** (`4de61fae...`) are **descriptive-only, non-graduation (`DEV` role, NOT `FORWARD`)** using Method B (`horizon_matched_price`, carried `<= 0.80x`).
  - **`H2-US-v1`** (`BLOCKED_NO_IV_HISTORY`), **`H3-US-v1`**, **`H0-NSE-v1`**, and **`H1a-NSE-v1`** are explicitly **`NOT_COVERED`** by the US v2 signature.
- **Isolation (R1–R5):** Imports strictly `options.core.*` (and read-only data-host HTTP primitives). Never imports `breakout_scanner`, `options.nse`, `options.alerts`, or any Alpaca trading client (`alpaca.trading`, `alpaca_trade_api`). All flags default OFF (`OPTIONS_ENABLED=false`, `OPTIONS_US_ENABLED=false`, `OPTIONS_MODE=shadow`).
- **Startup Integrity Gate (R9):** Runner verifies `options/registry/SIGNATURE.json`, all covered US v2 registry JSONs, both universe JSONs, and ledger `config_hash` consistency before making any network call. Refuses to start on any hash mismatch.

## 2. Signed Parameters & Canonical Hash Methods

| Item | Signed Value | Status |
|---|---|---|
| Branch & isolation base | `options-scanner` vs tag `main-pre-options` | Frozen |
| Data host & feed | `https://data.alpaca.markets` (`indicative` Basic plan, read-only GET + `certifi`) | Frozen |
| Rate limiter & batching | `<= 150 calls/min` (`options/core/rate_limiter.py`), max `100` symbols/snapshot call | Verified (P2.2) |
| Sole US decision test | `H0-US-v2` (`6ca2d15e5d327c25f16b6a28a9617fd530c3439aaca40eabb74e80ffad16359b`) | Signed |
| Descriptive US experiments | `H1a-US-v2` (`54720967...`), `H1b-US-v2` (`4de61fae...`) — `DEV` only, Method B `horizon_matched_price`, `<= 0.80x` | Signed |
| Frozen US universe | `options/research/universe_us_sp500_ndx100.json` (`518` tickers / `515` unique companies; canonical SHA-256 `80e706a814daa6e454f92bc1578c728ef01214e01e073cdcf9214193d0ffc790`) | Signed |
| Info-only 40-name list | `options/research/universe_probe_40.json` (canonical SHA-256 `c1369290f564728f3d3e906df3bf387d40de74f65765ec7db198667cdd426941`) | Signed |
| `forward_start_date` & burn-in | `2027-01-04` (ratchet: **later-only with logged reason**). Mandatory 2-week burn-in must finish **before `2027-01-04`**. | Signed |
| `H0-US-v2` window & gate | `2027-01-04`–`2027-03-31`; gated denominator at `15:55 ET`; `min_valid_gated_events = 30` (`< 30` → `INSUFFICIENT_DATA`, extend to next season); pass `<= 6.0%` in `>= 80.0%`; stop rule closes US lane on fail. | Signed |
| Required H0 reported outputs | `valid_gated_events_count`, `gated_pass_rate`, `all_events_pass_rate`, `stale_quote_exclusion_count`, `stale_quote_exclusion_rate`, `burn_in_count` | Signed |
| Final volume liquidity gate | Date-verified `dailyBar` & `prevDailyBar` per leg at `15:55 ET` (missing/stale bar = `0`): **`prev_vol >= 200`**, **`curr_vol >= 200`**, **`curr_trades >= 10`**. | **FINAL** (Signed) |
| Feed-validation prerequisite | Broker pairing (P2.2 Item 2 = `DEFERRED`) or OPRA due **`2027-01-31`** or before H0 verdict (whichever first). Median spread ratio `> 1.5x` → `INCONCLUSIVE` (never `FAIL`). | `DEFERRED` (Gated) |

### Canonical Hash Methods (Verified by Unit Tests)
- **Raw file SHA-256:** `hashlib.sha256(path.read_bytes()).hexdigest()`.
- **Registry canonical SHA-256 (`options.core.ledger.compute_registry_sha256`):** `hashlib.sha256(json.dumps({k: v for k, v in obj.items() if k != "sha256"}, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()`.
- **Universe canonical SHA-256 (`options.us.signature.compute_json_canonical_sha256`):** `hashlib.sha256(json.dumps(json.loads(path.read_text("utf-8")), sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()` over the full parsed JSON object (no excluded keys).

## 3. P4 Architecture (`options/us/`) & Capture Cadence

1. **`options/us/signature.py`** — Verifies `options/registry/SIGNATURE.json` (raw + canonical hashes for every covered file, superseded v1 lineage integrity, explicit `NOT_COVERED` list).
2. **`options/us/volume_gate.py`** — Final date-verified `dailyBar`/`prevDailyBar` liquidity gate (`prev_vol >= 200`, `curr_vol >= 200`, `curr_trades >= 10`, strictly matching US session dates `S` and `S-1` via `options/core/market_calendar.py`; never forward-fills stale bars).
3. **`options/us/data_client.py`** — Strictly read-only `data.alpaca.markets` REST client (`RateLimitedHttpClient` `<= 150 calls/min`, batched up to `100` symbols/call, `certifi`, keeps missing IV/Greeks as `None`).
4. **`options/us/earnings.py`** — Morning (`< 12:00 ET`) + pre-entry (`<= 30 min` before `15:55 ET`) earnings revalidation built on `options.core.data_quality.validate_confirmed_earnings`, persisting morning fetch records and enforcing dual-class company deduplication (`GOOG/GOOGL`, `FOX/FOXA`, `NWS/NWSA`).
5. **`options/us/store.py`** — Write-once SQLite storage (`<OPTIONS_DATA_DIR>/ledger_us.sqlite`, WAL mode, `BEFORE UPDATE`/`BEFORE DELETE` abort triggers):
   - Core `ledger_rows` table via `OptionsLedger` (descriptive `H1a-US-v2` / `H1b-US-v2` trades across `MID`/`P75`/`FULL`/`STRESS2X`, storing `implied_move_method` & `config_hash` & earnings revalidation provenance).
   - `h0_events` table (write-once `H0-US-v2` event-level observations + mechanical `summarize_h0_events()` producing all mandatory outputs including `stale_quote_exclusion_count`, `stale_quote_exclusion_rate`, `all_events_pass_rate`, `burn_in_count`, and `< 30` -> `INSUFFICIENT_DATA`).
   - `panel_40_samples` table (write-once **information-only** `5x/day` 40-name intraday spread telemetry — never used for H0 verdict).
   - `iv30_daily_history` table (write-once daily near-close ATM `~30 DTE` IV capture on the 40-name list for future H2 history).
   - `morning_earnings_fetches` & `open_positions` operational tables (strictly separated from write-once observation tables).
6. **`options/us/engine.py` & `options/us/run.py`** — Orchestrator and CLI (`python -m options.us.run --task <verify|morning|entry|exit|panel40|iv30|h0-report>`), refusing live runs when `OPTIONS_ENABLED=false` or `OPTIONS_US_ENABLED=false`.

## 4. Burn-In & Operational Gate
- **Operational Gate:** 2 full trading weeks of clean local shadow capture finishing **before `2027-01-04`** (zero fabricated fields, zero duplicate ledger rows across restarts, rate limit respected, earnings revalidation working, all rejection & stale-quote counts logged).
- **Burn-In Exclusion:** Every row captured strictly before `forward_start_date` (`2027-01-04`) is marked `is_burn_in=1` and strictly excluded from `H0-US-v2` verdict statistics and all descriptive summaries (`burn_in_count` always reported separately).
