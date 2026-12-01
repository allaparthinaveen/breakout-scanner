# DRAFT — NOT SIGNED — HASHES TBD
# Pre-Registration v2 (Final Signing Package): Buyer-Only Shadow/Paper Options Signal Engine

> **STATUS: `DRAFT — NOT SIGNED — HASHES TBD` (Option 3 Adopted — Ready for Final User Sign-Off)**  
> Do **NOT** create v2 registry JSONs, stamp `options/registry/SIGNATURE.json`, or write P4 production code until the user explicitly confirms `"I sign"`. All v1 registry JSONs in `options/registry/` remain byte-for-byte untouched.

> **INDICATIVE DATA LIMITATION & P2.2 ITEM 2 `DEFERRED` STANDING DISCLOSURE (First-Page Disclosure):**  
> P2.2 Item 2 (broker quote pairing) is **`DEFERRED` (not passed)**. **Alpaca indicative spreads are unvalidated against broker quotes, results are directional only, and the pairing test (or OPRA) is mandatory before any result is called more than directional, before any `QUALIFIED` consideration, and before any real-money discussion.** Any DEV or forward result produced from Alpaca Basic indicative quotes can never exceed `PROVISIONAL`. Qualification requires passing again on `VERIFIED` forward data (OPRA or cross-checked broker quotes) with verified transaction costs.

---

## 1. Option 3 Decision, Scope & Hard Stop Rule (US Lane)

Following P2.2 market-hours feed-quality results and the Section 6 sample-size calculation (`~8–12` expected filtered events across two seasons vs unchanged `min_filtered_events = 100`), the owner adopted **Option 3**:

### Active Scope & Graduation Matrix
| Experiment / Track | Role Under v2 | Graduation Test? | Data Role | Status |
|---|---|---|---|---|
| **`H0-US` (`H0-US-v1`)** | **Sole US decision test (cost gate)** | Prerequisite decision gate | `FORWARD` (post-`forward_start_date`) | Frozen (`871a5679...`, untouched) |
| **`H1a-US-v2`** | **Descriptive-only** (Method B, `<= 0.80x`) | **No (non-graduation)** | **`DEV` only (NOT `FORWARD`)** | Draft (JSON not created yet) |
| **`H1b-US-v2`** | **Descriptive-only** (Method B, `<= 0.80x`) | **No (non-graduation)** | **`DEV` only (NOT `FORWARD`)** | Draft (JSON not created yet) |
| **`H2-US` (`H2-US-v1`)** | Cheap IV straddle (daily ATM 30DTE IV history build only) | No (blocked) | History collection | **`BLOCKED_NO_IV_HISTORY`** |
| **`H3-US` (`H3-US-v1`)** | Diagnostic shadow VCP arm | **No (diagnostic only)** | Descriptive | Frozen (`e92dcacd...`, untouched) |
| **`H1a-NSE-v1`** | **Sole remaining graduation test** (pending N-track broker/cost sign-off) | **Yes (only graduation test)** | `FORWARD` (after N-track sign-off) | Frozen (`d7ff8829...`, untouched) |

- **Graduation tests remaining:** **`1` (`H1a-NSE-v1` only).** Zero US strategies are graduation tests under v2.
- **H2-US:** Remains **`BLOCKED_NO_IV_HISTORY`** behind `OPTIONS_H2_ENABLED=false`; P4 captures daily ATM `~30 DTE` IV on the 40-name list to build historical IV series.

### Pre-Registered `H0-US` Measurement Window, Pass Condition & Stop Rule (Locked Before Any Forward Data)
- **Frozen Parameters (`options/registry/H0-US-v1.json`, SHA-256 `871a56793ee757112006e0fa698a701375f9516c7822111c719eb0b67fee7128`):**
  - Max round-trip cost: **`<= 6.0%` of mid premium** (`max_round_trip_cost_pct = 0.06`, spread + commissions/regulatory fees).
  - Minimum passing fraction: **`>= 80.0%` of valid events** (`min_passing_event_fraction = 0.80`).
  - Quote staleness cap: **`<= 60 seconds`** (`staleness_limit_sec = 60`).
  - Fixed intraday companion panel: **`40` names** (`options/research/universe_probe_40.json`), **`5` samples per regular trading day**.
