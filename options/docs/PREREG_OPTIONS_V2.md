# Pre-Registration v2 (US Package): Buyer-Only Shadow/Paper Options Signal Engine

> **STATUS: `PENDING USER SIGNATURE — NOT YET SIGNED`**  
> All 3 US v2 registry JSONs (`H0-US-v2.json`, `H1a-US-v2.json`, `H1b-US-v2.json`) are frozen with verified canonical SHA-256 hashes below. **No `options/registry/SIGNATURE.json` and no P4 production code exist yet.** Do NOT stamp `SIGNATURE.json` or write P4 code until the user explicitly confirms `"I sign"`. **`H0-US-v1` and ALL v1 registry files in `options/registry/` stay byte-identical forever.**

> **INDICATIVE DATA LIMITATION & P2.2 ITEM 2 `DEFERRED` STANDING DISCLOSURE (First-Page Disclosure):**  
> P2.2 Item 2 (broker quote pairing) is **`DEFERRED` (not passed)**. **Alpaca indicative spreads are unvalidated against broker quotes, results are directional only, and the pairing test (or OPRA) is mandatory before any result is called more than directional, before any `QUALIFIED` consideration, and before any real-money discussion.** Any DEV or forward result produced from Alpaca Basic indicative quotes can never exceed `PROVISIONAL`. Qualification requires passing again on `VERIFIED` forward data (OPRA or cross-checked broker quotes) with verified transaction costs.

---

## 1. Signature Scope (US Package Only) & Explicit Exclusions

This pre-registration and its future `options/registry/SIGNATURE.json` cover **the US v2 package ONLY**:

### Covered by This US v2 Signature
| File Path | Role in Signature | Canonical SHA-256 |
|---|---|---|
| `options/registry/H0-US-v2.json` | **Sole US decision test** (cost gate + hard stop rule) | `6ca2d15e5d327c25f16b6a28a9617fd530c3439aaca40eabb74e80ffad16359b` |
| `options/registry/H1a-US-v2.json` | Descriptive-only US earnings capture (`DEV`, non-graduation) | `54720967f3b8086d5a682e3e659305359e18899e1f2883cf7e1bfe8a5821739b` |
| `options/registry/H1b-US-v2.json` | Descriptive-only US pre-earnings vol run-up (`DEV`, non-graduation) | `4de61fae687b108393933b920a1bb05ab9459e10d5287795b192864d0d06cfa4` |
| `options/research/universe_us_sp500_ndx100.json` | Frozen US universe (`S&P 500 ∪ Nasdaq-100`, `518` tickers / `515` companies) | `80e706a814daa6e454f92bc1578c728ef01214e01e073cdcf9214193d0ffc790` |
| `options/research/universe_probe_40.json` | Information-only 40-name intraday telemetry + H2 `IV30` history list | `c1369290f564728f3d3e906df3bf387d40de74f65765ec7db198667cdd426941` |
| `options/docs/PREREG_OPTIONS_V2.md` | This pre-registration document (raw file SHA-256 stamped in `SIGNATURE.json` at signing) | *(recorded in `SIGNATURE.json` over exact signed bytes)* |
| `options/registry/H0-US-v1.json` | Superseded v1 US lineage (byte-identical, untouched) | `871a56793ee757112006e0fa698a701375f9516c7822111c719eb0b67fee7128` |
| `options/registry/H1a-US-v1.json` | Superseded v1 US lineage (byte-identical, untouched) | `b24a3202e926a6d2af6da1e52570d3fc5b57fc73c9ac5d43e4aab00874f1b93d` |
| `options/registry/H1b-US-v1.json` | Superseded v1 US lineage (byte-identical, untouched) | `71bc7d1d11913cb8584706b3340aa6bff7d982a071e078df5dc9ee34e2135cc8` |

