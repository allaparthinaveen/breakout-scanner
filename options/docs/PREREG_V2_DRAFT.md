# DRAFT — NOT SIGNED — HASHES TBD
# Pre-Registration v2 (Final Signing Package): Buyer-Only Shadow/Paper Options Signal Engine

> **STATUS: `DRAFT — NOT SIGNED — HASHES TBD` (Option 3 + `H0-US-v2` — Ready for Final User Sign-Off)**  
> Do **NOT** create v2 registry JSONs (`H0-US-v2.json`, `H1a-US-v2.json`, `H1b-US-v2.json`), stamp `options/registry/SIGNATURE.json`, or write P4 production code until the user explicitly confirms `"I sign"`. **`H0-US-v1` and ALL v1 registry files in `options/registry/` stay byte-identical forever.**

> **INDICATIVE DATA LIMITATION & P2.2 ITEM 2 `DEFERRED` STANDING DISCLOSURE (First-Page Disclosure):**  
> P2.2 Item 2 (broker quote pairing) is **`DEFERRED` (not passed)**. **Alpaca indicative spreads are unvalidated against broker quotes, results are directional only, and the pairing test (or OPRA) is mandatory before any result is called more than directional, before any `QUALIFIED` consideration, and before any real-money discussion.** Any DEV or forward result produced from Alpaca Basic indicative quotes can never exceed `PROVISIONAL`. Qualification requires passing again on `VERIFIED` forward data (OPRA or cross-checked broker quotes) with verified transaction costs.

---

## 1. Option 3 Decision, Scope & `H0-US-v2` Decision Contract (US Lane)

Following P2.2 market-hours feed-quality results and the Section 6 sample-size calculation (`~8–12` expected filtered events across two seasons vs unchanged `min_filtered_events = 100`), the owner adopted **Option 3** and promoted the US cost gate to a dedicated new frozen experiment ID **`H0-US-v2`**:

### Active Scope & Graduation Matrix
| Experiment / Track | Role Under v2 | Graduation Test? | Data Role | Status |
|---|---|---|---|---|
| **`H0-US-v2`** *(supersedes `H0-US-v1`)* | **Sole US decision test (cost gate)** | Prerequisite decision gate | `FORWARD` (post-`forward_start_date`) | Draft (JSON not created yet) |
| **`H1a-US-v2`** *(supersedes `H1a-US-v1`)* | **Descriptive-only** (Method B, `<= 0.80x`) | **No (non-graduation)** | **`DEV` only (NOT `FORWARD`)** | Draft (JSON not created yet) |
| **`H1b-US-v2`** *(supersedes `H1b-US-v1`)* | **Descriptive-only** (Method B, `<= 0.80x`) | **No (non-graduation)** | **`DEV` only (NOT `FORWARD`)** | Draft (JSON not created yet) |
| **`H2-US-v1`** | Cheap IV straddle (daily ATM 30DTE IV history build only) | No (blocked) | History collection | **`BLOCKED_NO_IV_HISTORY`** (v1 byte-identical) |
| **`H3-US-v1`** | Diagnostic shadow VCP arm | **No (diagnostic only)** | Descriptive | Frozen (`e92dcacd...`, v1 byte-identical) |
| **`H1a-NSE-v1`** | **Sole remaining graduation test** (pending N-track broker/cost sign-off) | **Yes (only graduation test)** | `FORWARD` (after N-track sign-off) | Frozen (`d7ff8829...`, v1 byte-identical) |

- **Graduation tests remaining:** **`1` (`H1a-NSE-v1` only).** Zero US strategies are graduation tests under v2.
- **v1 Registry Immutability (Explicit):** **`H0-US-v1` and ALL v1 registry files in `options/registry/` stay byte-identical forever.** They are never edited in place; `H0-US-v1`, `H1a-US-v1`, and `H1b-US-v1` are simply recorded as superseded by the new v2 experiment IDs at signing.

### Pre-Registered `H0-US-v2` Contract (Window, Denominator, Min Count, Pairing Prerequisite & Stop Rule)
All parameters below will be frozen inside the new registry file **`options/registry/H0-US-v2.json`** (NOT created yet):
- **Measurement Window:** Strictly post-burn-in, from **`forward_start_date = 2027-01-04` through `2027-03-31`** (US Earnings Season 1, ~61 regular US trading days). All observations strictly before `forward_start_date` are excluded and reported separately as `burn_in_count`.
- **Primary Denominator (Verdict Population):** Confirmed earnings events in the frozen `S&P 500 ∪ Nasdaq-100` universe during the window that **pass the frozen entry-time volume gate at the `15:55 ET` entry snapshot** (and have valid non-stale `<= 60s` bid/ask quotes on both ATM `>= 5 DTE` straddle legs).
  - **Secondary Diagnostic (Always Reported Alongside):** Also report the **all-events pass rate** (all confirmed earnings events with valid non-stale quotes, prior to applying the volume gate) so volume-gate selection impact is 100% transparent.