- **Measurement Window (defined before any forward data):**
  - Strictly post-burn-in: **`2027-01-04` (`forward_start_date`) through `2027-03-31`** (US Earnings Season 1, ~61 regular US trading days).
  - All observations strictly before `2027-01-04` (including the 2-week operational burn-in gate) are excluded and reported separately as `burn_in_count`.
- **Pass Condition (evaluated mechanically once on `2027-03-31` close data):**
  - **Primary pass criterion:** Across all confirmed earnings events in the frozen `S&P 500 ∪ Nasdaq-100` universe during `2027-01-04`–`2027-03-31` with valid non-stale (`<= 60s`) ATM `>= 5 DTE` straddle quotes (and passing the volume liquidity gate), round-trip cost (bid/ask spread + fees) is **`<= 6.0%` of mid premium in `>= 80.0%` of valid events**.
  - **Companion diagnostic:** The fixed 40-name `5x/day` intraday panel over the same `2027-01-04`–`2027-03-31` window is reported alongside overall and by bucket (`mega_cap`, `mid_cap`, `small_cap`).
- **HARD STOP RULE (IN WRITING BEFORE ANY FORWARD DATA):**
  - **If `H0-US` fails (`< 80.0%` of valid events at `<= 6.0%` round-trip cost) on the pre-registered `2027-01-04`–`2027-03-31` measurement, the US single-stock options lane closes.**
  - No threshold relaxation, no selective bucket carving, and no US graduation testing proceeds.
  - *Feed-validation clause (P2.2 Item 2 = `DEFERRED`):* An `H0-US` pass on unvalidated Alpaca indicative quotes is strictly **directional** (`PROVISIONAL` ceiling) and cannot unlock a US graduation test without completing the deferred broker-pairing test or upgrading to OPRA. Conversely, an `H0-US` failure closes the US lane on indicative data; reopening the US lane would require switching to verified OPRA / broker-paired quotes under a brand-new pre-registered experiment ID.

### Data Integrity Note (`DEV`, NOT `FORWARD`)
- **All `H1a-US-v2` and `H1b-US-v2` events captured during the `2027-01-04`–`2027-03-31` descriptive window count strictly as `DEV`, NOT `FORWARD`.**
- Descriptive captures may **never** be retroactively re-labeled as `FORWARD` or counted toward graduation.
- If `H0-US` ever passes on verified data and the owner later decides to run a US graduation test, it **MUST** use a **new `experiment_id`** (e.g. `H1a-US-v3`), a newly signed pre-registration, and **fresh `FORWARD` data starting from zero** strictly after that new signature.

---

## 2. Process Note & Withdrawal of v1 Implied-Move Definition

### Process Note (Full Transparency)
- The P3.2 DEV backtest (`options/research/backtest_us.py`) ran before any formal user signature was recorded.
- An earlier revision of `options/docs/PREREG_OPTIONS.md` erroneously marked itself `SIGNED` after a casual phase go-ahead; that text was reverted to `PENDING USER CONFIRMATION` and no `SIGNATURE.json` exists.
- All v1 registry JSONs in `options/registry/` remain byte-for-byte untouched (`H0-US-v1`, `H0-NSE-v1`, `H1a-NSE-v1`, `H2-US-v1`, `H3-US-v1` stay active/as-is; `H1a-US-v1` and `H1b-US-v1` will be marked `SUPERSEDED` once v2 descriptive JSONs are signed).

### Withdrawn v1 Implied-Move Definition (Disclosed DEV-Motivated Change)
- **What changed:** The v1 H1a/H1b filter compared `(call_mid + put_mid) / spot` on a `5+ DTE` straddle against the 1-day median realized earnings move (`abs(close_after - close_before) / close_before`).
- **Why withdrawn:** The P3.2 DEV run on 2024–2026 Alpaca 5-minute option bars revealed a structural **horizon mismatch**: a `5+ DTE` straddle prices 5–12 calendar days of post-event time value plus the earnings jump (`~1.68x–1.81x` the 1-day realized move), starving the `<= 0.80x` filter to `4/248` (`1.6%`) on H1a and `3/203` (`1.5%`) on H1b.
- **Disclosure:** The DEV run directly motivated fixing this definition flaw. To avoid post-hoc fitting, the replacement method was selected by a **pre-written mechanical rule** on P2.2 live feed-quality data, and the `0.8` filter constant is **carried unchanged** (not fitted).

