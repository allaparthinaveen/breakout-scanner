# DRAFT — NOT SIGNED — HASHES TBD
# Pre-Registration v2: Buyer-Only Shadow/Paper Options Signal Engine

> **STATUS: `DRAFT — NOT SIGNED — HASHES TBD`**  
> Do **NOT** create v2 registry JSONs, stamp `options/registry/SIGNATURE.json`, or start P4 forward capture until P2.2 live market-hours probe results are delivered and the user explicitly confirms `"I sign"`.

> **INDICATIVE DATA LIMITATION & P2.2 ITEM 2 `DEFERRED` STANDING DISCLOSURE (First-Page Disclosure):**  
> P2.2 Item 2 (broker quote pairing) is **`DEFERRED` (not passed)**. **Alpaca indicative spreads are unvalidated against broker quotes, results are directional only, and the pairing test (or OPRA) is mandatory before any result is called more than directional, before any `QUALIFIED` consideration, and before any real-money discussion.** Any DEV or forward result produced from Alpaca Basic indicative quotes can never exceed `PROVISIONAL`. Qualification requires passing again on `VERIFIED` forward data (OPRA or cross-checked broker quotes) with verified transaction costs.

---

## 1. Process Note & Withdrawal of v1 Implied-Move Definition

### Process Note (Full Transparency)
- The P3.2 DEV backtest (`options/research/backtest_us.py`) ran before any formal user signature was recorded.
- An earlier revision of `options/docs/PREREG_OPTIONS.md` erroneously marked itself `SIGNED` after a casual phase go-ahead; that text was reverted to `PENDING USER CONFIRMATION` and no `SIGNATURE.json` exists.
- All v1 registry JSONs in `options/registry/` remain byte-for-byte untouched and will be recorded as `SUPERSEDED` once v2 is finalized and signed.

### Withdrawn v1 Implied-Move Definition (Disclosed DEV-Motivated Change)
- **What changed:** The v1 H1a/H1b filter compared `(call_mid + put_mid) / spot` on a `5+ DTE` straddle against the 1-day median realized earnings move (`abs(close_after - close_before) / close_before`).
- **Why withdrawn:** The P3.2 DEV run on 2024–2026 Alpaca 5-minute option bars revealed a structural **horizon mismatch**: a `5+ DTE` straddle prices 5–12 calendar days of post-event time value plus the earnings jump (~1.68x–1.81x the 1-day realized move), starving the `<= 0.80x` filter to `4/248` (`1.6%`) on H1a and `3/203` (`1.5%`) on H1b.
- **Disclosure:** The DEV run directly motivated fixing this definition flaw. To avoid post-hoc fitting, the replacement method is selected by a **pre-written mechanical rule** on P2.2 live feed-quality data, and the `0.8` filter constant is **carried unchanged** (not fitted).

---

## 2. Replacement Implied-Move Methods & Pre-Written Selector Rule (Verbatim)

Implemented in `options/core/implied_move.py` and `options/core/method_selector.py`:

### Pre-Written Selector Rule — Mechanical P2.2 Result (Verbatim)
- **Rule:** Select Method A (`iv_event_extraction`) iff IV is present and sane (`0 < IV < 300%`) on **both** a pre-event and a post-event expiry for **at least 95%** of ATM contracts on the P2.2 40-name market-hours probe; select Method B (`horizon_matched_price`) otherwise; return `UNDECIDED` if P2.2 data is missing or `BLOCKED`.
- **Verbatim output of `options.core.method_selector.select_implied_move_method` on P2.2 40-name probe (`2026-11-30 10:42 ET`, `options/var/p2_2_live_results.json`):**
```text
MethodSelectionResult(decision='B', method_name='horizon_matched_price', reason='Pre+post sane IV share 86.84% (66/76) < 95.0%', evidence={'status': 'PASS', 'atm_contracts_total': 76, 'pre_and_post_sane_iv_count': 66, 'pre_and_post_sane_iv_share': 0.868421052631579, 'threshold_required': 0.95})
```
- **Selected Method (Mechanical, No Hand Override):** **`B` (`horizon_matched_price`)** — single-expiry IV presence was `139/142` (`97.8%`), but pre+post expiry ATM pairs with sane IV on both expiries were `66/76` (`86.84% < 95.0%`), mechanically triggering Method B.