- **Minimum Valid Gated Events (`min_valid_gated_events = 30`):**
  - The primary population MUST contain at least **`30` valid gated events** before a pass/fail verdict can be rendered.
  - **If `< 30` valid gated events occur in `2027-01-04`–`2027-03-31`:** the verdict is **`INSUFFICIENT_DATA`** and the measurement window **automatically extends to the next earnings season** — **never a pass** (and never a premature fail).
- **Pass Condition (`H0-US-v2`):**
  - On the primary population (`>= 30` valid gated earnings events), round-trip cost (bid/ask spread + commissions/regulatory fees) on the exact ATM `>= 5 DTE` straddle contracts must be **`<= 6.0%` of mid premium in `>= 80.0%` of valid gated events**.
  - **40-Name Intraday Panel — INFORMATION-ONLY (NOT PART OF THE VERDICT):** The fixed 40-name (`universe_probe_40.json`) `5x/day` intraday spread sampling panel is explicitly **removed from the H0 pass condition** and logged strictly as **information-only** telemetry (plus daily ATM `~30 DTE` IV capture for H2 history).
- **Mandatory Pre-Verdict Feed Validation (Pairing Test or OPRA):**
  - **No `H0-US-v2` verdict may be issued until the deferred broker-pairing test (P2.2 Item 2) OR verified OPRA data is completed first.**
  - **Deadline:** **`2027-01-31` or before the H0 verdict, whichever comes first.**
  - **Mechanical `> 1.5x` Guard:** If the pairing test (`>= 8` valid `<= 90s` pairs) produces a median Alpaca/broker dollar-spread ratio **`> 1.5x`**, the `H0-US-v2` verdict on Alpaca indicative quotes is **`INCONCLUSIVE` pending broker/OPRA evidence — NEVER `FAIL`** (and never a pass). If the ratio is `<= 1.5x`, indicative is accepted as a conservative cost proxy for the H0 verdict (still capped at `PROVISIONAL` until verified on OPRA/broker quotes). If verified OPRA data is used instead, H0 is judged directly on OPRA quotes.
- **HARD STOP RULE (IN WRITING BEFORE ANY FORWARD DATA):**
  - Once the pre-verdict pairing (`<= 1.5x`) or OPRA prerequisite is satisfied AND `>= 30` valid gated events are collected: **if `H0-US-v2` fails (`< 80.0%` of valid gated events at `<= 6.0%` round-trip cost), the US single-stock options lane closes.**
  - No threshold relaxation, no selective bucket carving, and no US graduation test proceeds.

### Data Integrity Note (`DEV`, NOT `FORWARD`)
- **All `H1a-US-v2` and `H1b-US-v2` events captured during the descriptive window count strictly as `DEV`, NOT `FORWARD`.**
- Descriptive captures may **never** be retroactively re-labeled as `FORWARD` or counted toward graduation.
- Any later US graduation test (only possible if `H0-US-v2` passes on verified data) **MUST** use a **new `experiment_id`** (e.g. `H1a-US-v3`), a newly signed pre-registration, and **fresh `FORWARD` data starting from zero** strictly after that new signature.

---

## 2. Process Note & Withdrawal of v1 Implied-Move Definition

### Process Note (Full Transparency)
- The P3.2 DEV backtest (`options/research/backtest_us.py`) ran before any formal user signature was recorded.
- An earlier revision of `options/docs/PREREG_OPTIONS.md` erroneously marked itself `SIGNED` after a casual phase go-ahead; that text was reverted to `PENDING USER CONFIRMATION` and no `SIGNATURE.json` exists.
- **`H0-US-v1` and all v1 registry JSONs in `options/registry/` remain byte-identical forever.**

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
- **Carried Filter Rule (`H1a-US-v2` and `H1b-US-v2`, descriptive-only):** Fire if `implied <= 0.8 * comparator`. The `0.8` constant is **carried from v1, never fitted**, and has no tunable default in code (read strictly from the frozen registry).
- *(Reference: Method A `iv_event_extraction` remains implemented and tested in `options/core/implied_move.py` but is NOT active under v2.)*

---

## 4. Burn-In Timeline (`forward_start_date`), Frozen Universe & DRAFT Volume Liquidity Gate

