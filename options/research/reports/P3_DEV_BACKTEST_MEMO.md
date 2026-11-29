# P3.2 US DEV Backtest & Go/No-Go Memo (Not Proof)

> **INDICATIVE DATA LIMITATION: Results include Alpaca indicative quotes, not exchange-grade OPRA/broker quotes. Directional evidence only; cannot exceed PROVISIONAL until confirmed on VERIFIED forward data.**

- **Generated (UTC):** `2026-11-29T15:22:10.799283+00:00`
- **Historical bid/ask option snapshots source:** `NONE (live P2 confirmed Alpaca REST /v1beta1/options/quotes returns HTTP 404 and /snapshots is latest-only; historical bid/ask spreads unavailable offline)`
- **Scope:** Offline DEV feasibility check only. No parameter fitting; no graduation pass/fail.

---

## 1. Realized Earnings-Move Distributions (daily price data)

Computed from locally held daily close prices (`data/research_daily/<TICKER>_1d.pkl`) using exact Section 6.5 BMO/AMC close-to-close definitions. Unknown-timing events are rejected.

| Ticker | Total Events | Usable | Rej (Timing) | Rej (Price) | Median |Move| | Mean |Move| | P25 | P75 | Max |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `AAPL` | 25 | 24 | 0 | 1 | 2.47% | 2.89% | 0.68% | 3.98% | 7.56% |
| `MSFT` | 25 | 24 | 0 | 1 | 3.85% | 4.42% | 2.48% | 6.31% | 15.51% |
| `NVDA` | 25 | 24 | 0 | 1 | 4.59% | 6.17% | 2.29% | 8.31% | 24.37% |
| `AMZN` | 25 | 23 | 1 | 1 | 6.80% | 6.33% | 2.22% | 8.35% | 15.32% |
| `GOOGL` | 25 | 24 | 0 | 1 | 5.41% | 5.54% | 2.80% | 7.56% | 12.64% |
| `META` | 25 | 24 | 0 | 1 | 7.63% | 9.96% | 4.19% | 11.98% | 26.39% |
| `TSLA` | 25 | 23 | 1 | 1 | 8.20% | 7.94% | 3.39% | 11.26% | 21.92% |
| `NFLX` | 25 | 24 | 0 | 1 | 8.44% | 9.43% | 4.64% | 10.80% | 35.12% |
| `AVGO` | 25 | 24 | 0 | 1 | 4.90% | 6.25% | 2.52% | 8.83% | 24.43% |
| `ORCL` | 25 | 24 | 0 | 1 | 7.60% | 8.41% | 2.58% | 11.92% | 35.95% |
| `JPM` | 25 | 24 | 0 | 1 | 1.94% | 2.68% | 1.42% | 3.62% | 7.55% |
| `BAC` | 25 | 23 | 1 | 1 | 2.33% | 2.57% | 0.85% | 4.07% | 6.06% |
| `UNH` | 25 | 24 | 0 | 1 | 3.60% | 4.91% | 1.03% | 6.62% | 22.38% |
| `JNJ` | 25 | 24 | 0 | 1 | 2.04% | 2.19% | 0.83% | 2.82% | 6.19% |
| `PG` | 25 | 24 | 0 | 1 | 2.29% | 2.43% | 1.12% | 3.39% | 6.18% |
| `WMT` | 25 | 24 | 0 | 1 | 4.25% | 4.46% | 1.98% | 6.55% | 11.38% |
| `HD` | 25 | 24 | 0 | 1 | 2.07% | 2.77% | 0.98% | 4.11% | 8.85% |
| `CAT` | 25 | 24 | 0 | 1 | 3.79% | 4.52% | 2.06% | 6.74% | 11.63% |
| `XOM` | 25 | 24 | 0 | 1 | 1.69% | 1.85% | 0.89% | 2.36% | 6.41% |
| `CVX` | 25 | 24 | 0 | 1 | 2.70% | 2.81% | 1.34% | 3.53% | 8.90% |
| `AFRM` | 25 | 23 | 1 | 1 | 11.61% | 14.08% | 4.85% | 21.57% | 34.37% |
| `BBY` | 25 | 23 | 0 | 2 | 5.34% | 6.80% | 2.60% | 10.79% | 15.80% |
| `AVAV` | 25 | 22 | 2 | 1 | 6.60% | 9.13% | 4.40% | 12.84% | 27.94% |
| `ACHR` | 22 | 21 | 0 | 1 | 7.88% | 8.05% | 3.15% | 11.14% | 22.91% |
| `COHR` | 25 | 24 | 0 | 1 | 6.61% | 8.09% | 3.94% | 10.43% | 29.87% |