### Method A: `iv_event_extraction`
- Formula:
  - `event_var = IV_post^2 * T_post - IV_base^2 * (T_post - 1/252)` (where `T_post` is in years and `IV_base` is the IV of the nearest expiry that expires before the event).
  - `implied_event_move = sqrt(max(event_var, 0)) * sqrt(2 / pi)`.
- **Rejections (logged, never silently clamped):** Reject if no pre-event expiry exists, IV is missing or `<= 0`, IV is `>= 300%`, `T_post <= 0`, or `event_var < 0`.
- **Comparator:** Median 1-day realized earnings move over the last 8 prior reports.

### Method B: `horizon_matched_price`
- Formula:
  - `implied = (call_mid + put_mid) / spot` at entry.
  - `comparator = median` over the last **8 prior reports** of the absolute return from the entry-session close to the close of the last regular session on or before `(entry_date + DTE of chosen contract)`.
- **Rejections:** Reject if fewer than 8 prior reports are available or quote/spot data is missing.

### Carried Filter Rule (Both Methods — H1a and H1b)
- Fire if `implied <= 0.8 * comparator`. The `0.8` constant is **carried from v1, never fitted**, and has no tunable default in code (read strictly from the frozen registry).

---

## 3. Forward Start Date (Burn-In), Universe & Hypothesis Scope

- **`forward_start_date` (DRAFT — User Confirms at Signing):** `2027-01-04`.
  - Every observation captured strictly before `forward_start_date` is **burn-in**: logged for operational verification only, strictly excluded from all qualification statistics in `options/core/stats.py`, and reported separately as `burn_in_count`.
- **Universe Rule (DRAFT — User Approves at Signing):**
  - Frozen `S&P 500 ∪ Nasdaq-100` constituent list stored at `options/research/universe_us_sp500_ndx100.json`.
    - **Effective date:** `2026-12-01`
    - **Counts:** `503` S&P 500 tickers ∪ `101` Nasdaq-100 tickers = **`518` tickers** (`515` unique underlying companies after accounting for 3 dual-class pairs: `GOOG/GOOGL`, `FOX/FOXA`, `NWS/NWSA`; `15` Nasdaq-100-only additions).
    - **Canonical JSON SHA-256 (`sort_keys=True, separators=(',', ':')`):** `80e706a814daa6e454f92bc1578c728ef01214e01e073cdcf9214193d0ffc790`
    - **File SHA-256:** `19ba71a034417b6409de797d6a25b2de7f435ab40d73378bf4832a5a41ca6afa`
  - **Entry-Time Liquidity Gate & OI Replacement (`DRAFT — PENDING USER REVIEW`, First-Principles, NOT Tuned to DEV):**
    - Spread cap unchanged from Section 6.6: US spread `<= 6%` of mid (or `<= $0.10` when mid `< $2.00`), evaluated per leg.
    - **Why OI is replaced:** P2.2 Items 1 & 6 confirmed `openInterest` is **`0/142` (`ABSENT_IN_RESPONSE=142`, `PARSE_FAILED=0`)** in Alpaca data-host snapshots, and Rule R5 prohibits calling the Alpaca trading host (`paper-api.alpaca.markets/v2/options/contracts`) without explicit user approval.
    - **DRAFT replacement gate (using snapshot `dailyBar` and `prevDailyBar`, applied independently to BOTH call and put legs at `15:55 ET` entry):**
      1. **Session-date verification (mandatory — never read stale bars):** Inspect `dailyBar.t` and `prevDailyBar.t` in US/Eastern against the entry session date `S` and the immediately preceding regular trading session `S-1` (from `options/core/market_calendar.py`). *(P2.2 raw dumps confirmed that when a contract has not traded on day `S`, Alpaca places the last traded session in `dailyBar`.)* Any missing bar or bar whose session date does not match `S` / `S-1` counts as volume `0` (never forward-filled).
      2. **Current-session volume (`S`):** `curr_session_vol >= 200` contracts (at `15:55 ET` entry, ~98% of regular session elapsed).
      3. **Prior-session volume (`S-1`):** `prev_session_vol >= 200` contracts.
      4. **Current-session trade count (`S`):** `curr_session_trades (dailyBar.n) >= 10` distinct trades.
    - **First-principles reasoning (zero DEV tuning):**
      - *Execution participation floor (`>= 200` contracts/day):* Standard retail/paper buyer sizing (1–10 contracts per leg) kept at `<= 5%` of daily volume requires `>= 200` contracts/day per leg (`10 / 0.05 = 200`) — doubling v1's `volume >= 100` floor to compensate for losing OI.
      - *Two-session persistence (`S-1` AND `S` >= 200):* In v1, `OI >= 500` proxied standing multi-day depth and active market-maker inventory. Requiring `>= 200` contracts on **both** `S-1` and `S` (combined `>= 400` contracts across two consecutive sessions) verifies persistent two-sided participation rather than an isolated one-day print.
      - *Print-count guard (`dailyBar.n >= 10`):* Rejects dead strikes where a single 200-contract cross/block trade satisfied volume without continuous market-making.
      - *Exit session (`09:45 ET`):* Volume gating applies strictly at **entry** (`15:55 ET`); exits are governed by quote presence, bid/ask size, and staleness gates in `options/core/execution.py`.
  - **Log all events; filter at analysis time** (preserves exact rejection rates and matched unfiltered controls).
