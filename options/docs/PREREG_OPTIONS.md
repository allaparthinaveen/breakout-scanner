# Pre-Registration: Buyer-Only Shadow/Paper Options Signal Engine (v1)

> **INDICATIVE DATA LIMITATION (First-Page Disclosure):**
> Any DEV or forward result produced from Alpaca Basic indicative quotes is directional evidence only and **can never exceed `PROVISIONAL`**. No hypothesis may reach `QUALIFIED` or enter any real-money discussion until it passes again on `VERIFIED` forward data (OPRA or cross-checked broker quotes) with verified transaction costs.

**Status:** `PENDING USER CONFIRMATION` (Awaiting explicit `"I sign"` from user; signature will be recorded in `options/registry/SIGNATURE.json` without changing frozen registry hashes.)  
**Mission:** Test whether any buyer-only options edge survives real spreads, commissions, and statutory charges in US and NSE lanes. Every hypothesis is allowed to fail; no hypothesis is to be tuned into profitability.

---

## 1. Data Roles & Anti-Overfitting Rules

- **DEV:** Offline backtest (P3.2) on 2024-onward indicative history + locally cached equity price history. Feasibility and sanity checks only — **no parameter fitting, no pass/fail graduation**.
- **FORWARD (Holdout):** Shadow/paper data collected strictly **after** these registry files are frozen and signed. Only FORWARD data can qualify a hypothesis.
  - **Checkpoint 1 (Interim descriptive read):** after earnings season one (~March 2027). No early pass/fail graduation.
  - **Checkpoint 2 (Decision):** after earnings season two (~June 2027).
- **No tuning against FORWARD data.** Any rule or parameter change creates a **new `experiment_id`** and restarts the forward sample from zero.
- **No mixed-version reporting.** Any report spanning more than one `(strategy_id, strategy_version, config_hash)` must raise an error.
- **Regime slices** (bull, bear, sideways, high/low vol, by year) are descriptive only — never gates.
- **NSE holdout caveat:** NSE 2022–2026 equity results are already seen and must never be reused as a holdout.

---

## 2. Execution Scenarios, Data Quality & Qualification Levels

- **Four fill scenarios** logged per trade:
  1. `MID`: Mid price — diagnostic only, **never** used for pass/fail.
  2. `P75`: 75% of the way from mid toward adverse side — optimistic sensitivity.
  3. `FULL`: Buy at ask, sell at bid, leg-by-leg — **PRIMARY result for all pass/fail decisions**.
  4. `STRESS2X`: Spread doubled around mid — stress test.
- **Return definition (`R`):** `(net_exit_value - net_entry_cost) / net_entry_cost`. Also log P&L per unit of underlying move and underlying-move vs IV-change attribution when IV & Greeks are present (never synthesized when missing).
- **Data quality:** Primary statistics include `VERIFIED` and `INDICATIVE` observations only. `DEGRADED` is reported separately. `REJECTED` observations are counted by reason and reported as `rejection_rate` beside every result.
- **Qualification levels (judged strictly on `FULL` + `STRESS2X`):**
  - **`INSUFFICIENT_DATA`**: `n < min_events` and not positive-only at `MID` or `P75`.
  - **`REJECTED`**: `n >= min_events` and any pass condition fails, or positive only at `MID` or `P75`. Failure and data are preserved.
  - **`PROVISIONAL`**: Passes on `INDICATIVE` data.
  - **`QUALIFIED`**: Passes again on `VERIFIED` forward data. Only `QUALIFIED` may lead to a tiny real-money discussion.

---

## 3. Pre-Registered Hypotheses (Frozen Parameters)

### H0: Cost Gate (US and NSE) — Prerequisite Gate
- On the exact contracts a rule would pick, median round-trip cost (spread plus fees, plus all NSE statutory charges) must be **<= 6% of premium in >= 80% of events**.
- **Fail action:** Single-stock options research stops in that lane.

### H1a: Earnings Event Capture (US, NSE) — **Primary Graduation Test**
1. **Event identification:** Confirmed earnings date and session timing (`BMO` or `AMC`) from a named source (NSE: exchange filing timestamp). Unknown date or timing -> **reject**.
2. **Entry:** Long ATM straddle at last snapshot at or before `15:55 ET` (NSE: `15:15 IST`) in the last regular session before the announcement (`AMC` on date D -> enter D; `BMO` on date D -> enter D-1).
3. **Event exposure:** Position **MUST** be held through the announcement.
4. **Exit:** First snapshot at or after `09:45 ET` (NSE: `09:30 IST`, 15 minutes after open) on the first regular session after the announcement is public (`AMC` -> D+1; `BMO` -> D).
5. **Contract:** Nearest listed expiry **>= 5 calendar days** after the event. Weekly allowed for H1a US only; NSE **monthly series only**. Never 0DTE.
6. **Filter:** Trade only if implied move `(call_mid + put_mid) / spot` at entry is **<= 0.8x** the median realized earnings move of the last 8 reports (`abs(close_after - close_before) / close_before`).
7. **Evaluation:** Net return `R` on premium under `FULL` fills, split into underlying-move and IV-change effects where IV/Greeks are available.
8. **Control:** Same events with no implied-move filter.
9. **Pass (US and NSE separately):** Mean net return `> 0`, one-sided 90% bootstrap lower bound `> 0` under `FULL` fills, mean net return `> 0` under `STRESS2X`, **>= 100 filtered events** (target 150).

