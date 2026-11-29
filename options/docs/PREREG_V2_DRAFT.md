# DRAFT — NOT SIGNED — HASHES TBD
# Pre-Registration v2: Buyer-Only Shadow/Paper Options Signal Engine

> **STATUS: `DRAFT — NOT SIGNED — HASHES TBD`**  
> Do **NOT** create v2 registry JSONs, stamp `options/registry/SIGNATURE.json`, or start P4 forward capture until P2.2 live market-hours probe results are delivered and the user explicitly confirms `"I sign"`.

> **INDICATIVE DATA LIMITATION (First-Page Disclosure):**  
> Any DEV or forward result produced from Alpaca Basic indicative quotes is directional evidence only and **can never exceed `PROVISIONAL`**. Qualification requires passing again on `VERIFIED` forward data (OPRA or cross-checked broker quotes) with verified transaction costs.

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

### Pre-Written Selector Rule (Applied Once P2.2 Live 40-Name Probe Completes)
- **Select Method A (`iv_event_extraction`)** if, on the P2.2 40-name market-hours probe, IV is present and sane (`0 < IV < 300%`) on **both** a pre-event and a post-event expiry for **at least 95%** of ATM contracts.
- **Select Method B (`horizon_matched_price`)** otherwise (once valid P2.2 data is available).
- If P2.2 input is missing or `BLOCKED`, selector returns **`UNDECIDED`** (never a default).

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
  - `S&P 500 ∪ Nasdaq-100` constituents, stored as a frozen list with effective date and canonical SHA-256 hash (`TBD-AFTER-PROBE`).
  - Liquidity gate applied on the **entry-time snapshot** per Section 6.6 (US: spread `<= 6%` of mid or `<= $0.10` below `$2`, OI `>= 500` — subject to P2.2 OI availability decision — volume `>= 100`).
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

## 5. Sample-Size Estimate (Fill Blanks After P2.2 — Do NOT Lower `min_filtered_events = 100`)

Formula (for two forward earnings seasons, ~March 2027 interim read and ~June 2027 decision):

```text
Expected Filtered Events (2 seasons) =
    (Reporters per season in frozen S&P 500 ∪ Nasdaq-100 universe)   [TBD-AFTER-PROBE]
  × (H0 cost-gate pass share from P2.2 40-name market-hours probe)   [TBD-AFTER-PROBE]
  × (Selected-method filter fire share; Method B DEV count if B)     [TBD-AFTER-PROBE]
  × 2 seasons
```

- **Hard rule:** `min_filtered_events = 100` (target `150`) is **NOT** lowered to make the bar reachable.
- If the post-P2.2 estimate falls below `100`, present explicit choices to the user before signing:
  1. Extend holdout to a third earnings season;
  2. Widen the frozen universe (e.g. Russell 1000 optionable names); or
  3. Downgrade the test to descriptive-only (non-graduation).

---

## 6. Pending v2 Registry Inventory & Sign-Off (Hashes TBD)

| Experiment ID | Supersedes | Selected Method | `forward_start_date` | Canonical SHA-256 |
|---|---|---|---|---|
| `H1a-US-v2` | `H1a-US-v1` | `TBD-AFTER-PROBE` | `2027-01-04` (draft) | `TBD-AFTER-PROBE` |
| `H1b-US-v2` | `H1b-US-v1` | `TBD-AFTER-PROBE` | `2027-01-04` (draft) | `TBD-AFTER-PROBE` |

- **Sign-off Status:** `DRAFT — NOT SIGNED — HASHES TBD`
- **Signature Mechanism:** Once P2.2 completes and v2 registry JSONs are finalized, the user's explicit `"I sign"` will cover the v2 hashes, `forward_start_date`, frozen universe, and `INSUFFICIENT_DATA` addition, and will be recorded in a separate `options/registry/SIGNATURE.json` (hashes + date) without modifying any registry JSON.