### `forward_start_date` Ratchet Rule & P4 Operational Burn-In Timeline
- **`forward_start_date` (DRAFT — User Confirms at Signing):** **`2027-01-04`**.
- **Ratchet rule (one-way only):** **`forward_start_date` can ONLY move later, never earlier, and only with a logged reason** recorded before the revised start date.
- **P4 Operational Burn-In Timeline:**
  1. **P4 build & unit verification:** Completed only after user signs `SIGNATURE.json` and authorizes P4.
  2. **Mandatory 2-full-trading-week operational burn-in:** **Must finish BEFORE `2027-01-04`** (requiring P4 shadow capture to start cleanly on or before `2026-12-18` so 2 full trading weeks of zero-fabrication, idempotent, rate-limited operation complete prior to `2027-01-04`).
  3. **Slippage rule:** If P4 operational burn-in does not finish before `2027-01-04`, `forward_start_date` MUST move later with a logged reason so burn-in never overlaps the `H0-US-v2` measurement window.
  4. **Strict exclusion:** Every observation strictly before `forward_start_date` is excluded from all statistics in `options/core/stats.py` and reported separately as `burn_in_count`.
  5. **Feed-validation deadline:** Deferred broker-pairing test (P2.2 Item 2) or OPRA upgrade must complete on or before **`2027-01-31`** (or before the `H0-US-v2` verdict, whichever comes first).

### Frozen US Universe (`S&P 500 ∪ Nasdaq-100`) — Provenance, Dedupe & `503 ∪ 101` Explanation
- **Frozen File:** `options/research/universe_us_sp500_ndx100.json`
- **Sources:**
  - S&P 500 constituents: `https://en.wikipedia.org/wiki/List_of_S%26P_500_companies`
  - Nasdaq-100 constituents: `https://en.wikipedia.org/wiki/List_of_NASDAQ-100_companies`
- **Effective Date & Retrieval Timestamp:** Effective **`2026-12-01`**; retrieved **`2026-12-01T16:20:07+00:00`** (UTC) / `2026-12-01 11:20:07 ET`.
- **Canonical JSON SHA-256 (`sort_keys=True, separators=(',', ':')`):** `80e706a814daa6e454f92bc1578c728ef01214e01e073cdcf9214193d0ffc790`
- **Raw File SHA-256:** `19ba71a034417b6409de797d6a25b2de7f435ab40d73378bf4832a5a41ca6afa`
- **Why `"503 ∪ 101 = 518"`:**
  - S&P 500 tracks **500 companies** represented by **`503` tickers** because three constituents have two share classes simultaneously in the index: **`GOOG` / `GOOGL`** (Alphabet), **`FOX` / `FOXA`** (Fox Corp.), and **`NWS` / `NWSA`** (News Corp.).
  - Nasdaq-100 tracks **100 companies** represented by **`101` tickers** because Alphabet has both **`GOOG`** and **`GOOGL`** included.
  - Overlap (`S&P 500 ∩ Nasdaq-100`) = **`86` tickers**; Nasdaq-100-only additions = **`15` tickers** (`ALAB`, `ALNY`, `ARM`, `ASML`, `CCEP`, `CRWV`, `FER`, `MELI`, `MSTR`, `NBIS`, `PDD`, `RKLB`, `SHOP`, `SPCX`, `TRI`).
  - Exact set union: **`503 + 101 - 86 = 518` unique tickers** (**`515` unique issuing companies** after grouping the 3 dual-class share pairs).
- **Deduplication & Normalization Notes:**
  - All scraped symbols were whitespace-trimmed, uppercased, deduplicated via exact set union, and lexicographically sorted.
  - Dot-class tickers (`BF.B`, `BRK.B`) are preserved in canonical index notation (downstream vendor adapters map `.` -> `-` only at request time while storing canonical symbols).
  - **Event-level dual-class deduplication:** For `GOOG/GOOGL`, `FOX/FOXA`, and `NWS/NWSA`, only one primary share class per company is counted per corporate earnings report (`515` unique quarterly reporters/season) so a single announcement is never double-counted.
  - **Capture policy:** Log **all** events in the frozen universe; apply volume/liquidity and implied-move filters at analysis time (preserving exact all-events vs gated pass rates, rejection counts, and matched unfiltered controls).

### Entry-Time Liquidity Gate & OI Replacement (`DRAFT — PENDING USER REVIEW`, First Principles — NOT Tuned to DEV)
Will be frozen inside `H0-US-v2.json`, `H1a-US-v2.json`, and `H1b-US-v2.json` once approved:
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
- **`INSUFFICIENT_DATA`** *(new — user approves at signing)*: `n < min_filtered_events` (`100`) and NOT positive-only at `MID`/`P75` (and for `H0-US-v2`, `< 30` valid gated events, extending the window to the next season — never a pass).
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