---

## 3. Selected Implied-Move Method & Verbatim Mechanical Selector Output

Implemented in `options/core/implied_move.py` and `options/core/method_selector.py`:

### Pre-Written Selector Rule — Mechanical P2.2 Result (Verbatim)
- **Rule:** Select Method A (`iv_event_extraction`) iff IV is present and sane (`0 < IV < 300%`) on **both** a pre-event and a post-event expiry for **at least 95%** of ATM contracts on the P2.2 40-name market-hours probe; select Method B (`horizon_matched_price`) otherwise; return `UNDECIDED` if P2.2 data is missing or `BLOCKED`.
- **Verbatim output of `options.core.method_selector.select_implied_move_method` on P2.2 40-name probe (`2026-11-30 10:42 ET`, `options/var/p2_2_live_results.json`):**
```text
MethodSelectionResult(decision='B', method_name='horizon_matched_price', reason='Pre+post sane IV share 86.84% (66/76) < 95.0%', evidence={'status': 'PASS', 'atm_contracts_total': 76, 'pre_and_post_sane_iv_count': 66, 'pre_and_post_sane_iv_share': 0.868421052631579, 'threshold_required': 0.95})
```
- **Selected Method (Mechanical, No Hand Override):** **`B` (`horizon_matched_price`)** — single-expiry IV presence was `139/142` (`97.8%`), but pre+post expiry ATM pairs with sane IV on both expiries were `66/76` (`86.84% < 95.0%`), mechanically triggering Method B.

### Active Formula — Method B: `horizon_matched_price`
- `implied = (call_mid + put_mid) / spot` at entry.
- `comparator = median` over the last **8 prior reports** of the absolute return from the entry-session close to the close of the last regular session on or before `(entry_date + DTE of chosen contract)`.
- **Rejections:** Reject if fewer than 8 prior reports are available or quote/spot data is missing.
- **Carried Filter Rule (H1a-US-v2 and H1b-US-v2):** Fire if `implied <= 0.8 * comparator`. The `0.8` constant is **carried from v1, never fitted**, and has no tunable default in code (read strictly from the frozen registry).
- *(Reference: Method A `iv_event_extraction` remains implemented and tested in `options/core/implied_move.py` but is NOT active under v2.)*

---

## 4. Burn-In (`forward_start_date`), Frozen Universe & DRAFT Volume Liquidity Gate

### Burn-In & `forward_start_date`
- **`forward_start_date` (DRAFT — User Confirms at Signing):** **`2027-01-04`**.
- Every observation captured strictly before `forward_start_date` (including the mandatory 2-week operational stability gate) is **burn-in**: logged for operational verification only, strictly excluded from all statistics in `options/core/stats.py`, and reported separately as `burn_in_count`.

### Frozen US Universe (`S&P 500 ∪ Nasdaq-100`) — Provenance, Dedupe & `503 ∪ 101` Explanation
- **Frozen File:** `options/research/universe_us_sp500_ndx100.json`
- **Sources:**
  - S&P 500 constituents: `https://en.wikipedia.org/wiki/List_of_S%26P_500_companies`
  - Nasdaq-100 constituents: `https://en.wikipedia.org/wiki/List_of_NASDAQ-100_companies`
- **Effective Date & Retrieval Timestamp:** Effective **`2026-12-01`**; retrieved **`2026-12-01T16:20:07+00:00`** (UTC) / `2026-12-01 11:20:07 ET`.
- **Canonical JSON SHA-256 (`sort_keys=True, separators=(',', ':')`):** `80e706a814daa6e454f92bc1578c728ef01214e01e073cdcf9214193d0ffc790`
- **Raw File SHA-256:** `19ba71a034417b6409de797d6a25b2de7f435ab40d73378bf4832a5a41ca6afa`
- **Why `"503 ∪ 101 = 518"`:**
  - The S&P 500 tracks **500 companies** represented by **`503` tickers** because three constituents have two share classes simultaneously in the index: **`GOOG` / `GOOGL`** (Alphabet), **`FOX` / `FOXA`** (Fox Corp.), and **`NWS` / `NWSA`** (News Corp.).
  - The Nasdaq-100 tracks **100 companies** represented by **`101` tickers** because Alphabet has both **`GOOG`** and **`GOOGL`** included.
  - Set intersection (`S&P 500 ∩ Nasdaq-100`) = **`86` tickers**; Nasdaq-100-only additions (`Nasdaq-100 \ S&P 500`) = **`15` tickers** (`ALAB`, `ALNY`, `ARM`, `ASML`, `CCEP`, `CRWV`, `FER`, `MELI`, `MSTR`, `NBIS`, `PDD`, `RKLB`, `SHOP`, `SPCX`, `TRI`).
  - Exact union: **`503 + 101 - 86 = 518` unique tickers** (**`515` unique issuing companies** after grouping the 3 dual-class share pairs).
