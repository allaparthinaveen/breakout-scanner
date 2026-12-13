# Validation of the `$5–$10` Remaining Price Movement Objective (`REMAINING_MOVE_VALIDATION.md`)

- **Audited Module:** [`breakout_scanner/overnight_intelligence/remaining_move.py`](file:///Users/naveenallaparthi/github/breakout-scanner/breakout_scanner/overnight_intelligence/remaining_move.py) + [`technical_context.py`](file:///Users/naveenallaparthi/github/breakout-scanner/breakout_scanner/overnight_intelligence/technical_context.py) + [`replay_backtest.py`](file:///Users/naveenallaparthi/github/breakout-scanner/breakout_scanner/overnight_intelligence/replay_backtest.py)
- **Method:** Code-level mathematical audit + exact 15-symbol 3-year (`730d`) per-trade & per-price-tier replay decomposition + full 215-stock live snapshot audit.

---

## 1. Root-Cause Explanation: Why Combined `$5` & `$10` Hit Rates Appeared Lower Than Existing Scanner

In Phase-1 [`BACKTEST_COMPARISON.md`](file:///Users/naveenallaparthi/github/breakout-scanner/docs/overnight_intelligence/BACKTEST_COMPARISON.md), `combined_scanner` reported `$5` hit rate `30.00%` (vs `38.33%` existing) and `$10` hit rate `13.53%` (vs `21.67%` existing). Forensic per-trade decomposition revealed **three distinct causes**:

### Cause 1 — Critical Backtest Direction-Mismatch Bug (`~10 pp` Artificial Drag)
- **Evidence:** [`replay_backtest.py:338, 375, 399`](file:///Users/naveenallaparthi/github/breakout-scanner/breakout_scanner/overnight_intelligence/replay_backtest.py#L338-L405) evaluated `evaluate_remaining_movement()` using `tech.direction` (which was **`-1` SHORT** on downtrend setups), producing a short stop-loss **ABOVE** `entry_price`, and then hardcoded `direction = 1` (**LONG**) when simulating the trade.
- **Effect on `$5`/`$10` Hit Rate:** **`43 / 170` (`25.29%`)** of `combined_scanner` trades exited immediately on Day 0 at [`replay_backtest.py:136`](file:///Users/naveenallaparthi/github/breakout-scanner/breakout_scanner/overnight_intelligence/replay_backtest.py#L136-L140) (`l_px <= stop_loss` where `stop_loss > entry_price`), **before** line `141` (`if h_px - fill_entry >= 5.0`) could ever be evaluated — contributing **`0 / 43` (`0.0%`)** `$5` and `$10` hits!
- **True Valid-Only Result (Excluding the 43 Phantom Trades):**
  - `combined_scanner` valid-only (`N=127`) `$5` hit rate = **`40.16%`** — actually **`+1.83 pp` HIGHER** than `existing_scanner_alone` (`38.33%`, `N=60`)!
  - `combined_scanner` valid-only (`N=127`) `$10` hit rate = **`18.11%`** (still `-3.56 pp` below existing's `21.67%`, explained by Causes 2 & 3 below).

### Cause 2 — Unfiltered `<$100` Low-ATR Stocks Diluting Dollar Hit Rates
- **Evidence:** `config/overnight_intelligence.yaml:21` sets `hard_reject_below_dollar_target: false`. In the 15-stock universe, three low-priced banks/tech names (`BAC $46.12`, `CSCO $63.56`, `WFC $75.91`) have median 5-day ATR envelopes of only **`$2.04–$3.86`**, meaning `$5` requires **`1.30x–2.45x`** a full 5-day move and `$10` requires **`2.59x–4.90x`**.
- **Valid-Only Price-Tier Breakdown (Exact 3-Year Replay):**

| Price Tier | Mode | Valid N | Win Rate | R-PF | Expectancy (R) | `$5` Hit Rate | `$10` Hit Rate | False BO (`≤2d`) | Avg Stop % |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **`<$100`** (`BAC, CSCO, WFC`) | Existing Alone | `18` | `55.56%` | `1.539` | `+0.193R` | **`5.56%`** | **`0.00%`** | `16.67%` | `2.72%` |
| **`<$100`** (`BAC, CSCO, WFC`) | Combined Valid | `39` | `56.41%` | `1.720` | `+0.290R` | **`5.13%`** | **`0.00%`** | `17.95%` | `2.36%` |
| **`$100–$200`** (`MS, NVDA, ORCL, QCOM, AMD`) | Existing Alone | `17` | `58.82%` | `2.004` | `+0.269R` | **`35.29%`** | **`17.65%`** | `5.88%` | `3.54%` |
| **`$100–$200`** (`MS, NVDA, ORCL, QCOM, AMD`) | Combined Valid | `32` | `56.25%` | `1.621` | `+0.261R` | **`46.88%`** | **`12.50%`** | `25.00%` | `2.76%` |
| **`>$200`** (`AAPL, IBM, AVGO, CRM, JPM, MSFT, GS`) | Existing Alone | `25` | `44.00%` | `0.853` | `-0.060R` | **`64.00%`** | **`40.00%`** | `24.00%` | `3.44%` |
| **`>$200`** (`AAPL, IBM, AVGO, CRM, JPM, MSFT, GS`) | Combined Valid | `56` | `42.86%` | `0.918` | `-0.045R` | **`60.71%`** | **`33.93%`** | `23.21%` | `2.46%` |

- In `combined_scanner`, `<$100` stocks accounted for **`30.7%`** (`39/127`) of valid trades and hit `$5` only **`5.13%`** of the time (`$10`: **`0.00%`**). Similarly, in the full 215-stock live dry run, `NVO` (`$40.92`, `$2.17` remaining, `$5=Unavailable`) ranked **#1 overall** (`score=52.0`) ahead of `$357` `DPZ` and `$429` `V` because dollar-target unavailability is only a scoring bonus rather than a gate.

### Cause 3 — Tighter Stop-Loss & Earlier Target Exit (`$10` Truncation)
- [`remaining_move.py:129-132`](file:///Users/naveenallaparthi/github/breakout-scanner/breakout_scanner/overnight_intelligence/remaining_move.py#L129-L132) sets stop-loss to `min(max(support*0.9975, entry - 1.25*daily_atr), entry*0.9925)` — taking the **TIGHTER** of structure or `1.25× ATR` (`AvgStop = 2.51%` vs existing scanner's `3.25%`).
- On `$100–$200` stocks, this tighter stop raised `≤2d` stop-outs from `5.88%` to `25.00%`, cutting `$10` hits (`12.50%` vs `17.65%`) even though `$5` hits rose (`46.88%` vs `35.29%`). On `>$200` stocks (`AvgStop = 2.46%` vs `3.44%`), earlier stop-outs and closer `target_2` exits (`34/127` = `26.8%` `TARGET_HIT` vs `5/60` = `8.3%` in existing) closed winning trades before reaching `$10`.

---

## 2. Six-Point Audit of `remaining_move.py` Mechanics

### 2.1 Are `$5 / $7.50 / $10` Targets Realistic for Each Stock's ATR?
- **Table of Median 15-Stock ATR(14) & 5-Day Envelopes (`ATR × √5`):**

| Symbol | Median Price | Median ATR(14) | ATR % | 5-Day Envelope (`ATR×√5`) | `$5` Multiple | `$10` Multiple | Realistic `$5–$10` Candidate? |
|---|---:|---:|---:|---:|---:|---:|---|
| `BAC` | `$46.12` | `$0.91` | `1.98%` | `$2.04` | `2.45x` | `4.90x` | **No** (structurally unrealistic) |
| `CSCO` | `$63.56` | `$1.16` | `1.83%` | `$2.60` | `1.92x` | `3.85x` | **No** |
| `WFC` | `$75.91` | `$1.73` | `2.27%` | `$3.86` | `1.30x` | `2.59x` | **No** |
| `MS` | `$133.32` | `$2.96` | `2.22%` | `$6.63` | `0.75x` | `1.51x` | `$5` realistic; `$10` stretched |
| `NVDA` | `$141.93` | `$5.42` | `3.82%` | `$12.11` | `0.41x` | `0.83x` | **Yes (`$5–$10`)** |
| `ORCL` | `$155.90` | `$6.50` | `4.17%` | `$14.54` | `0.34x` | `0.69x` | **Yes (`$5–$10`)** |
| `QCOM` | `$163.64` | `$4.74` | `2.89%` | `$10.59` | `0.47x` | `0.94x` | **Yes (`$5–$10`)** |
| `AMD` | `$165.42` | `$6.97` | `4.21%` | `$15.58` | `0.32x` | `0.64x` | **Yes (`$5–$10`)** |
| `AAPL` | `$230.52` | `$4.99` | `2.16%` | `$11.15` | `0.45x` | `0.90x` | **Yes (`$5–$10`)** |
| `IBM` | `$233.67` | `$5.61` | `2.40%` | `$12.55` | `0.40x` | `0.80x` | **Yes (`$5–$10`)** |
| `AVGO` | `$235.69` | `$9.44` | `4.01%` | `$21.11` | `0.24x` | `0.47x` | **Yes (`$5–$10`)** |
| `CRM` | `$256.76` | `$7.34` | `2.86%` | `$16.40` | `0.30x` | `0.61x` | **Yes (`$5–$10`)** |
| `JPM` | `$265.84` | `$5.22` | `1.96%` | `$11.67` | `0.43x` | `0.86x` | **Yes (`$5–$10`)** |
| `MSFT` | `$424.37` | `$8.30` | `1.95%` | `$18.55` | `0.27x` | `0.54x` | **Yes (`$5–$10`)** |
| `GS` | `$624.33` | `$14.70` | `2.35%` | `$32.86` | `0.15x` | `0.30x` | **Yes (`$5–$10`)** (note: `$5` is only `0.8%` noise on `$624`!) |

- **Assessment:** `remaining_move.py:241-248` properly checks `within_remaining`, `within_atr (<=2.5x)`, `realistic_pct (<=22%)`, and `not blocked_res` — it **correctly** marks `$5/$7.50/$10` as `Unavailable` on `BAC`/`CSCO`/`WFC`/`NVO`. However, `max_atr_multiple_5d = 2.5` is slightly loose (a `2.0x` 5-day ATR move is already a ~2-sigma tail event; `within_remaining` currently does the real work by capping at `1.0x expected_5d`).

### 2.2 Is Remaining Movement Too Conservative or Too Aggressive?
- **Envelope formula ([`remaining_move.py:112-114`](file:///Users/naveenallaparthi/github/breakout-scanner/breakout_scanner/overnight_intelligence/remaining_move.py#L112-L114)):**
  `expected_5d = 0.70 * (ATR14 * √5) + 0.30 * max(ATR14 * √5, p75_5d_range)`.
  - **Finding:** **Slightly aggressive on the upper bound** because `roll_5d = High.rolling(5).max() - Low.rolling(5).min()` measures **total 5-day high-to-low peak-to-trough range**, NOT directional close-to-high expansion from an entry point (where entry is often already near the top of a breakout range!).
- **Resistance capping ([`remaining_move.py:166-168`](file:///Users/naveenallaparthi/github/breakout-scanner/breakout_scanner/overnight_intelligence/remaining_move.py#L166-L168)):**
  `remaining_upside = min(envelope_left, dist_next_res * 1.15)` — **severely conservative in practice** whenever a tiny 3-bar pivot sits just `0.5%` above the breakout trigger! In our 215-stock live dry run, **`153 / 215` (`71.2%`)** of stocks were rejected by `INSUFFICIENT_REMAINING_RR (< 1.50x)` largely because `compute_next_resistance()` found minor 3-bar swing noise right above `trigger`!

### 2.3 Is Overhead Resistance Correctly Identified?
- **File & Lines:** [`technical_context.py:73-94`](file:///Users/naveenallaparthi/github/breakout-scanner/breakout_scanner/overnight_intelligence/technical_context.py#L73-L94)
- **Defect Found:** `compute_next_resistance()` uses a **3-bar local maximum** (`arr[i] >= arr[i-1] and arr[i] >= arr[i+1]`) over 120 daily bars with only a `+0.5%` buffer above `reference_price`, then picks `min(pivots)` (the single closest minor wick high!).
  - A 3-bar daily pivot is **micro-noise**, not institutional overhead resistance (which requires at least a 5-to-11-bar fractal swing high, volume shelf, or prior base top). Taking `min(pivots)` guarantees almost any stock below its 52-week high hits a trivial 3-bar wick `+0.6%` to `+1.5%` overhead, collapsing `remaining_upside` and triggering false `INSUFFICIENT_REMAINING_RR` rejections (`153 / 215` stocks in the live dry run!).
  - Also note `remaining_move.py:168` writes `max(dist_next_res * 1.15, dist_next_res)` — redundant because `dist_next_res > 0` already guarantees `1.15 * x > x`.

### 2.4 Are Overnight Moves Being Double-Counted — Or Miscomputed?
- **Double-counting check:** `already_moved = max(0, (realistic_entry - prev_close) * direction)` ([`remaining_move.py:148-151`](file:///Users/naveenallaparthi/github/breakout-scanner/breakout_scanner/overnight_intelligence/remaining_move.py#L148-L151)). When `quote.effective_price` is live, it measures the single delta from `prev_close` to `effective_price`, so it does **NOT** double-count overnight + pre-market separately.
- **HOWEVER, TWO REAL DEFECTS WERE DISCOVERED HERE:**
  1. **Missing-Quote Fallback Fabrication Bug ([`remaining_move.py:78, 150`](file:///Users/naveenallaparthi/github/breakout-scanner/breakout_scanner/overnight_intelligence/remaining_move.py#L78-L151)):** When `quote.effective_price is None` (`UNAVAILABLE`), line `78` silently substitutes `realistic_entry = technical.breakout_trigger`, and line `150` then computes `already_moved = breakout_trigger - prev_close`! During our first dry run before `.env` loaded, this caused **100 / 215 stocks** (e.g., `AAPL`: `$325.33 - $312.01 = $13.32`) to be falsely flagged **`LATE_CHASE / MOVE_EXHAUSTED: 80.1% of expected 5-day move already consumed overnight/pre-market`** when **zero** overnight quote existed!
  2. **Opposite-Direction Gap Blind Spot ([`remaining_move.py:150-151`](file:///Users/naveenallaparthi/github/breakout-scanner/breakout_scanner/overnight_intelligence/remaining_move.py#L150-L151)):** On `APD` in the live 215-stock run (`direction=-1` short setup, `gap=+7.14%` UP against the short), `directional_delta` was negative → `already_moved = $0.00` → classified as **`EARLY`** with `2.74x` R:R despite ripping `+7.14%` against the thesis!
  3. **Multi-Day Pre-Breakout Run Ignored:** If a stock already rallied `+10%` over the prior 3 regular sessions (`T-3 → T-1`) before gapping `+1%` overnight, `already_moved` only counts the `+1%` overnight gap (under-counting multi-day exhaustion).

### 2.5 Does Late-Chase Rejection Work Correctly?
- **Verified Working Cases:** On live valid quotes in the right direction, `move_consumed >= 0.60` cleanly emits `MoveStatus.EXHAUSTED`, `is_late_chase = True`, `PreTriggerAlertState.LATE_CHASE`, and hard-rejects (`7 / 215` stocks in the live run; `0.00%` late-entry frequency in `combined_scanner` replay vs `5.00%` in existing).
- **Verified Broken Cases:**
  1. Fails when `eff_px is None` (mistaking `trigger - prev_close` for an overnight gap).
  2. Fails when a large gap moves **against** `direction` (`APD +7.14%`).
  3. **`LATE` (`42%–59.9%` consumed) only penalizes score unless `rr < 1.50`**, though `pre_trigger_engine.py:214` converts `is_late_chase` into `LATE_CHASE / REJECTED` — creating a subtle inconsistency where `ranking.py` doesn't add a rejection reason for `42%–59.9%`, while `pre_trigger_engine.py` rejects it anyway.

### 2.6 Is the Holding Period Genuinely 2–5 Trading Days?
- **Verified:**
  - `replay_backtest.py:93` enforces `max_hold_days = 5` (`TIME_EXIT_5D`).
  - Valid-only `combined_scanner` average holding period = **`3.53 trading days`** (vs `4.08 days` for `existing_scanner_alone` and `3.26 days` for `new_intelligence_alone`).
  - However, **`28 / 127` (`22.05%`)** of valid `combined_scanner` trades stopped out within `≤2` trading days (`15` on Day ≤1, `13` on Day 2) due to the tighter `1.25× ATR` stop + Day-0 intrabar stop evaluation without `09:46 ET` open confirmation.