## 2. H0 Cost Gate Estimate (INDICATIVE data, DEV only, directional)

| Metric | Value |
|---|---|
| Total candidate events | `0` |
| Usable bid/ask option snapshot events | `0` |
| Passing events (<= 6.0% round-trip) | `0` (N/A) |
| Median round-trip cost (% of mid premium) | `N/A` |
| DEV H0 gate status (>= 80% passing) | `INSUFFICIENT_DATA (Alpaca REST /options/quotes returns HTTP 404; /snapshots is latest-only)` |

## 3. Strategy DEV Simulations Across All Four Bid/Ask Scenarios (INDICATIVE data, DEV only, directional)

| Experiment | Hash (8) | Candidates | Usable (%) | Filtered | Control | MID Mean R | P75 Mean R | FULL Mean R (Primary) | STRESS2X Mean R | FULL 90% Boot LB | Rejection Rate | DEV Qualification |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| `H1a-US-v1` | `b24a3202` | 0 | 0 (0.0%) | 0 | 0 | N/A | N/A | N/A | N/A | N/A | 0.0% | `INSUFFICIENT_DATA` |
| `H1b-US-v1` | `71bc7d1d` | 0 | 0 (0.0%) | 0 | 0 | N/A | N/A | N/A | N/A | N/A | 0.0% | `INSUFFICIENT_DATA` |
| `H2-US-v1` | `9f4ae536` | 0 | 0 (0.0%) | 0 | 0 | N/A | N/A | N/A | N/A | N/A | 0.0% | `INSUFFICIENT_DATA` |

## 3B. 2024–2026 Alpaca Historical Option Bars Diagnostic (HISTORICAL BARS ONLY (NO BID/ASK) — INDICATIVE data, DEV only, directional)

> **NO BID/ASK SPREADS OBSERVED:** Live P2 proved Alpaca REST has no historical option quotes (`/v1beta1/options/quotes` → HTTP 404) and `/snapshots` is latest-only. The table below uses real 5-minute historical option **trade bars** (`HTTP 200` since Feb 2024) as a MID-proxy diagnostic only, plus synthetic round-trip spread haircut stress bands (3%, 6% H0 limit, 12% 2x H0). **Cannot qualify any hypothesis (`H0` & `FULL` remain `INSUFFICIENT_DATA` until P4 live snapshots).** H2 is omitted here because historical bars contain no `IV30` (Rule R6 rejects missing IV).

| Experiment | Hash (8) | 2024+ Events | Usable Bars (%) | Filtered (<=0.8x) | Control | Med Implied Move | Med Imp/Real Ratio | Bars-Only Filtered Mean R (0% Spread) | Bars-Only 90% Boot LB | Bars-Only Control Mean R | Stress @ 3% Spread | Stress @ 6% Spread (H0 Cap) | Stress @ 12% Spread (2x H0) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `H1a-US-v1` | `b24a3202` | 285 | 248 (87.0%) | 4 | 248 | 7.51% | 1.68x | +23.89% | +0.28% | +0.69% | +20.23% | +16.68% | +9.87% |
| `H1b-US-v1` | `71bc7d1d` | 285 | 203 (71.2%) | 3 | 203 | 8.12% | 1.81x | +1.93% | -7.35% | +1.35% | -1.08% | -4.01% | -9.61% |

---

## 4. Written Go / No-Go Memo (Not Proof)

