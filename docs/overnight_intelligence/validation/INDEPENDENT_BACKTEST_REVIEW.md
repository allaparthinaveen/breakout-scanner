# Independent Backtest & Replay Forensic Review (`INDEPENDENT_BACKTEST_REVIEW.md`)

- **Audited Engine:** [`breakout_scanner/overnight_intelligence/replay_backtest.py`](file:///Users/naveenallaparthi/github/breakout-scanner/breakout_scanner/overnight_intelligence/replay_backtest.py)
- **Audited Claims:** [`docs/overnight_intelligence/BACKTEST_COMPARISON.md`](file:///Users/naveenallaparthi/github/breakout-scanner/docs/overnight_intelligence/BACKTEST_COMPARISON.md)
- **Audit Verdict on Phase-1 Reported Backtest Results:** **INVALIDATED.** A verified critical simulation bug created **43 phantom Day-0 winning trades (`25.29%`)** in `combined_scanner` and **87 phantom Day-0 winning trades (`26.69%`)** in `new_intelligence_alone`. **Historical overnight intelligence alpha has NOT been proven.**

---

## 1. Critical Simulation Bug Discovery: The Phantom Day-0 `STOP_LOSS` Win Bug

### Forensic Proof
In `BACKTEST_COMPARISON.md`, `combined_scanner` simultaneously reported **`62.94%` Win Rate** and **`41.76%` False Breakout Frequency (`≤2d` stop-out)**. Since `62.94% + 41.76% = 104.70% > 100%`, a mathematical impossibility existed where `STOP_LOSS` exits were being counted as **profitable wins**.

Line-by-line inspection of [`replay_backtest.py:337-405`](file:///Users/naveenallaparthi/github/breakout-scanner/breakout_scanner/overnight_intelligence/replay_backtest.py#L337-L405) exposed the exact mechanism:
1. Line `337-338` calls `build_technical_context()` and `evaluate_remaining_movement()` using `tech.direction`, which is **`-1` (SHORT)** whenever `setup.trend == -1`.
2. For `direction == -1`, [`remaining_move.py:134-140`](file:///Users/naveenallaparthi/github/breakout-scanner/breakout_scanner/overnight_intelligence/remaining_move.py#L134-L140) computes a **short stop-loss ABOVE `open_t`** (`stop_loss = open_t + 1.25 * ATR`).
3. Lines `375` and `399` then **hardcode `direction = 1` (LONG)** when calling `_simulate_swing_trade(..., direction=1, stop_loss=rm.stop_loss, target_price=rm.target_2)`!
4. Inside `_simulate_swing_trade()` ([`replay_backtest.py:136-140`](file:///Users/naveenallaparthi/github/breakout-scanner/breakout_scanner/overnight_intelligence/replay_backtest.py#L136-L140)), on Day 0 (`j == entry_bar_idx`), `l_px <= stop_loss` is trivially `True` because `stop_loss > entry_price`. It exits immediately at `exit_price = stop_loss` (`exit_reason = "STOP_LOSS"`, `days_held = 1`, `was_false_breakout = True`), and line `182` computes `gross_pnl = (stop_loss - fill_entry) * 1` = **an instant fabricated `+0.96R` profit**!

**Concrete Reproduced Example (1 of 43 in `combined_scanner`):**
```json
{
  "symbol": "AAPL", "mode": "combined_scanner", "entry_date": "2024-02-22", "exit_date": "2024-02-22",
  "direction": 1, "entry_price": 183.9135, "stop_loss": 187.6117, "exit_price": 187.6117,
  "exit_reason": "STOP_LOSS", "pnl_per_share": 3.5511, "r_multiple": 0.96,
  "days_held": 1, "hit_5_target": false, "hit_10_target": false, "was_false_breakout": true
}
```

### Secondary Metric Bug: Dollar-Weighted vs. R-Normalized Profit Factor
[`replay_backtest.py:231-233`](file:///Users/naveenallaparthi/github/breakout-scanner/breakout_scanner/overnight_intelligence/replay_backtest.py#L231-L233) computes `profit_factor = sum(win_pnl_per_share) / abs(sum(loss_pnl_per_share))`. Summing raw per-share dollars across `$46` (`BAC`) and `$624` (`GS`) lets a single `$20` loss on `GS` outweigh sixteen `$1.20` wins on `BAC` even though both risk the same `1%` equity (`1R`). That distorted `existing_scanner_alone` into appearing unprofitable (`PF($) = 0.777`) when its true **1%-risk R-normalized Profit Factor was `+1.310`**.

---

## 2. Exact Side-by-Side Comparison: Reported (Bugged) vs. True Valid-Only Replay (`2023-11-21 → 2026-10-20`)

Re-running the exact 15-symbol 730-day replay and isolating strictly valid trades (`stop_loss < entry_price` for LONG):

| Metric | Existing Scanner Alone (Valid `N=60`) | New Intel Alone — **Reported (`N=326`)** | New Intel Alone — **True Valid (`N=239`)** | Combined — **Reported (`N=170`)** | Combined — **True Valid (`N=127`)** |
|---|---:|---:|---:|---:|---:|
| **Phantom Trades (`stop > entry`)** | `0` (`0.00%`) | `87` (`26.69%`) | `0` | `43` (`25.29%`) | `0` |
| **Win Rate** | **`51.67%`** | ~~`59.20%`~~ | **`44.35%`** | ~~`62.94%`~~ | **`50.39%`** |
| **Profit Factor (R-Normalized, Honest)** | **`1.310`** | ~~`1.710`~~ | **`1.024`** | ~~`1.993`~~ | **`1.289`** |
| **Profit Factor (Raw Dollar/Share)** | `0.777` | ~~`1.533`~~ | `0.911` | ~~`1.653`~~ | `0.972` |
| **Expectancy (R)** | `+0.109R` | ~~`+0.269R`~~ | **`+0.012R`** | ~~`+0.347R`~~ | **`+0.135R`** |
| **Max Drawdown (1% risk/trade)** | `6.92%` | ~~`7.07%`~~ | **`13.12%`** | ~~`4.61%`~~ | **`5.85%`** |
| **Avg Win / Share** | `+$5.936` | `+$7.648` | `+$8.272` | `+$6.497` | `+$6.390` |
| **Avg Loss / Share** | `-$8.169` | `-$7.239` | `-$7.239` | `-$6.676` | `-$6.676` |
| **$5 Target Hit Rate** | `38.33%` | `33.13%` | **`45.19%`** | ~~`30.00%`~~ | **`40.16%`** |
| **$10 Target Hit Rate** | **`21.67%`** | `16.26%` | **`22.18%`** | ~~`13.53%`~~ | **`18.11%`** |
| **False Breakout Freq (`≤2d` stop)** | **`16.67%`** | ~~`46.63%`~~ | **`27.20%`** | ~~`41.76%`~~ | **`22.05%`** |
| **Avg Holding Period** | `4.08 days` | `2.66 days` | `3.26 days` | `2.89 days` | `3.53 days` |
| **Avg Stop Distance %** | `3.25%` | `3.13%` | `2.99%` | `2.70%` | `2.51%` |

### Objective Interpretation of the True Valid-Only Numbers
1. **`new_intelligence_alone` Has ZERO Proven Edge Without VCP Structure:** Once the 87 phantom wins are removed, `new_intelligence_alone` collapses from `+0.269R` / `1.71` PF down to **`+0.012R` expectancy / `1.024` R-PF / `44.35%` WR / `13.12%` MaxDD** — essentially a coin flip after friction. This validates the architectural rule that gap/momentum alone must never generate standalone signals without existing VCP structure.
2. **`combined_scanner` Shows Only Marginal, Statistically Unproven Difference vs. `existing_scanner_alone`:**
   - Valid `combined_scanner` (`N=127`) has slightly higher expectancy (`+0.135R` vs `+0.109R`, `+0.026R` delta), lower MaxDD (`5.85%` vs `6.92%`), and slightly higher `$5` hit rate (`40.16%` vs `38.33%`),
   - **BUT** slightly lower Win Rate (`50.39%` vs `51.67%`), slightly lower R-PF (`1.289` vs `1.310`), lower `$10` hit rate (`18.11%` vs `21.67%`), and higher early stop-outs (`22.05%` vs `16.67%`).
   - With `N=60` vs `N=127` on a 15-stock bull-market sample, a `+0.026R` expectancy difference is well inside sampling noise (**NOT** statistically significant).

---

## 3. Structural Limitations of the Historical Replay

Even after the phantom-win bug is fixed, the replay **cannot prove live overnight/pre-market edge** due to five verified data and methodology limitations:

1. **15-Stock Sample Limitation (`7.0%` of the 215-Stock Watchlist):** Only 15 US equity `.pkl` files exist in `backtest/cache/` (`AAPL, AMD, AVGO, BAC, CRM, CSCO, GS, IBM, JPM, MS, MSFT, NVDA, ORCL, QCOM, WFC`) — heavily concentrated in mega-cap Tech/Semis and Big Banks, omitting healthcare, energy, consumer, industrials, and mid-cap growth names that make up most of `config/us_watchlist.txt`.
2. **Severe Survivorship & Bull-Regime Bias:** Every one of the 15 cached symbols is a surviving S&P 500 mega-cap leader during a powerful `2023-11 → 2026-10` secular bull market (`NVDA`, `AVGO`, `GS`, `JPM`, `ORCL`, `MSFT`). Delisted, bankrupt, or regime-broken stocks are absent; no 2022-style bear market is included.
3. **Missing Historical Pre-Market Quotes, L1 Order Books & Pre-Market Volume:** Local cache contains regular-session OHLCV only. [`replay_backtest.py:322-335`](file:///Users/naveenallaparthi/github/breakout-scanner/breakout_scanner/overnight_intelligence/replay_backtest.py#L322-L335) fabricates `bid = open_t * 0.9996`, `ask = open_t * 1.0004` (`8 bps` spread) and uses `day t Open` as a proxy for `premarket_price`. Actual pre-market spreads (often `0.30%–5.0%+` on `feed=iex`) and pre-market reversals before `09:30 ET` are completely unmodeled.
4. **Missing Historical News Archives:** `historical_news` was `None` (`{}`) across all 10,035 symbol-days. The entire **News & Catalyst Intelligence** module (`news_intelligence.py`), catalyst scoring (`14%` weight), and opposing-catalyst penalties have **0% historical backtest verification**.
5. **Daily-Bar Intraday Execution & Unmodeled Open Confirmation:**
   - The replay never executes `evaluate_market_open_confirmation()` (no historical 5-minute `09:30–09:45 ET` ORB or intraday VWAP bars).
   - Entries fill at `day t Open` + `4 bps` half-slippage, and daily bars cannot distinguish whether `High` or `Low` occurred first (conservative stop-first ordering on Day 0 accounts for `15/127` Day-≤1 stop-outs in valid `combined_scanner`).
   - `existing_scanner_alone` in `replay_backtest.py` ran on **daily** bars (`BreakoutEngine(sc_cfg).run(hist)`), whereas live production `us_production.yaml` runs on **1H** bars — making the comparison an approximation of production behavior, not a 1:1 mirror.

---

## 4. Bottom Line on Historical Proof

- **Has historical overnight/pre-market intelligence performance been proven?** **NO.**
- The reported `+0.347R` / `1.653` PF / `62.94%` WR in `BACKTEST_COMPARISON.md` was an artifact of the **43 phantom Day-0 `STOP_LOSS` wins**.
- True valid-only replay shows `combined_scanner` (`+0.135R`, `1.289` R-PF) is roughly on par with `existing_scanner_alone` (`+0.109R`, `1.310` R-PF) on daily bars without news or intraday open confirmation — proving that **real forward validation via the 20–30 session paper-trading framework (after fixing the code defects)** is mandatory before any production adoption.
