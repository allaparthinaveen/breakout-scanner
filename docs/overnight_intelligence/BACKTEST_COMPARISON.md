# Historical Replay & Backtest Comparison (`BACKTEST_COMPARISON.md`)

> **Correction Notice (Phase-2 Forensic Audit Fix Applied):** The original Phase-1 table was invalidated by a direction-mismatch bug in `replay_backtest.py` (where short stops on downtrend setups produced `43` phantom Day-0 `STOP_LOSS` wins in `combined_scanner` and `87` in `new_intelligence_alone`) and dollar-weighted Profit Factor distortion. That bug has now been fixed (`tech.direction == 1`, defensive `stop_loss >= fill_entry` invariant in `_simulate_swing_trade()`, and R-normalized 1%-risk Profit Factor). The table below reports the **corrected, zero-phantom-trade, valid-only 3-year results**.

- **Engine:** [`breakout_scanner/overnight_intelligence/replay_backtest.py`](file:///Users/naveenallaparthi/github/breakout-scanner/breakout_scanner/overnight_intelligence/replay_backtest.py) (`run_point_in_time_replay`)
- **Dataset:** Real local 730-day cached US equity OHLCV (`backtest/cache/*_730d_1h.pkl`, resampled to daily bars)
- **Universe (15 US Equities):** `AAPL, AMD, AVGO, BAC, CRM, CSCO, GS, IBM, JPM, MS, MSFT, NVDA, ORCL, QCOM, WFC`
- **Date Range:** `2023-11-21` → `2026-10-20` (`730` trading days; `55`-bar warmup → `669` rolling point-in-time evaluation days per symbol = `10,035` symbol-day decisions)
- **Execution Model:** Strictly point-in-time (`hist = df[max(0, i-120):i]` strictly `<= t-1`); long-only parity with `us_production.yaml`; entry at day `t` `Open` + `8 bps` spread/slippage + `MarketFrictionEngine` statutory US fees; conservative intrabar stop-first ordering; `5`-trading-day max hold (`TIME_EXIT_5D`).

---

## 1. Three-Mode Valid-Only Performance Comparison (Zero Phantom Trades, R-Normalized PF)

| Metric | Existing Scanner Alone | New Intelligence Alone | **Combined Scanner** | Combined vs. Existing |
|---|---:|---:|---:|---:|
| **Total Valid Trades (`phantom = 0`)** | `60` | `239` | **`127`** | `+67` |
| **Win Rate** | **`51.67%`** | `44.35%` | `50.39%` | `-1.28 pp` |
| **Profit Factor (R-Normalized, 1% risk/trade)** | **`1.310`** | `1.024` | `1.289` | `-0.021` |
| **Expectancy (R)** | `+0.109R` | `+0.012R` | **`+0.135R`** | `+0.026R` (noise) |
| **Avg Profit / Share** | `+$5.936` | `+$8.272` | `+$6.390` | `+$0.454` |
| **Avg Loss / Share** | `-$8.169` | `-$7.239` | **`-$6.676`** | `+$1.493` smaller loss |
| **Max Drawdown (1% risk/trade)** | `6.92%` | `13.12%` | **`5.85%`** | `-1.07 pp` |
| **$5 Target Hit Rate (All Prices)** | `38.33%` | `45.19%` | **`40.16%`** | `+1.83 pp` |
| **$10 Target Hit Rate (All Prices)** | **`21.67%`** | `22.18%` | `18.11%` | `-3.56 pp` |
| **Avg Holding Period** | `4.08 days` | `3.26 days` | **`3.53 days`** | `-0.55 days` |
| **False Breakout Freq (`≤2d` stop)** | **`16.67%`** | `27.20%` | `22.05%` | `+5.38 pp` |

### Price-Tier `$5 / $10` Hit-Rate Breakdown (`Combined Scanner` Valid-Only, `N=127`)

| Price Tier | Symbols | N | Win Rate | R-PF | Expectancy (R) | `$5` Hit Rate | `$10` Hit Rate |
|---|---|---:|---:|---:|---:|---:|---:|
| **`<$100`** | `BAC, CSCO, WFC` | `39` | `56.41%` | `1.720` | `+0.290R` | `5.13%` | `0.00%` |
| **`$100–$200`** | `MS, NVDA, ORCL, QCOM, AMD` | `32` | `56.25%` | `1.621` | `+0.261R` | **`46.88%`** | `12.50%` |
| **`>$200`** | `AAPL, IBM, AVGO, CRM, JPM, MSFT, GS` | `56` | `42.86%` | `0.918` | `-0.045R` | **`60.71%`** | **`33.93%`** |

---

## 2. Objective Assessment (Do Not Overclaim)

1. **`new_intelligence_alone` Has No Standalone Edge (`+0.012R`, `1.024` R-PF):** Confirms gap/momentum alone must never generate trades without existing VCP/Breakout structure.
2. **Historical Overnight Alpha Is NOT Yet Proven:** Valid `combined_scanner` (`+0.135R`, `1.289` R-PF, `5.85%` MaxDD) is roughly comparable to `existing_scanner_alone` (`+0.109R`, `1.310` R-PF, `6.92%` MaxDD) on daily bars without historical pre-market L1 quotes, without historical news archives, and without 5-minute `09:46 ET` open confirmation.
3. **Mandatory Next Step:** Real forward validation via the 20–30 US session shadow paper-trading framework ([`PAPER_TRADING_FRAMEWORK.md`](file:///Users/naveenallaparthi/github/breakout-scanner/docs/overnight_intelligence/validation/PAPER_TRADING_FRAMEWORK.md)) is required to measure actual pre-market lead time, live spread friction, news catalyst value, and `09:46 ET` open confirmation edge before any production cutover.