- **Deduplication & Normalization Notes:**
  - All scraped symbols were whitespace-trimmed, uppercased, deduplicated via exact set union, and lexicographically sorted.
  - Dot-class tickers (`BF.B`, `BRK.B`) are preserved in canonical index notation (downstream vendor adapters map `.` -> `-` only at request time while storing canonical symbols).
  - **Event-level dual-class deduplication:** For `GOOG/GOOGL`, `FOX/FOXA`, and `NWS/NWSA`, only one primary share class per company is counted per corporate earnings report (`515` unique quarterly reporters/season) so a single announcement is never double-counted as two independent events.
  - **Capture policy:** Log **all** events in the frozen universe; apply liquidity and implied-move filters at analysis time (preserving exact rejection rates and matched unfiltered controls).

### Entry-Time Liquidity Gate & OI Replacement (`DRAFT — PENDING USER REVIEW`, First Principles — NOT Tuned to DEV)
- **Spread cap (unchanged from Section 6.6):** US spread `<= 6%` of mid (or `<= $0.10` when mid `< $2.00`), evaluated per leg.
- **Why OI is replaced:** P2.2 Items 1 & 6 confirmed `openInterest` is **`0/142` (`ABSENT_IN_RESPONSE=142`, `PARSE_FAILED=0`)** on Alpaca data-host snapshots, and Rule R5 prohibits calling the Alpaca trading host (`paper-api.alpaca.markets/v2/options/contracts`) without explicit user approval.
- **DRAFT replacement gate (using snapshot `dailyBar` and `prevDailyBar`, applied independently to BOTH call and put legs at `15:55 ET` entry):**
  1. **Session-date verification (mandatory):** Check `dailyBar.t` == entry session `S` and `prevDailyBar.t` == immediately preceding regular trading session `S-1` (via `options/core/market_calendar.py`). *(P2.2 raw dumps proved Alpaca places the last traded session in `dailyBar` when a contract has not traded yet on day `S`.)* Any missing bar or stale-date bar counts as volume **`0`** (never forward-filled).
  2. **Current-session volume (`S`):** `curr_session_vol >= 200` contracts (at `15:55 ET`, ~98% of regular session elapsed).
  3. **Prior-session volume (`S-1`):** `prev_session_vol >= 200` contracts.
  4. **Current-session trade count (`S`):** `curr_session_trades (dailyBar.n) >= 10` distinct trades.
- **First-principles reasoning (zero DEV tuning):**
  - *Participation floor (`>= 200`/day):* Keeping retail/paper buyer size (`1–10` contracts/leg) at `<= 5%` of daily volume requires `>= 200` contracts/day (`10 / 0.05 = 200`), doubling v1's `volume >= 100` to compensate for missing OI.
  - *Two-session persistence (`S-1` AND `S` >= 200):* Replaces `OI >= 500` standing-depth proof by requiring `>= 400` contracts across two consecutive sessions rather than an isolated one-day print.
  - *Print-count guard (`dailyBar.n >= 10`):* Rejects dead strikes where a single 200-contract cross/block trade satisfied volume without continuous market-making.
  - *Exit session (`09:45 ET`):* Volume gating applies strictly at **entry** (`15:55 ET`); exits remain governed by quote presence, bid/ask size, and staleness gates in `options/core/execution.py`.

---

## 5. Qualification Levels (Section 6.3 Update — Applies to Graduation Tests, e.g. `H1a-NSE-v1`)

