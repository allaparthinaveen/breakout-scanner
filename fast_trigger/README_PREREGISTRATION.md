# Pre-Registration Protocol: Fast-Trigger Shadow Experiment (Workstream B)

> **IMMUTABILITY RULE:** This pre-registration was written **before data collection began** (`2026-12-14`) and **MUST NOT be edited** during the data-collection window. No thresholds, filter gates, cost assumptions, or variant definitions may be modified until the minimum sample size is reached.

---

## 1. Research Hypothesis

Does entering confirmed US VCP breakouts earlier than the existing 1-hour candle close (`T0`) — via closed 15-minute (`T1`), closed 5-minute (`T2`), or 5-minute intrabar `pivot + 0.1 × ATR` breach (`T3`) — produce a statistically reliable improvement in **net R-multiple after realistic execution costs**?

- **Scope:** Strictly US equities (`config/us_watchlist.txt` setups armed in `CONTRACTION` or within `1.0 × ATR` below `pivot`).
- **Execution Mode:** Strictly **shadow / log-only** (`FAST_TRIGGER_ENABLED=false` by default). Zero Telegram alerts, zero gating, zero orders, zero modification to production `BreakoutEngine`, `SessionScheduler`, or `ActionableSlate`.

---

## 2. Locked Variant Definitions (First Fire Per Symbol Per Breakout, Deduped)

| Variant | Trigger Rule (Closed Bars Only — Forming Candle Dropped) | Entry Price Definition |
|---|---|---|
| **`T0` (Baseline)** | Existing 1H closed bar `Close > pivot` | 1H bar `Close` |
| **`T1`** | 15m closed bar `Close > pivot` | 15m bar `Close` |
| **`T2`** | 5m closed bar `Close > pivot` | 5m bar `Close` |
| **`T3`** | Closed 5m bar `High >= pivot + 0.1 × ATR` *(Option-1 closed-bar definition: zero forming-candle lookahead; evaluated on closed 5m bars)* | `max(Open, pivot + 0.1 × ATR)` |

All variants share the **exact same `structural_stop`** computed by the existing 1H scanner so R-multiples are 1:1 comparable across `T0`, `T1`, `T2`, and `T3`.

---

## 3. Primary Metric, Cost Model & Decision Rule (Frozen)

- **Primary Metric:** **Mean R-multiple at regular session close after `0.10%` (10 bps) round-trip cost**, **strictly paired** across all variants (`T0, T1, T2, T3`) on the exact same breakouts (`breakout_key`).
- **Secondary Metric (Logged):** Net R at `+3`, `+6`, `+12` (5m) bars and session close under both `0.05%` and `0.10%` round-trip cost scenarios, plus `MAE`, `MFE`, and 4-bar fakeout rate (`Close < pivot` within 4 closed bars).
- **Minimum Sample Size:** Decision is permitted **ONLY after at least `60` paired breakouts** where **all four variants (`T0, T1, T2, T3`)** have been observed and evaluated.
- **No Mid-Experiment Peeking / Tuning:** Zero changes to arming distance (`1.0 ATR`), `T3` buffer (`0.1 ATR`), cost scenarios (`0.05% / 0.10%`), or B4 log-only filters during collection.
- **Keep / Kill Criterion:**
  - **KEEP** a variant `Ti ∈ {T1, T2, T3}` **ONLY IF** on the `N >= 60` paired sample:
    1. `mean(R_Ti − R_T0) >= +0.15R` (under `0.10%` round-trip cost), **AND**
    2. The non-parametric **bootstrap 95% confidence interval** (`2,000` resamples) for `mean(R_Ti − R_T0)` has **lower bound strictly `> 0.0`**.
  - **ELSE:** **CLOSE THIS LANE** permanently and keep the 1H closed-bar trigger (`T0`).

---

## 4. Expected Breakout Rate & Timeline

- **Observed US 1H VCP Breakout Cadence:** Typically **`3–6` qualifying US VCP breakouts per trading week** across the 215-stock watchlist (lower in choppy/risk-off regimes, higher in bull expansion).
- **Expected Time to Reach `N = 60` Paired Breakouts:** **`10 to 20 trading weeks` (~2.5 to 5 calendar months)**.
- **Data Provider Operational Safety (Option 1):** Primary 5m/15m polling uses **Alpaca `feed=iex` (`200 req/min`, `sort=desc`)** with Yahoo Finance fallback only when Alpaca is unconfigured, strictly paused during the hourly scan window (`scan_start → scan_end + 60s`), with an automatic kill switch if hourly scan duration exceeds `120s` or `429` count exceeds `3`.
