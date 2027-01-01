# Pre-Registration: Fundamentals-Lite (`FL-US-v1` & `FL-NSE-v1`)

> **STATUS: FROZEN BEFORE DATA COLLECTION & HISTORICAL ANALYSIS**
> **Frozen Date (UTC):** `2027-01-01`
> **Branch:** `fundamentals-lite`
> **Rule:** Do NOT edit thresholds, group definitions, primary metric, minimum sample sizes, or decision rules after data collection or Phase 1b analysis begins.

---

## 1. Purpose & Scope

Test whether breakout candidates with **strong, accelerating quarterly EPS growth** (and positive quarterly revenue growth on US) produce higher **mean R after transaction costs** than breakout candidates without those characteristics.

- **Operating Mode:** Strictly **LOG-ONLY** (`FUNDAMENTALS_LITE_ENABLED`, default `false`). Zero effect on breakout detection, `engine.py`, scoring/grades, `min_auto_entry_score`, rejection gate, slate selection, sizing, safeguards, or the `Setup` model.
- **No Fabrication:** Missing data is stored as `null` with explicit `reason_codes` — never `0`, never guessed. Zero `ticker.info` calls.
- **Separate Market Pre-Registrations:** US (`FL-US-v1`) and NSE (`FL-NSE-v1`) are pre-registered and analysed **strictly separately** due to empirical Phase 0 coverage and data-quality differences.

---

## 2. Phase 0 & Spot-Check Empirical Baseline (Pre-Freeze Evidence)

From `scripts/fundamentals_coverage.py` (`yfinance 1.8.0`, 2027-01-01):
- **US (`215` symbols):** `Operating Revenue` latest YoY pairable = `98.6%` (`212/215`); `quarterly_income_stmt` `Diluted EPS` = `0.0%`; `quarterly_income_stmt` `>= 6Q` revenue = `0.0%` (Yahoo caps non-null revenue at 5 quarters -> `prior_q_revenue_yoy_pct` removed). `earnings_dates` `Reported EPS` latest YoY = `97.2%` (`209/215`), prior-Q YoY = `98.1%` (`211/215`), usable next-earnings date = `99.5%`, last-earnings date = `98.6%`.
- **NSE (`192` symbols):** `Operating Revenue` latest YoY pairable = `43.2%` (`83/192`, missing `2025-09-30` across 57% of symbols) -> **revenue condition excluded from NSE test**. `earnings_dates` `Reported EPS` latest YoY = `88.5%` (`170/192`), prior-Q YoY = `89.1%` (`171/192`), usable next-earnings date = `72.9%`, last-earnings date = `94.8%`.

### Amendment 6: NSE 8-Name EPS Data-Quality Spot-Check (`FAILED`)
Comparing Yahoo `earnings_dates` `Reported EPS` against official Q2 FY27 (Sep 2026) published company filings:

| Symbol | Yahoo `Reported EPS` (Q2 / Q1 FY27) | Published Q2 FY27 Consolidated EPS | Verdict |
|---|---:|---:|---|
| `RELIANCE.NS` | `₹11.34` / `₹9.81` | `₹18.88` (Standalone = `₹11.34`) | **MISMATCH (`-40%`, Standalone; Q4 FY26 was Consolidated `₹12.54` — mixed basis!)** |
| `HDFCBANK.NS` | `₹12.63` / `₹12.35` | `₹13.41` Diluted (Standalone Basic = `₹12.70`) | **MISMATCH (`-5.8%`, Standalone basis)** |
| `ICICIBANK.NS` | `₹20.45` / `₹20.42` | `₹22.75` Consolidated NI/Sh (Standalone ≈ `₹20.45`) | **MISMATCH (`-10.1%`, Standalone basis)** |
| `TCS.NS` | `₹38.37` / `₹38.28` | `₹38.37` | Match |
| `INFY.NS` | `₹19.30` / `₹19.17` | `₹19.30` Diluted | Match |
| `LT.NS` | `₹37.80` / `₹29.96` | `₹37.80` Diluted | Match |
| `ITC.NS` | `₹3.34` / `₹3.76` | `₹3.32` Basic | Close match (`+0.6%`) |
| `BHARTIARTL.NS` | `₹14.44` / `₹13.19` | `₹14.25` Basic | Close match (`+1.3%`) |