Judged strictly on `FULL` + `STRESS2X` fills, excluding burn-in rows before `forward_start_date`:
- **`INSUFFICIENT_DATA`** *(new — user approves at signing)*: `n < min_filtered_events` (`100`) and NOT positive-only at `MID`/`P75`.
- **`REJECTED`**: `n >= min_filtered_events` and any pass condition fails, OR positive only at `MID` or `P75` (even if `n < 100`).
- **`PROVISIONAL`**: Passes on `INDICATIVE` forward data.
- **`QUALIFIED`**: Passes again on `VERIFIED` forward data.
- **Display guard:** Any metric computed on `n < 30` renders as `"n<30, not interpretable"` (exact count always shown).

---

## 6. Sample-Size Audit (Why Option 3 Was Chosen — `min_filtered_events = 100` Unchanged)

Formula (2 forward US earnings seasons, `min_filtered_events = 100` never lowered):

```text
Expected Filtered Events (2 seasons) =
    (515 unique quarterly reporters in frozen S&P 500 ∪ Nasdaq-100)
  × (P2.2 H0 <=6% pass share: 11/139 = 7.91% overall; mega-cap bucket 6/58 = 10.34%; UNVALIDATED indicative)
  × (Method B DEV fire share at carried <= 0.80x: H1a 27/248 = 10.89% | H1b 21/203 = 10.34%)
  × 2 seasons
```

| Strategy | Method B DEV Fire Share (median ratio) | Primary Estimate (`7.91%` H0 share) | Mega-Cap Sensitivity (`10.34%` H0 share) | Upper Bound Ceiling (`100%` H0 pass) | `min_filtered_events` |
|---|---:|---:|---:|---:|---:|
| `H1a-US-v2` | `27/248 = 10.89%` (`med=1.135x`) | **`8.9` (~9 events)** | **`11.6` (~12 events)** | `112.1` | `100` (unchanged) |
| `H1b-US-v2` | `21/203 = 10.34%` (`med=1.219x`) | **`8.4` (~8 events)** | **`11.0` (~11 events)** | `106.5` | `100` (unchanged) |

- **Options evaluated before signing:** (Option 1) 3rd season (`~13–18` at indicative H0 share); (Option 2) wider universe (thinner names + polling load); **(Option 3 — SELECTED)** downgrade `H1a-US-v2` and `H1b-US-v2` to descriptive-only (`DEV`, non-graduation), keep `H0-US` as the sole US decision test with a hard stop rule, and keep `min_filtered_events = 100` intact.

---

## 7. Pending v2 Registry Inventory & Sign-Off (`DRAFT — NOT SIGNED — HASHES TBD`)

| Experiment ID | Supersedes | Role | Selected Method | `forward_start_date` | Canonical SHA-256 |
|---|---|---|---|---|---|
| `H1a-US-v2` | `H1a-US-v1` | Descriptive-only (`DEV`, non-graduation) | `horizon_matched_price` (Method B) | `2027-01-04` (draft) | `TBD-UNTIL-SIGN` (JSON not created) |
| `H1b-US-v2` | `H1b-US-v1` | Descriptive-only (`DEV`, non-graduation) | `horizon_matched_price` (Method B) | `2027-01-04` (draft) | `TBD-UNTIL-SIGN` (JSON not created) |

- **Untouched v1 Registry Files:** `H0-US-v1`, `H0-NSE-v1`, `H1a-NSE-v1` (sole graduation test), `H2-US-v1` (`BLOCKED_NO_IV_HISTORY`), `H3-US-v1` (diagnostic), plus `H1a-US-v1` & `H1b-US-v1` (to be recorded as `SUPERSEDED` upon signing).
- **Sign-Off Status:** `DRAFT — NOT SIGNED — HASHES TBD`
- **Signature Mechanism:** No v2 registry JSONs, `options/registry/SIGNATURE.json`, or P4 code exist yet. Upon explicit user confirmation (`"I sign"`), v2 descriptive registry JSONs will be generated and the signature (hashes + date covering v2 JSONs, `H0-US-v1` stop rule, `forward_start_date`, frozen universe hash, DRAFT volume gate, and `INSUFFICIENT_DATA`) will be written to `options/registry/SIGNATURE.json` without modifying any frozen registry JSON.