### Explicitly **NOT COVERED** by This Signature
| File Path | Status Under This Signature | Canonical SHA-256 (Byte-Identical Reference) |
|---|---|---|
| `options/registry/H0-NSE-v1.json` | **NOT COVERED** — deferred to dedicated NSE pre-registration after N0 | `1da09f85c33f047128ad822c5e6537a64a827f21329ea06ff5c1df1eaa77505f` |
| `options/registry/H1a-NSE-v1.json` | **NOT COVERED** — deferred to dedicated NSE pre-registration after N0 | `d7ff8829d944fb992e00b7137e26198025d6e44c4f8cf165eaec96d921d55273` |
| `options/registry/H2-US-v1.json` | **NOT COVERED** — remains `BLOCKED_NO_IV_HISTORY` (daily 30DTE IV capture only) | `9f4ae536f6041ac2130806f2cc61c1c5205bbb587afe6e82ab6b486e72751ce3` |
| `options/registry/H3-US-v1.json` | **NOT COVERED** — diagnostic shadow VCP arm only | `e92dcacdb365fc15469f4abe1b89d11d8aae39729e72cddbb4d5dc55eeeb9608` |

- **NSE Pre-Registration Mandate:** **`H1a-NSE` gets its own separate pre-registration after N0**, including a dedicated sample-size feasibility estimate and a review of the implied-move definition for the monthly-expiry horizon problem (monthly NSE contracts have up to ~30 DTE of post-event time value, which must be addressed before NSE forward capture begins).
- **Active US graduation tests under this package:** **`0`** (Option 3: `H1a-US-v2` and `H1b-US-v2` are descriptive-only, non-graduation; `H0-US-v2` is the sole US decision test).
- **v1 Immutability:** **`H0-US-v1` and ALL v1 registry files in `options/registry/` stay byte-identical forever.**

---

## 2. Sole US Decision Test: `H0-US-v2` Contract & Hard Stop Rule

All parameters below are frozen inside `options/registry/H0-US-v2.json` (`6ca2d15e5d327c25f16b6a28a9617fd530c3439aaca40eabb74e80ffad16359b`):

- **Measurement Window:** Strictly post-burn-in, **`2027-01-04` (`forward_start_date`) through `2027-03-31`** (US Earnings Season 1, ~61 regular US trading days). All observations strictly before `forward_start_date` are excluded and reported separately as `burn_in_count`.
- **Primary Denominator (Verdict Population):** Confirmed earnings events in frozen `S&P 500 ∪ Nasdaq-100` during the window that **pass the final volume gate at the `15:55 ET` entry snapshot** and have valid non-stale (`<= 60s`) bid/ask quotes on both ATM `>= 5 DTE` straddle legs.
- **Required Reported Outputs Next to Every H0 Result (Mandatory):**
  1. `valid_gated_events_count` (primary denominator `N`)
  2. `gated_pass_rate` (fraction of valid gated events with round-trip cost `<= 6.0%` of mid)
  3. `all_events_pass_rate` (all confirmed earnings events with valid non-stale quotes, pre-volume-gate)
  4. **`stale_quote_exclusion_count`** (count of events excluded for quote staleness `> 60s` or missing quotes)
  5. **`stale_quote_exclusion_rate`** (fraction of candidate events excluded for quote staleness)
  6. `burn_in_count` (pre-`forward_start_date` rows excluded)
- **Minimum Valid Gated Events (`min_valid_gated_events = 30`):**
  - If `< 30` valid gated events occur during `2027-01-04`–`2027-03-31`, the verdict is **`INSUFFICIENT_DATA`** and the measurement window **extends to the next earnings season — never a pass** (and never a premature fail).
- **Pass Condition:** On the primary population (`>= 30` valid gated events), round-trip cost (bid/ask spread + commissions/regulatory fees) on the exact ATM `>= 5 DTE` straddle contracts is **`<= 6.0%` of mid premium in `>= 80.0%` of valid gated events**.
- **40-Name Intraday Panel — INFORMATION-ONLY (NOT PART OF THE VERDICT):**
  - `options/research/universe_probe_40.json` (`5x/day` intraday sampling) is explicitly **removed from the H0 pass condition** and logged strictly as information-only telemetry and H2 `IV30` history collection.
- **Mandatory Pre-Verdict Feed Validation (Pairing Test or OPRA):**
  - **The H0 verdict REQUIRES the deferred broker-pairing test (P2.2 Item 2) OR OPRA data to be completed first.**
  - **Deadline:** **`2027-01-31` or before the H0 verdict, whichever comes first.**
  - **Mechanical `> 1.5x` Guard:** If the median Alpaca/broker dollar-spread ratio on the pairing test (`>= 8` valid `<= 90s` pairs) is **`> 1.5x`**, the H0 verdict on Alpaca indicative quotes is **`INCONCLUSIVE` pending broker/OPRA evidence — NEVER `FAIL`** (and never a pass). If `<= 1.5x`, indicative is accepted as a conservative cost proxy for H0 (subject to the `PROVISIONAL` ceiling).