**Consequence (Frozen):**
1. NSE continues logging, but every NSE snapshot sets `eps_verified = false` and appends `"NSE_EPS_UNVERIFIED_MIXED_BASIS"` to `reason_codes`.
2. **NSE is excluded from Phase 1b historical event study** (spot-check did not pass).

---

## 3. Data Definitions & Point-in-Time Rules

- **Sources:**
  - `quarterly_income_stmt`: latest-quarter `Operating Revenue` (or `Total Revenue` if present) for `revenue_yoy_pct` ONLY. No `prior_q_revenue_yoy_pct`, no revenue-acceleration logic, no mixing quarterly with annual figures.
  - `earnings_dates`: `Reported EPS`, `EPS Estimate`, `Surprise(%)`, and announcement timestamps.
  - `calendar`: supplementary `next_earnings_date` when absent in `earnings_dates`.
- **Acceleration (`growth_accelerating`):**
  - Defined strictly on **EPS only**: `eps_yoy_pct > prior_q_eps_yoy_pct` (boolean, or `null` if either YoY is `null`).
  - If base EPS (`Q-4` for latest YoY, or `Q-5` for prior-quarter YoY) is `<= 0`, store `null` and record reason `"BASE_NON_POSITIVE"`.
- **Log-Only Surprise Fields (NOT in Group Definitions):**
  - `eps_estimate`, `eps_surprise_pct`, `prior_q_eps_estimate`, `prior_q_eps_surprise_pct`.
- **Point-in-Time (PIT) Guard:**
  - Publication timestamp is taken strictly from `earnings_dates` index timestamp (`announcement_date_known = true` iff that timestamp exists). Retrieval time is NEVER used as publication time.
  - Any quarter with `announcement_time > signal_time` MUST NOT be used.
  - When `announcement_date_known == false`, the row is explicitly marked `pit_verified = false`.

---

## 4. Separate Pre-Registered Hypotheses & Group Definitions

### A. US Pre-Registration (`FL-US-v1`)
- **Hypothesis:** US breakout candidates with accelerating strong Reported EPS growth and >= 10% YoY revenue growth have higher mean R after costs than all other US breakout candidates with `status == "OK"`.
- **Group A (US):**
  - `status == "OK"`
  - `eps_yoy_pct >= 20.0`
  - `growth_accelerating == True` (`eps_yoy_pct > prior_q_eps_yoy_pct`)
  - `revenue_yoy_pct >= 10.0`
- **Group B (US):** `status == "OK"` AND NOT Group A.
- **Group C (US):** `status != "OK"` (reported separately for transparency; excluded from primary A-vs-B CI).

### B. NSE Pre-Registration (`FL-NSE-v1`)
- **Hypothesis:** NSE breakout candidates with accelerating strong Reported EPS growth have higher mean R after costs than all other NSE breakout candidates with `status == "OK"` (subject to resolving `eps_verified = false` before any trading decision).
- **Group A (NSE):**
  - `status == "OK"`
  - `eps_yoy_pct >= 20.0`
  - `growth_accelerating == True` (`eps_yoy_pct > prior_q_eps_yoy_pct`)
  - *(No revenue condition — Phase 0 NSE revenue YoY coverage was 43.2%.)*
- **Group B (NSE):** `status == "OK"` AND NOT Group A.
- **Group C (NSE):** `status != "OK"`.

---

## 5. Primary Metric, Minimum Sample Sizes & Frozen Decision Rule