- **Hypothesis & Graduation Scope:**
  - **Graduation tests (3):** `H1a-US-v2`, `H1a-NSE-v1` (unchanged until N-track), `H1b-US-v2`.
  - **H2 (`H2-US`):** Marked **`BLOCKED_NO_IV_HISTORY`** (requires historical IV percentile, which does not exist yet). Code remains behind `OPTIONS_H2_ENABLED=false`; P4 adds daily ATM ~30DTE IV capture on the 40-name list to build the history.
  - **H3 (`H3-US`):** Diagnostic shadow VCP arm only (not a graduation test).

---

## 4. Qualification Levels (Section 6.3 Update — For User Approval)

Change requested for user approval at signing — adding **`INSUFFICIENT_DATA`** alongside the original three levels (judged strictly on `FULL` + `STRESS2X` fills, excluding burn-in rows before `forward_start_date`):

- **`INSUFFICIENT_DATA`** *(new — requires user approval)*: `n < min_filtered_events` (`100`) and NOT positive-only at `MID`/`P75`.
- **`REJECTED`**: `n >= min_filtered_events` and any pass condition fails, OR positive only at `MID` or `P75` (even if `n < 100`).
- **`PROVISIONAL`**: Passes on `INDICATIVE` forward data.
- **`QUALIFIED`**: Passes again on `VERIFIED` forward data.
- **Display guard:** Any metric computed on `n < 30` renders as `"n<30, not interpretable"` (exact count always shown).

---

## 5. Sample-Size Estimate (Method B + P2.2 Data — Do NOT Lower `min_filtered_events = 100`)

Formula (for two forward earnings seasons, ~March 2027 interim read and ~June 2027 decision):

```text
Expected Filtered Events (2 seasons) =
    (Reporters per season in frozen S&P 500 ∪ Nasdaq-100 universe)   = 515 unique companies (518 tickers; 3 dual-class pairs)
  × (H0 cost-gate pass share from P2.2 40-name market-hours probe)   = 11/139 = 7.91% overall (mega-cap bucket: 6/58 = 10.34%; UNVALIDATED indicative)
  × (Method B DEV filter fire share at carried <= 0.80x threshold)   = H1a: 27/248 = 10.89% | H1b: 21/203 = 10.34%
  × 2 seasons
```