- **HARD STOP RULE (IN WRITING BEFORE ANY FORWARD DATA):**
  - Once pre-verdict feed validation (`<= 1.5x` or OPRA) and `>= 30` valid gated events are satisfied: **if `H0-US-v2` fails (`< 80.0%` of valid gated events at `<= 6.0%` round-trip cost), the US single-stock options lane closes.** No loosening, no bucket carving, and no US graduation test proceeds.

### Data Integrity Note (`DEV`, NOT `FORWARD`)
- **All `H1a-US-v2` and `H1b-US-v2` events captured during this descriptive window count strictly as `DEV`, NOT `FORWARD`.**
- Descriptive captures may never be retroactively re-labeled as `FORWARD`. Any later US graduation test (only if `H0-US-v2` passes on verified data) **MUST** use a **new `experiment_id`** (e.g. `H1a-US-v3`), a newly signed pre-registration, and **fresh `FORWARD` data starting from zero**.

---

## 3. Process Note, Method B Selection & Final Volume Gate

### Process Note & Withdrawn v1 Implied-Move Definition
- P3.2 DEV ran before any formal signature; an earlier erroneous self-sign in `PREREG_OPTIONS.md` was reverted to `PENDING USER CONFIRMATION` and no `SIGNATURE.json` exists.
- The v1 `5+ DTE` straddle vs 1-day realized ratio had a horizon mismatch (`~1.68x–1.81x`, starving v1 to `4/248` H1a / `3/203` H1b). The replacement method was selected mechanically on P2.2 live data, carrying `0.80` unchanged (unfitted).

### Mechanical Method Selector Result (Verbatim — `options/core/method_selector.py`)
```text
MethodSelectionResult(decision='B', method_name='horizon_matched_price', reason='Pre+post sane IV share 86.84% (66/76) < 95.0%', evidence={'status': 'PASS', 'atm_contracts_total': 76, 'pre_and_post_sane_iv_count': 66, 'pre_and_post_sane_iv_share': 0.868421052631579, 'threshold_required': 0.95})
```
- **Active method (`H1a-US-v2`, `H1b-US-v2`):** **Method B (`horizon_matched_price`)** — `implied = (call_mid + put_mid) / spot`; `comparator` = median over last 8 prior reports of `|close(last session <= entry_date + DTE) - close(entry_date)| / close(entry_date)`; fire iff `implied <= 0.8 * comparator`. Reject if `< 8` prior reports or missing quotes/spot.

### FINAL Entry-Time Volume Liquidity Gate (Replacing Absent OI — First Principles, Not Tuned to DEV)
Frozen in `H0-US-v2.json`, `H1a-US-v2.json`, and `H1b-US-v2.json` (`volume_gate_status = "FINAL"`):
- **Why OI is replaced:** `openInterest` is `0/142` (`ABSENT_IN_RESPONSE`) in Alpaca data-host snapshots; trading host is never called (R5).
- **Rule (per leg — call AND put independently — at `15:55 ET` entry snapshot, using `dailyBar` & `prevDailyBar`):**
  1. **Session-date verified (mandatory):** Match `dailyBar.t` == entry session `S` and `prevDailyBar.t` == immediately preceding regular trading session `S-1`. Any missing bar or stale-date bar counts as **`0`** (never forward-filled).
  2. **`prev_vol >= 200`** (`min_prev_session_vol = 200`, session `S-1`).
  3. **`curr_vol >= 200`** (`min_curr_session_vol = 200`, session `S` at `15:55 ET`).
  4. **`curr_trades >= 10`** (`min_curr_session_trades = 10` on `dailyBar.n`, rejecting single block prints on dead strikes).
- **First-principles basis:** `<= 5%` daily participation on 1–10 contracts (`>= 200`/day) + 2-session persistence (`>= 400` contracts across `S-1` and `S` replacing `OI >= 500` standing-depth proof) + `>= 10` distinct trades today. Spread cap unchanged (`<= 6%` of mid, or `<= $0.10` if mid `< $2.00`).

