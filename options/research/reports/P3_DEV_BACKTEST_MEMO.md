# P3.2 US DEV Backtest & Go/No-Go Memo (Not Proof)

> **INDICATIVE DATA LIMITATION: Results include Alpaca indicative quotes, not exchange-grade OPRA/broker quotes. Directional evidence only; cannot exceed PROVISIONAL until confirmed on VERIFIED forward data.**

- **Generated (UTC):** `2026-11-28T18:25:32.379432+00:00`
- **Historical option snapshots source:** `NONE (no local 2024+ option snapshots cached yet; OPTIONS_ALPACA_* keys unset)`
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

## 2. H0 Cost Gate Estimate (INDICATIVE data, DEV only, directional)

| Metric | Value |
|---|---|
| Total candidate events | `0` |
| Usable option snapshot events | `0` |
| Passing events (<= 6.0% round-trip) | `0` (N/A) |
| Median round-trip cost (% of mid premium) | `N/A` |
| DEV H0 gate status (>= 80% passing) | `INSUFFICIENT_OPTION_SNAPSHOT_DATA` |

## 3. Strategy DEV Simulations Across All Four Scenarios (INDICATIVE data, DEV only, directional)

| Experiment | Hash (8) | Candidates | Usable (%) | Filtered | Control | MID Mean R | P75 Mean R | FULL Mean R (Primary) | STRESS2X Mean R | FULL 90% Boot LB | Rejection Rate | DEV Qualification |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| `H1a-US-v1` | `b24a3202` | 0 | 0 (0.0%) | 0 | 0 | N/A | N/A | N/A | N/A | N/A | 0.0% | `INSUFFICIENT_DATA` |
| `H1b-US-v1` | `71bc7d1d` | 0 | 0 (0.0%) | 0 | 0 | N/A | N/A | N/A | N/A | N/A | 0.0% | `INSUFFICIENT_DATA` |
| `H2-US-v1` | `9f4ae536` | 0 | 0 (0.0%) | 0 | 0 | N/A | N/A | N/A | N/A | N/A | 0.0% | `INSUFFICIENT_DATA` |

---

## 4. Written Go / No-Go Memo (Not Proof)

- **Current DEV Verdict:** `CONDITIONAL GO TO P4 SHADOW OBSERVATION (OPTION SNAPSHOT HISTORY PENDING)`.
- **What IS verified locally:** Realized earnings-move distributions across the 20-name US benchmark universe show clean, repeatable event moves (e.g. 2%–9%+ median single-event absolute moves depending on sector) computed strictly from local daily OHLCV with zero look-ahead.
- **What is NOT yet empirically tested:** No 2024+ Alpaca historical option chain snapshots are cached locally yet because `OPTIONS_ALPACA_KEY_ID`/`OPTIONS_ALPACA_SECRET` are unset in `.env`. Per Rule R6, zero option prices were fabricated.
- **Recommended Next Step:**
  1. Proceed to **P4 (US Shadow Logger)** to capture live REST snapshots (H0 40-name spread sample 5x/day + H1a entry/exit + H2 daily 30-day ATM) into the write-once SQLite ledger once paper keys are configured; OR
  2. Supply Alpaca paper keys / historical option snapshot JSON and re-run `venv/bin/python -m options.research.backtest_us --snapshots <file.json> --write` to populate Section 2 & 3 empirically before P4.
- **Hard reminder:** Even if DEV H1a/H1b/H2 looks positive on indicative snapshots, DEV is NEVER proof. Qualification requires passing H0 and passing FORWARD holdout on VERIFIED data.