- **Current DEV Verdict:** `CAUTION / DESIGN FLAG BEFORE P4: SAMPLE STARVATION ON FROZEN <=0.80x FILTER (H1a fired 4/248 = 1.6%; n too small to support go/no-go; limit any P4 work to H0 spread & ATM-IV check first)`.
- **Critical DEV Sample-Size Finding (Do NOT Tune Blindly):** Across 2024–2026, median `>=5 DTE` straddle price / spot (`~7.5%`) is **`~1.68x–1.81x`** the 1-day median realized earnings move because a `>=5 DTE` straddle prices 5–12 days of post-event time value in addition to the overnight jump. Consequently, the frozen `<= 0.80x` filter fired on **<2% of events** (`H1a: 4/248`, `H1b: 3/203`) — far too few to reach `min_filtered_events = 100` in 2 earnings seasons unless the universe is ~3,000+ optionable names or a new pre-registered experiment version (`v2`) adjusts the definition before signing. Meanwhile unfiltered H1a control (`n=248`) averaged only `+0.69%` at 0% spread (negative after realistic spreads), and H1b (`n=3` filtered) was `-4.01%` at 6% spread.
- **Structural P2 Data Finding:** Live P2 confirmed Alpaca paper keys authenticate on `data.alpaca.markets` (`HTTP 200`), historical `bars`/`trades` go back to Feb 2024 (`HTTP 200`), **but** `/v1beta1/options/quotes` returns `HTTP 404` and `/snapshots` is latest-only. Therefore, `H0` spreads and `FULL` ask/bid fills **cannot** be measured offline on Alpaca — they remain `INSUFFICIENT_DATA` until live REST snapshot capture.
- **What 2024–2026 Historical Option Bars Show (Section 3B):** Real 5-minute option bar coverage, implied-vs-realized ratios, and trade-price-only returns (with 3%/6%/12% synthetic spread haircuts) are reported above across all 25 benchmark tickers (20 mega-caps + 5 non-mega-caps) with zero parameter tuning and zero look-ahead.
- **Open P2 Items Required Before Any Full P4 Shadow Run:**
  1. Re-run Dim 5 on an **ATM ~30 DTE contract during regular US market hours** to verify whether `indicative` populates `iv` and `greeks` (Sunday unsorted `limit=20` returned `iv=0, greeks=0` on deep-OTM 1DTE contracts; H2/H3 are blocked if ATM `iv`/`greeks` stay `None`).
  2. Complete P2 Section 9 (**10 real broker quotes** vs Alpaca indicative quotes during market hours) to quantify indicative spread bias.
  3. User explicit `"I sign"` confirmation to stamp `options/registry/SIGNATURE.json` before any FORWARD observation begins.
- **Hard reminder:** Historical option bars have NO bid/ask spreads, and indicative data is directional only. DEV is NEVER proof; qualification requires passing H0 and passing FORWARD holdout on `VERIFIED` data.

---

## Addendum A (P2.1 Pre-P4 Review Clarifications)

*Appended without modifying the original DEV memo above:*

1. **Horizon mismatch (pre-registration definition flaw, not a market finding):** The `4/248` (`H1a`) and `3/203` (`H1b`) fire rates are caused by a horizon mismatch in the frozen v1 implied-move definition — comparing a `5+ DTE` straddle price (which embeds multiple days of post-event time value) against a 1-day realized earnings move. This is a pre-registration definition flaw, not evidence about market pricing.
2. **Small-sample filtered rows are not interpretable:** The Section 3B filtered rows (`n=4` for `H1a`, `n=3` for `H1b`) have `n < 30` and are therefore `n<30, not interpretable`. Future report runs enforce this display guard automatically in `stats.py` and `backtest_us.py`.
3. **Unfiltered control limitations (`n>30`):** The only rows with `n >= 30` — the unfiltered controls (`n=248` for `H1a`, `n=203` for `H1b`) — use 5-minute **trade-bar** prices (last trade per 5-min bar, not mid; biased toward contracts that actually traded in the entry bar) and show **no edge** once any realistic spread is subtracted (`+0.69%` / `+1.35%` at 0% spread).
4. **DEV universe bias:** The 25-name DEV universe is hand-picked and hindsight-biased; forward qualification requires a pre-frozen, non-cherry-picked universe.