---

## 4. `forward_start_date`, P4 Burn-In Timeline, Frozen Universe & Sample-Size Audit

### `forward_start_date` Ratchet & P4 Timeline
- **`forward_start_date = 2027-01-04`.**
- **Ratchet rule:** **`forward_start_date` can ONLY move later, never earlier, and only with a logged reason.**
- **P4 operational burn-in timeline:** Mandatory **2-full-trading-week operational burn-in MUST finish BEFORE `2027-01-04`** (requiring clean P4 shadow start on/before `2026-12-18`). If burn-in slips past `2027-01-04`, `forward_start_date` moves later with a logged reason so burn-in never overlaps the `H0-US-v2` window.
- **Feed-validation deadline:** Broker pairing test (P2.2 Item 2) or OPRA upgrade must finish by **`2027-01-31`** or before the `H0-US-v2` verdict (whichever comes first).

### Frozen US Universe (`options/research/universe_us_sp500_ndx100.json`)
- **Sources:** Wikipedia `https://en.wikipedia.org/wiki/List_of_S%26P_500_companies` and `https://en.wikipedia.org/wiki/List_of_NASDAQ-100_companies`.
- **Effective Date & Retrieval Timestamp:** Effective `2026-12-01`; retrieved **`2026-12-01T16:20:07+00:00`** (UTC).
- **Canonical JSON SHA-256:** `80e706a814daa6e454f92bc1578c728ef01214e01e073cdcf9214193d0ffc790` (raw file SHA-256: `19ba71a034417b6409de797d6a25b2de7f435ab40d73378bf4832a5a41ca6afa`).
- **Why `"503 ∪ 101 = 518"`:** S&P 500 has 500 companies / `503` tickers (3 dual-class pairs: `GOOG/GOOGL`, `FOX/FOXA`, `NWS/NWSA`); Nasdaq-100 has 100 companies / `101` tickers (`GOOG/GOOGL`); overlap = `86`; Nasdaq-100-only = `15` (`ALAB`, `ALNY`, `ARM`, `ASML`, `CCEP`, `CRWV`, `FER`, `MELI`, `MSTR`, `NBIS`, `PDD`, `RKLB`, `SHOP`, `SPCX`, `TRI`); exact union = **`503 + 101 - 86 = 518` tickers (`515` unique companies)**.
- **Dedupe notes:** Trimmed, uppercased, set-deduplicated, sorted; dot-class tickers (`BF.B`, `BRK.B`) preserved canonically; dual-class pairs deduplicated to 1 corporate earnings event per announcement so no report is double-counted. Log all events; filter at analysis time.

### Sample-Size Audit & Qualification Levels (`INSUFFICIENT_DATA` Addition)
- Formula (`515 reporters × P2.2 H0 <=6% share [7.91% overall / 10.34% mega-cap, unvalidated] × Method B DEV fire share [H1a 27/248 = 10.89% | H1b 21/203 = 10.34%] × 2 seasons`): expected filtered events = **`~8.9` (`~11.6` mega-cap) for H1a** and **`~8.4` (`~11.0` mega-cap) for H1b**, far below unchanged `min_filtered_events = 100` — motivating Option 3.
- Qualification levels (judged strictly on `FULL` + `STRESS2X`, pre-`forward_start_date` excluded, `n < 30` displayed as `"n<30, not interpretable"`): **`INSUFFICIENT_DATA`** (new: `n < min_events` and not positive-only at `MID`/`P75`; for `H0-US-v2`, `< 30` valid gated events extending window to next season), **`REJECTED`**, **`PROVISIONAL`** (indicative ceiling), **`QUALIFIED`** (`VERIFIED` forward data only).

---

## 5. User Sign-Off (`PENDING USER SIGNATURE — NOT YET SIGNED`)

- **Owner:** Mr N
- **Sign-Off Status:** `PENDING USER SIGNATURE — NOT YET SIGNED`
- **Mechanism:** When the user explicitly replies **`"I sign"`**, `options/registry/SIGNATURE.json` will be written with the signing date and exact SHA-256 hashes for the US v2 package files in Section 1 (and explicitly listing NSE files, `H2-US-v1`, and `H3-US-v1` as `NOT_COVERED`), without modifying any frozen JSON file.