- **Options evaluated before signing:** (Option 1) 3rd season (`~13–18` at indicative H0 share); (Option 2) wider universe (thinner names + polling load); **(Option 3 — SELECTED)** downgrade `H1a-US-v2` and `H1b-US-v2` to descriptive-only (`DEV`, non-graduation), promote the US cost gate to `H0-US-v2` as the sole US decision test with a hard stop rule, and keep `min_filtered_events = 100` intact.

---

## 7. Pending v2 Registry Plan & Exact Files to Be Hashed at Signing (`DRAFT — NOT SIGNED`)

### New v2 Registry Files to Create ONLY After User Go-Ahead (Not Created Yet)
| Experiment ID | File Path (Not Created Yet) | Supersedes (Byte-Identical) | Role | `forward_start_date` | Canonical SHA-256 |
|---|---|---|---|---|---|
| `H0-US-v2` | `options/registry/H0-US-v2.json` | `H0-US-v1` | **Sole US decision test** (window `2027-01-04`–`2027-03-31`, gated denominator, `min >= 30`, `<= 6%` in `>= 80%`, volume gate, `2027-01-31` pairing/OPRA deadline, `> 1.5x -> INCONCLUSIVE`, hard stop rule) | `2027-01-04` (ratchet: later-only) | `TBD-UNTIL-CREATED` |
| `H1a-US-v2` | `options/registry/H1a-US-v2.json` | `H1a-US-v1` | Descriptive-only (`DEV`, non-graduation, Method B, `<= 0.80x`, volume gate) | `2027-01-04` (ratchet: later-only) | `TBD-UNTIL-CREATED` |
| `H1b-US-v2` | `options/registry/H1b-US-v2.json` | `H1b-US-v1` | Descriptive-only (`DEV`, non-graduation, Method B, `<= 0.80x`, volume gate) | `2027-01-04` (ratchet: later-only) | `TBD-UNTIL-CREATED` |

### Exact List of Files to Be Hashed in `options/registry/SIGNATURE.json` at Signing
1. **New v2 registry JSONs (created before signing, then frozen):**
   - `options/registry/H0-US-v2.json`
   - `options/registry/H1a-US-v2.json`
   - `options/registry/H1b-US-v2.json`
2. **Untouched active v1 registry JSONs (byte-identical):**
   - `options/registry/H0-NSE-v1.json` (`1da09f85c33f047128ad822c5e6537a64a827f21329ea06ff5c1df1eaa77505f`)
   - `options/registry/H1a-NSE-v1.json` (`d7ff8829d944fb992e00b7137e26198025d6e44c4f8cf165eaec96d921d55273`)
   - `options/registry/H2-US-v1.json` (`9f4ae536f6041ac2130806f2cc61c1c5205bbb587afe6e82ab6b486e72751ce3`)
   - `options/registry/H3-US-v1.json` (`e92dcacdb365fc15469f4abe1b89d11d8aae39729e72cddbb4d5dc55eeeb9608`)
3. **Untouched superseded v1 registry JSONs (byte-identical, recorded as `SUPERSEDED` for full lineage):**
   - `options/registry/H0-US-v1.json` (`871a56793ee757112006e0fa698a701375f9516c7822111c719eb0b67fee7128`)
   - `options/registry/H1a-US-v1.json` (`b24a3202e926a6d2af6da1e52570d3fc5b57fc73c9ac5d43e4aab00874f1b93d`)
   - `options/registry/H1b-US-v1.json` (`71bc7d1d11913cb8584706b3340aa6bff7d982a071e078df5dc9ee34e2135cc8`)
4. **Frozen universe & pre-registration document:**
   - `options/research/universe_us_sp500_ndx100.json` (canonical SHA-256 `80e706a814daa6e454f92bc1578c728ef01214e01e073cdcf9214193d0ffc790` / file SHA-256 `19ba71a034417b6409de797d6a25b2de7f435ab40d73378bf4832a5a41ca6afa`)
   - `options/research/universe_probe_40.json` (40-name info-only panel + H2 IV30 history list)
   - `options/docs/PREREG_OPTIONS_V2.md` (final promoted copy of `PREREG_V2_DRAFT.md` once hashes are filled prior to user's `"I sign"`)

- **Sign-Off Status:** `DRAFT — NOT SIGNED — HASHES TBD`
- **Signature Mechanism:** No v2 registry JSONs, `options/registry/SIGNATURE.json`, or P4 production code exist yet. Only after explicit user confirmation (`"I sign"`) will `options/registry/SIGNATURE.json` be written with the exact file SHA-256 hashes above and signing date, without modifying any frozen registry JSON.