### H1b: Pre-Earnings Volatility Run-Up (US Only) — **Exploratory Graduation Test (Low Prior)**
- Entry **5 trading days before** the H1a entry session at `15:55 ET`.
- Exit at `15:55 ET` on the last regular session before the announcement (**event is NOT held**).
- Same contract rule, implied-move filter, controls, and pass conditions as H1a. Never merged with H1a.

### H2: Cheap Implied Volatility (US Only) — **Graduation Test (Low Prior)**
- Buy a ~30-day ATM straddle when `IV30 / RV20 < 0.90` and `IV percentile <= 20`. Hold **10 trading days**. No holding through earnings.
- Missing IV -> **reject** signal.
- Control: Same names without the IV rule. Pass conditions as H1a.

### H3: Shadow VCP Arm (US Only) — **Diagnostic Only (Not a Graduation Test)**
- Reads existing VCP-filtered signals read-only from a file (never imports legacy scanner code).
- ~45-day long call near delta `0.70`, no holding through earnings.
- Compared against unfiltered signals and the underlying stock to test whether the momentum filter adds value in options.

### Multiple-Testing & Power Disclosure
- **Graduation test count:** 4 (`H1a-US-v1`, `H1a-NSE-v1`, `H1b-US-v1`, `H2-US-v1`).
- **Statistical power:** Assuming per-trade return standard deviation of ~75% of premium, 150 events can only clear the 90% one-sided bootstrap bar if true mean net return is roughly `+8%` or higher. Passing earns a second season, not live capital.

---

## 4. Frozen Default Rules by Lane

| Rule | US | NSE |
|---|---|---|
| Structure | Long ATM straddle (H1a, H1b, H2) or long call (H3) | Long ATM straddle (H1a) |
| Expiry | H1a/H1b: nearest >= 5 cal days after event (weekly OK). H2: ~30 DTE. H3: ~45 DTE. Never 0DTE. | Monthly series only (>= 5 cal days after event) |
| Liquidity gate | Spread <= 6% of mid (or <= $0.10 if mid < $2), OI >= 500, Vol >= 100 | Draft 6% of mid (finalized after 4 weeks of logged quotes) |
| Fills | `FULL` primary; `MID`, `P75`, `STRESS2X` reported | Same |
| Costs | Broker commission + ORF/exchange + SEC/FINRA (verify) | N2 7-component schedule (0.15% sell STT from 2026-04-01); **NSE profitability blocked until contract-note verified & signed** |
| Sizing | Premium <= 1% of account/trade, <= 5% total open | Same + skip if 1 lot > 3% of account; flag physical settlement if near expiry |
| Earnings | No long premium through earnings except H1a | Same |

---

## 5. Frozen Registry Inventory (`options/registry/`)

| Experiment ID | Role | Graduation Test | Canonical SHA-256 |
|---|---|---|---|
| `H0-US-v1` | US cost gate | No | `871a56793ee757112006e0fa698a701375f9516c7822111c719eb0b67fee7128` |
| `H0-NSE-v1` | NSE cost gate | No | `1da09f85c33f047128ad822c5e6537a64a827f21329ea06ff5c1df1eaa77505f` |
| `H1a-US-v1` | US primary earnings capture | Yes | `b24a3202e926a6d2af6da1e52570d3fc5b57fc73c9ac5d43e4aab00874f1b93d` |
| `H1a-NSE-v1` | NSE primary earnings capture | Yes | `d7ff8829d944fb992e00b7137e26198025d6e44c4f8cf165eaec96d921d55273` |
| `H1b-US-v1` | US exploratory vol run-up | Yes | `71bc7d1d11913cb8584706b3340aa6bff7d982a071e078df5dc9ee34e2135cc8` |
| `H2-US-v1` | US cheap IV straddle | Yes | `9f4ae536f6041ac2130806f2cc61c1c5205bbb587afe6e82ab6b486e72751ce3` |
| `H3-US-v1` | US shadow VCP diagnostic | No | `e92dcacdb365fc15469f4abe1b89d11d8aae39729e72cddbb4d5dc55eeeb9608` |

---

## 6. User Sign-Off (Required Before P3.2 Backtest Code)

- **Reviewer / Owner:** Mr N
- **Sign-off Status:** `PENDING USER CONFIRMATION`
- **Signed Date:** `PENDING`
- **Notes:** Do not self-sign. Once user explicitly confirms `"I sign"`, record the frozen registry SHA-256 hashes and date in `options/registry/SIGNATURE.json` without modifying any registry file hashes.