- **Primary Metric:** Difference in mean R after costs: `Delta_R = mean_R(Group A) - mean_R(Group B)`.
- **Uncertainty Quantification:** Non-parametric **bootstrap 95% confidence interval** (`10,000` resamples, deterministic seed `42`, percentile `[2.5%, 97.5%]`) on `mean_R(Group A) - mean_R(Group B)`.
- **Secondary Reported Metrics (per group & market):** `count`, `mean R after costs`, `median R after costs`, `win rate`, `profit factor`, and per-year breakdown (Phase 1b).
- **Minimum Sample Sizes (prints `"SAMPLE TOO SMALL"` below threshold):**
  - **Phase 1b Historical Event Study (US):** `>= 30` closed events in Group A AND `>= 30` closed events in Group B.
  - **Phase 3 Forward Analysis (per market):** `>= 60` closed signals total AND `>= 20` in Group A AND `>= 20` in Group B (excluding stale and shadow rows by default).
- **Frozen Decision Rule:**
  - **Continue investigating this lane ONLY if the 95% bootstrap CI lower bound on `(mean_R(A) - mean_R(B))` is strictly `> 0.0` at the minimum sample in BOTH:**
    1. **Phase 1b historical event study** (across BOTH cost scenarios), **AND**
    2. **Forward logged data** (at the Phase 3 minimum sample).
  - **Otherwise: CLOSE THIS LANE.** Do not loosen thresholds, switch to surprise % post-hoc, or carve sub-buckets under this pre-registration.

---

## 6. Phase 1b Historical Event Study — Mandatory Caveats (Written Before Running)

1. **Limited History & Single Regime:** Yahoo `earnings_dates` reliably covers ~2–5 years of recent quarters (primarily the 2023–2026 US bull market regime). Results do NOT prove cross-regime durability.
2. **Survivorship Bias:** Events are generated on today's static `config/us_watchlist.txt` (`215` tickers); historically delisted, acquired, or bankrupt names are absent.
3. **Split Adjustments & Restatements:** Yahoo's historical `Reported EPS` and financial statements may reflect retroactive split adjustments or accounting restatements not identical to as-reported tape feeds.
4. **Revenue History Horizon Cap:** Yahoo `quarterly_income_stmt` returns at most 5 non-null quarters of `Operating Revenue`, meaning strict PIT `revenue_yoy_pct` can only be computed for events after the latest quarter's announcement (~1–3 months). Phase 1b therefore reports:
   - **Strict US Group A (`EPS + Accel + Rev`)** on strictly PIT-eligible events (zero lookahead — expected `SAMPLE TOO SMALL`), AND
   - **Primary 3-Year PIT Historical Screen (US EPS-only proxy: `eps_yoy >= 20 AND growth_accelerating` vs rest with valid EPS)** across `2023-01-01` to `2026-11-20`, where exact announcement timestamps exist for every quarter.
5. **Screen Only, Not Proof:** Treat Phase 1b purely as a fast screen to kill a dead hypothesis early; positive Phase 1b results still require independent forward confirmation.

---

## 7. Expected Signal Rate & Estimated Weeks to Forward Minimum Sample

Based on codebase audit (`logs/forward_test_ledger.jsonl` and `fast_trigger/tripwire.py`):
- **1H Close Scanner (`logs/forward_test_ledger.jsonl`, approved Section 2A):**
  - Historical live rate: ~`1–2` non-rejected playable `2A` signals/week per market (most breakouts are filtered as `LATE_CHASE_SHADOW`).
  - Assuming ~`20–30%` Group A share, reaching `>= 20` closed Group A signals and `>= 60` total closed signals on `2A` alone would require **~40–100+ weeks**.
- **Live Tripwire (`data/fast_trigger/tripwire_events.jsonl`, `DAILY_55D` + `1H_VCP`):**
  - Code logs every confirmed pivot cross (including `score < 70` for audit; `1H_VCP` 3m hold + `DAILY_55D` 5m hold, deduped per `(market, session_date, symbol, source_timeframe)`).
  - Observed live session rate (Dec 28–30 EC2 logs): **~4–10 triggers/day on US** (~`20–40`/week total; ~`1–3`/day `DAILY_55D`) and **~2–6 triggers/day on NSE** (~`10–25`/week total).
  - At ~`25–40` closed US tripwire signals/month (~`20–25%` Group A), reaching `>= 60` total and `>= 20` in each of A and B takes roughly **~10–16 weeks** (~`2.5–4` months) on US Tripwire (`~16–24` weeks on NSE Tripwire).