### Computed Expected Filtered Events (2 Seasons)
| Strategy | Method B DEV Fire Share (median ratio) | Primary Estimate (40-name `7.91%` H0 share) | Mega-Cap Sensitivity (`10.34%` H0 share) | Upper Bound Ceiling (`100%` H0 pass, no spread attrition) | `min_filtered_events` |
|---|---:|---:|---:|---:|---:|
| `H1a-US-v2` | `27/248 = 10.89%` (`med=1.135x`) | **`8.9` (~9 events)** | **`11.6` (~12 events)** | `112.1` | `100` (unchanged) |
| `H1b-US-v2` | `21/203 = 10.34%` (`med=1.219x`) | **`8.4` (~8 events)** | **`11.0` (~11 events)** | `106.5` | `100` (unchanged) |

- **Caveats:**
  1. The H0 pass share (`7.91%` overall / `10.34%` mega-cap) comes from P2.2 Alpaca indicative spreads, which are **unvalidated against broker quotes** (`Item 2 = DEFERRED`).
  2. Method B DEV fire shares (`10.89%` H1a, `10.34%` H1b) were computed mechanically via `options.core.implied_move.compute_method_b_horizon_matched_price(..., max_ratio=0.80)` on the existing 2024–2026 DEV option-bar cache (`options/var/dev_bars_cache_us.json`, 25 tickers — trade bars, not bid/ask mids).
  3. Notice the structural ceiling: even with **zero** H0 spread attrition (`100%` passing), 2 seasons of `S&P 500 ∪ Nasdaq-100` barely clears `100` (`~107–112`). Under realistic ATM `5+ DTE` spread attrition (remembering even AAPL 6 DTE ATM call was `6.96%` on moomoo), 2 seasons will fall **far below `100`**.

- **Hard rule:** `min_filtered_events = 100` (target `150`) is **NOT** lowered to make the bar reachable.
- **Required User Decision Before Signing (Estimate < 100 Across Two Seasons):**
  1. **Option 1 — Extend holdout to a third earnings season:** Adds ~50% more raw events (`~13–18` filtered at current indicative H0 share; still reaches `>= 100` ONLY if real broker/OPRA H0 pass share is `>= 60%–65%`).
  2. **Option 2 — Widen the frozen universe (e.g. Russell 1000 / broad US optionable names):** Increases raw reporters/season, but adds mid/small-cap names whose P2.2 H0 pass rates were `2.0%`–`12.5%` and increases API polling footprint; only reaches `100` if real broker/OPRA spreads are substantially tighter than indicative.
  3. **Option 3 — Downgrade H1a-US-v2 and H1b-US-v2 to descriptive-only (non-graduation):** Preserves `min_filtered_events = 100` and honest power standards while using P4 shadow capture to measure real H0 spread pass rates, live Method B fire rates, and build H2 `IV30` history until broker-quote validation (or OPRA) establishes whether US buyer-only spreads can clear H0 at all.

---

## 6. Pending v2 Registry Inventory & Sign-Off (Hashes TBD — NOT CREATED YET)

| Experiment ID | Supersedes | Selected Method | `forward_start_date` | Canonical SHA-256 |
|---|---|---|---|---|
| `H1a-US-v2` | `H1a-US-v1` | `horizon_matched_price` (Method B — mechanical P2.2 result) | `2027-01-04` (draft) | `TBD-UNTIL-SIGN` (JSON not created) |
| `H1b-US-v2` | `H1b-US-v1` | `horizon_matched_price` (Method B — mechanical P2.2 result) | `2027-01-04` (draft) | `TBD-UNTIL-SIGN` (JSON not created) |

- **Sign-off Status:** `DRAFT — NOT SIGNED — HASHES TBD`
- **Signature Mechanism:** No v2 registry JSONs or `options/registry/SIGNATURE.json` exist yet. Once the user selects an option from Section 5, approves/edits the DRAFT volume liquidity gate, confirms `forward_start_date`, frozen universe, and `INSUFFICIENT_DATA`, we will generate the v2 registry JSONs and record the user's explicit `"I sign"` in `options/registry/SIGNATURE.json` (hashes + date) without modifying any registry JSON.
