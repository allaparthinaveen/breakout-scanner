# Full 215-Stock US Watchlist Pre-Market Dry Run (`FULL_WATCHLIST_DRY_RUN.md`)

- **Run Timestamp:** `2026-12-12T17:17:41.681708+00:00` (`2026-12-12 12:17 EST` | `2026-12-13 01:17 SGT`)
- **Actual Market Session Phase:** **`CLOSED`** (Saturday US equity market weekend)
- **Simulation Disclosure (Strict Honesty):** Live Alpaca `feed=iex` snapshots, live Alpaca `feed=overnight` BOATS quotes, live Alpaca Benzinga news (`/v1beta1/news`), and live 6-month daily OHLCV (`yfinance`, `215/215` stocks) were used with **zero synthetic prices**. Because Saturday is `SessionPhase.CLOSED`, the dry-run harness set `quote.session_phase = PREMARKET` strictly to exercise the pre-market ranking/state logic against Friday close + weekend overnight quotes; **live weekday `04:00–09:30 ET` pre-market ticks remain unverified until Monday–Friday market hours.**
- **Production Telegram Alerts Sent:** **`0`** (strictly dry-run; zero alerts dispatched).
- **Watchlist Coverage:** **`215 / 215`** stocks from [`config/us_watchlist.txt`](file:///Users/naveenallaparthi/github/breakout-scanner/config/us_watchlist.txt) (`215/215` daily OHLCV loaded).

---

## 1. Critical As-Wired Defect Proven Before Full Run

Before supplying external `daily_dfs` and `existing_setups` in the dry-run harness, we executed `engine.scan_watchlist(symbols=symbols[:5])` **exactly as wired by `premarket_scan.py:61` and `production_daemon.py:548`** (using `feed="iex"` so quotes succeeded):

| Symbol | As-Wired Setup | As-Wired Trigger | As-Wired Decision | As-Wired Rejections |
|---|---|---|---|---|
| `AAPL` | `NONE` | `None` | `WAIT` | WIDE_SPREAD: Actual spread 9.65% exceeds max 0.50%; NO_TECHNICAL_SETUP: News/momentum alone cannot generate a BUY/SELL candidate |
| `ABBV` | `NONE` | `None` | `WAIT` | WIDE_SPREAD: Actual spread 10.68% exceeds max 0.50%; NO_TECHNICAL_SETUP: News/momentum alone cannot generate a BUY/SELL candidate |
| `ABNB` | `NONE` | `None` | `WAIT` | WIDE_SPREAD: Actual spread 10.16% exceeds max 0.50%; NO_TECHNICAL_SETUP: News/momentum alone cannot generate a BUY/SELL candidate |
| `ABT` | `NONE` | `None` | `WAIT` | WIDE_SPREAD: Actual spread 8.89% exceeds max 0.50%; NO_TECHNICAL_SETUP: News/momentum alone cannot generate a BUY/SELL candidate |
| `ACHR` | `NONE` | `None` | `WAIT` | WIDE_SPREAD: Actual spread 24.17% exceeds max 0.50%; NO_TECHNICAL_SETUP: News/momentum alone cannot generate a BUY/SELL candidate |

**Two Production-Blocking Bugs Proven Here:**
1. **`orchestrator.py:282-284` + `premarket_scan.py:61` Never Fetch Historical OHLCV:** `scan_watchlist()` defaults `daily_dfs = {}` and `hourly_dfs = {}` when the caller omits them, producing `setup=NONE`, `breakout_trigger=None`, and `NO_TECHNICAL_SETUP` across **100% of the 215-stock watchlist** in live CLI/daemon runs.
2. **`pre_trigger_engine.py:200-201` Returns `decision=WAIT` Before Checking Rejections When `CLOSED`:** Even though all 5 stocks had 2 hard rejections (`WIDE_SPREAD` + `NO_TECHNICAL_SETUP`), `determine_state()` returned `decision="WAIT"` instead of `"REJECTED"` because `if phase == SessionPhase.CLOSED:` executes before `if has_rejections:`.

---

## 2. Full 215-Stock Live Run Summary (With Real Daily OHLCV & BreakoutEngine Setups Supplied)

- **Broad US Market Context (Live Alpaca IEX):** `SPY +0.34%`, `QQQ +1.44%`, `IWM -0.23%`, `SMH +3.35%`, `XLK +1.21%` → Regime: **`BULLISH`**
- **Live Quote Coverage:** `215/215` prices, `215/215` BOATS overnight prices, `137/215` L1 bid/ask books (`AVAILABLE`), `78/215` missing L1 book (`PARTIAL`).
- **IEX Spread Reality (Weekend/Post-Close):** Only **`3/137`** visible books had `spread <= 0.50%`; **`134/137` (`97.8%`)** exceeded `0.50%` and were rejected by `WIDE_SPREAD`.
- **Existing Technical Setups (`BreakoutEngine` on 6mo daily bars):** `VCP=54`, `Breakout=1`, `IDLE=160`.
- **Live Alpaca News Fetched:** `40` pre-screened stocks queried → **`26`** returned live timestamped articles.
- **Dollar Target Feasibility (Across All 215):** `$5 Available = 141`, `$7.50 Available = 121`, `$10 Available = 108`.
- **Move Status Breakdown:** `EARLY=182`, `DEVELOPING=19`, `LATE=7`, `EXHAUSTED=7`.
- **Decision Breakdown:** `REJECTED=196`, `APPROACHING=12`, `WAIT=5`, `WATCH=2`, `CONFIRMED=0`.
- **Non-Rejected Candidates:** **`19 / 215`** — of which **`0 / 215`** crossed `min_score_to_alert = 65.0` (honest **0-alert weekend outcome**; max score = `52.0`).

### Rejection Reason Histogram (Multiple Reasons Can Apply Per Stock)

| Rejection Reason | Stocks Triggered | Share of 215 |
|---|---:|---:|
| `INSUFFICIENT_REMAINING_RR` | `153` | `71.2%` |
| `WIDE_SPREAD` | `134` | `62.3%` |
| `NO_TECHNICAL_SETUP` | `101` | `47.0%` |
| `EXCESSIVE_STOP_RISK` | `81` | `37.7%` |
| `LATE_CHASE / MOVE_EXHAUSTED` | `7` | `3.3%` |

---

## 3. All 19 Non-Rejected Candidates & Anomalies Exposed

| Rank | Symbol | Score | Decision | Setup | Last/PM Px | Gap % | Trigger | Dist % | Rem Upside | $5 / $7.5 / $10 | R:R | Spread | News Catalyst |
|---:|---|---:|---|---|---:|---:|---:|---:|---:|---|---:|---|---|
| 1 | `NVO` | `52.0` | `WAIT` | `VCP` | $40.92 | +0.89% | $43.24 | 5.67% | $2.17 | Unavailable/Unavailable/Unavailable | 1.635x | N/A (PARTIAL) | None |
| 2 | `CAT` | `48.5` | `APPROACHING` | `IDLE` | $524.02 | -1.15% | $508.11 | 3.04% | $57.14 | Available/Available/Available | 1.802x | N/A (PARTIAL) | ANALYST_RATING: JPMorgan Adjusts Caterpillar Price Target |
| 3 | `DPZ` | `47.9` | `APPROACHING` | `VCP` | $357.75 | -2.25% | $371.04 | 3.71% | $21.75 | Available/Available/Available | 1.902x | N/A (PARTIAL) | None |
| 4 | `V` | `47.9` | `APPROACHING` | `VCP` | $429.50 | -0.23% | $442.23 | 2.96% | $21.17 | Available/Available/Available | 1.972x | N/A (PARTIAL) | None |
| 5 | `CEG` | `46.9` | `APPROACHING` | `IDLE` | $230.93 | -0.99% | $225.43 | 2.38% | $27.23 | Available/Available/Available | 1.798x | N/A (PARTIAL) | ANALYST_RATING: Goldman Sachs Adjusts Price Target on Cons |
| 6 | `LLY` | `45.9` | `WAIT` | `VCP` | $1370.01 | +0.04% | $1475.25 | 7.68% | $95.81 | Available/Available/Available | 2.335x | N/A (PARTIAL) | None |
| 7 | `APD` | `43.1` | `WATCH` | `VCP` | $319.10 | +7.14% | $294.17 | 7.81% | $16.00 | Available/Available/Available | 2.736x | N/A (PARTIAL) | None |
| 8 | `MSFT` | `40.9` | `APPROACHING` | `IDLE` | $436.75 | -1.08% | $435.70 | 0.24% | $31.08 | Available/Available/Available | 1.518x | N/A (PARTIAL) | None |
| 9 | `SBUX` | `40.5` | `WAIT` | `VCP` | $104.04 | -0.13% | $98.63 | 5.20% | $6.41 | Available/Unavailable/Unavailable | 1.822x | N/A (PARTIAL) | None |
| 10 | `T` | `38.8` | `WAIT` | `VCP` | $22.45 | -0.04% | $23.68 | 5.48% | $1.48 | Unavailable/Unavailable/Unavailable | 1.899x | N/A (PARTIAL) | None |
| 11 | `PM` | `38.7` | `APPROACHING` | `VCP` | $187.99 | +3.37% | $179.32 | 4.61% | $11.97 | Available/Available/Available | 1.885x | N/A (PARTIAL) | None |
| 12 | `BAC` | `38.2` | `APPROACHING` | `IDLE` | $45.18 | -0.24% | $45.03 | 0.33% | $2.64 | Unavailable/Unavailable/Unavailable | 1.844x | N/A (PARTIAL) | REGULATORY: Bank of America Charlotte President Kieth Cock |
| 13 | `DIS` | `36.2` | `APPROACHING` | `IDLE` | $132.42 | -0.02% | $133.89 | 1.11% | $6.19 | Available/Unavailable/Unavailable | 1.855x | N/A (PARTIAL) | None |
| 14 | `GOOG` | `36.2` | `APPROACHING` | `IDLE` | $264.00 | -1.65% | $259.08 | 1.86% | $19.48 | Available/Available/Available | 1.519x | N/A (PARTIAL) | None |
| 15 | `TJX` | `35.8` | `WATCH` | `VCP` | $140.46 | +5.62% | $132.37 | 5.76% | $9.19 | Available/Available/Unavailable | 1.798x | N/A (PARTIAL) | None |
| 16 | `MDLZ` | `35.2` | `WAIT` | `VCP` | $65.97 | +0.92% | $61.51 | 6.76% | $3.26 | Unavailable/Unavailable/Unavailable | 1.853x | N/A (PARTIAL) | None |
| 17 | `NEE` | `35.2` | `APPROACHING` | `VCP` | $82.64 | +0.26% | $78.64 | 4.84% | $4.02 | Unavailable/Unavailable/Unavailable | 1.843x | N/A (PARTIAL) | None |
| 18 | `UBER` | `32.6` | `APPROACHING` | `IDLE` | $60.00 | -0.89% | $59.79 | 0.35% | $4.23 | Unavailable/Unavailable/Unavailable | 1.564x | N/A (PARTIAL) | None |
| 19 | `WKC` | `24.6` | `APPROACHING` | `IDLE` | $35.84 | +1.10% | $34.62 | 3.40% | $2.21 | Unavailable/Unavailable/Unavailable | 1.745x | N/A (PARTIAL) | None |

### Critical Quality Findings From the 19 Survivors
1. **100% of the 19 Survivors Had Missing L1 Bid/Ask (`sp=None`, `PARTIAL`):** Because `134/137` stocks WITH an IEX book failed `WIDE_SPREAD (>0.50%)`, while `78` stocks WITHOUT a book only got a `-6.0` score penalty (`ranking.py:161-164`), missing L1 books inadvertently outperformed visible books. Free `feed=iex` is too thin for extended-hours spread gating.
2. **`IDLE` Stocks Bypassing `NO_TECHNICAL_SETUP` (`CAT`, `CEG`, `MSFT`, `BAC`, `DIS`, `GOOG`, `UBER`, `WKC`):** `ranking.py:209` lets any stock within `5.0%` of its 20-day fallback high/low pass `has_tech_structure` even when `BreakoutEngine` says `IDLE` (no VCP/breakout).
3. **Low-Price Stock Ranked #1 Despite `$5` Unavailable (`NVO`, `$40.92`, `rem=$2.17`, score `52.0`):** Because `hard_reject_below_dollar_target: false`, `NVO` ranked #1 ahead of `DPZ` (`$357.75`, `$21.75` remaining, VCP) and `V` (`$429.50`, `$21.17` remaining, VCP) even though `NVO` cannot plausibly move `$5` in 2–5 trading days.
4. **Opposite-Direction Gap Blind Spot (`APD`, `gap=+7.14%`, `move_status=EARLY`):** On downtrend/short setups (`direction=-1`), an adverse `+7.14%` upside gap yields negative directional delta → `already_moved = max(0, -21.26) = $0.00`, misclassifying an adverse rip as `EARLY` with `2.74x` R:R.
5. **Best Legitimate VCP Watchlist Candidates From This Snapshot (Pending Live Weekday Pre-Market + Open Confirmation):** **`DPZ`** (VCP, `$357.75`, `3.72%` below `$371.04` trigger, `$21.75` remaining, `1.90x` R:R, `$5/$7.5/$10` Available) and **`V`** (VCP, `$429.50`, `2.96%` below `$442.23` trigger, `$21.17` remaining, `1.97x` R:R, `$5/$7.5/$10` Available). Neither reached the `65.0` alert score threshold due to missing L1 book, missing pre-market volume, and neutral/absent weekend catalyst.

---

## 4. Complete All-215-Stock Watchlist Evaluation Table

| # | Symbol | Prev Close | Overnight Px | PM/Last Px | PM % Chg | Trigger | Trig Dist % | News Catalyst | Tech Setup | $5 | $7.50 | $10 | Late Chase | Score | Final Decision |
|---:|---|---:|---:|---:|---:|---:|---:|---|---|---|---|---|---|---:|---|
| 1 | `AAPL` | $341.34 | $340.87 | $340.87 | -0.14% | $325.33 | 4.56% | REGULATORY: KeyBanc Maintains Sell Rating on App | `VCP` | Avail | Avail | Avail | NO (EARLY) | 56.5 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 2 | `ABBV` | $292.98 | $293.99 | $293.99 | +0.34% | $302.93 | 3.04% | None | `VCP` | Avail | Avail | Avail | NO (EARLY) | 51.7 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 3 | `ABNB` | $184.15 | $185.00 | $185.00 | +0.46% | $191.56 | 3.55% | ANALYST_RATING: JPMorgan and Piper Sandler Upgra | `IDLE` | Avail | Avail | Unava | NO (EARLY) | 48.6 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 4 | `ABT` | $103.15 | $102.77 | $102.77 | -0.37% | $100.40 | 2.31% | EARNINGS_GUIDANCE: Abitare In S.p.A. Reports Ful | `IDLE` | Unava | Unava | Unava | NO (EARLY) | 39.1 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 5 | `ACHR` | $3.19 | $3.10 | $3.10 | -2.82% | $2.67 | 13.87% | None | `IDLE` | Unava | Unava | Unava | NO (EARLY) | 33.5 | `REJECTED`(INSUFFICIENT_REMAINING_RR, EXCESSIVE_STOP_RISK) |
| 6 | `ACN` | $240.14 | $259.91 | $259.91 | +8.23% | $265.05 | 1.98% | None | `IDLE` | Unava | Unava | Unava | YES (EXHAUSTED) | 0.0 | `REJECTED`(LATE_CHASE / MOVE_EXHAUSTED, INSUFFICIENT_REMAINING_RR) |
| 7 | `ADBE` | $204.36 | $201.61 | $201.61 | -1.35% | $197.42 | 2.08% | ANALYST_RATING: Barclays Adjusts Adobe Price Tar | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 48.7 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 8 | `ADI` | $327.85 | $320.15 | $320.15 | -2.35% | $300.25 | 6.22% | REGULATORY: Analog Devices Insider Sold Shares W | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 46.5 | `REJECTED`(INSUFFICIENT_REMAINING_RR, EXCESSIVE_STOP_RISK) |
| 9 | `ADP` | $316.42 | $323.32 | $323.32 | +2.18% | $327.22 | 1.21% | ANALYST_RATING: BMO Capital Adjusts Automatic Da | `VCP` | Avail | Avail | Unava | YES (LATE) | 35.6 | `REJECTED`(INSUFFICIENT_REMAINING_RR) |
| 10 | `AEP` | $124.05 | $125.59 | $125.59 | +1.24% | $121.09 | 3.58% | ANALYST_RATING: Goldman Sachs Adjusts Price Targ | `IDLE` | Avail | Unava | Unava | NO (EARLY) | 14.3 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 11 | `AFRM` | $61.61 | $61.80 | $61.80 | +0.31% | $53.58 | 13.30% | None | `IDLE` | Avail | Avail | Unava | NO (EARLY) | 28.5 | `REJECTED`(INSUFFICIENT_REMAINING_RR, EXCESSIVE_STOP_RISK) |
| 12 | `ALNY` | $173.62 | $179.64 | $179.64 | +3.46% | $143.40 | 20.17% | REGULATORY: Bank of America Maintains Bullish Ra | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 17.8 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 13 | `AMAT` | $296.77 | $294.00 | $294.00 | -0.93% | $289.47 | 1.54% | COMPANY_ANNOUNCEMENT: Applied Materials Announce | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 48.8 | `REJECTED`(EXCESSIVE_STOP_RISK) |
| 14 | `AMD` | $407.43 | $398.56 | $398.56 | -2.18% | $370.40 | 7.07% | CONTRACT_PARTNERSHIP: AMD and Sabi Announce Coll | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 50.6 | `REJECTED`(INSUFFICIENT_REMAINING_RR, EXCESSIVE_STOP_RISK) |
| 15 | `AMGN` | $471.75 | $478.00 | $478.00 | +1.32% | $483.99 | 1.25% | None | `VCP` | Avail | Avail | Avail | YES (DEVELOPING) | 38.7 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 16 | `AMZN` | $249.87 | $247.92 | $247.92 | -0.78% | $235.96 | 4.82% | AI_TECHNOLOGY: AWS CEO Matt Garman Comments on N | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 48.9 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 17 | `ANET` | $188.11 | $183.09 | $183.09 | -2.67% | $212.16 | 15.88% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 40.2 | `REJECTED`(INSUFFICIENT_REMAINING_RR, EXCESSIVE_STOP_RISK) |
| 18 | `APD` | $297.83 | $319.10 | $319.10 | +7.14% | $294.17 | 7.81% | None | `VCP` | Avail | Avail | Avail | NO (EARLY) | 43.1 | `WATCH` |
| 19 | `APO` | $112.26 | $122.13 | $122.13 | +8.79% | $110.61 | 9.43% | COMPANY_ANNOUNCEMENT: Bridge Investment Group, a | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 19.8 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 20 | `APP` | $438.48 | $430.53 | $430.53 | -1.81% | $455.90 | 5.89% | ANALYST_RATING: JPMorgan Upgrades AppLovin to Ov | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 20.9 | `REJECTED`(INSUFFICIENT_REMAINING_RR, EXCESSIVE_STOP_RISK) |
| 21 | `ARES` | $128.31 | $125.63 | $125.63 | -2.09% | $141.04 | 12.27% | ANALYST_RATING: Wells Fargo Adjusts Ares Managem | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 28.5 | `REJECTED`(NO_TECHNICAL_SETUP) |
| 22 | `ARM` | $152.12 | $148.75 | $148.75 | -2.22% | $143.55 | 3.50% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 40.5 | `REJECTED`(EXCESSIVE_STOP_RISK) |
| 23 | `ARQQ` | $17.02 | $16.82 | $16.82 | -1.18% | $8.91 | 47.03% | None | `IDLE` | Unava | Unava | Unava | NO (EARLY) | 32.6 | `REJECTED`(EXCESSIVE_STOP_RISK, NO_TECHNICAL_SETUP) |
| 24 | `ASML` | $1247.27 | $1244.32 | $1244.32 | -0.24% | $1235.10 | 0.74% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 34.3 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 25 | `ASTS` | $24.92 | $24.14 | $24.14 | -3.13% | $22.50 | 6.79% | None | `IDLE` | Avail | Unava | Unava | NO (EARLY) | 37.1 | `REJECTED`(INSUFFICIENT_REMAINING_RR, EXCESSIVE_STOP_RISK) |
| 26 | `AVAV` | $139.92 | $138.50 | $138.50 | -1.01% | $147.60 | 6.57% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 37.4 | `REJECTED`(INSUFFICIENT_REMAINING_RR, EXCESSIVE_STOP_RISK) |
| 27 | `AVGO` | $322.67 | $316.96 | $316.96 | -1.77% | $369.26 | 16.50% | ANALYST_RATING: Rothschild & Co Redburn Adjusts | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 28.2 | `REJECTED`(INSUFFICIENT_REMAINING_RR, EXCESSIVE_STOP_RISK) |
| 28 | `AXON` | $385.19 | $394.01 | $394.01 | +2.29% | $411.04 | 4.32% | ANALYST_RATING: BofA Securities Adjusts Axon Ent | `IDLE` | Avail | Avail | Avail | YES (DEVELOPING) | 37.7 | `REJECTED`(INSUFFICIENT_REMAINING_RR, EXCESSIVE_STOP_RISK) |
| 29 | `AXP` | $302.21 | $301.06 | $301.06 | -0.38% | $300.90 | 0.05% | PRODUCT_LAUNCH: American Express Launches Amex O | `VCP` | Unava | Unava | Unava | NO (EARLY) | 19.7 | `REJECTED`(INSUFFICIENT_REMAINING_RR) |
| 30 | `BABA` | $85.32 | $86.08 | $86.08 | +0.89% | $80.96 | 5.95% | None | `IDLE` | Avail | Avail | Unava | NO (EARLY) | 28.5 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 31 | `BAC` | $45.29 | $45.18 | $45.18 | -0.24% | $45.03 | 0.33% | REGULATORY: Bank of America Charlotte President | `IDLE` | Unava | Unava | Unava | NO (EARLY) | 38.2 | `APPROACHING` |
| 32 | `BBY` | $99.22 | $97.39 | $97.39 | -1.85% | $96.00 | 1.43% | OTHER_MATERIAL: Best Buy Nominates Starbucks CTO | `IDLE` | Unava | Unava | Unava | YES (DEVELOPING) | 19.9 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 33 | `BDX` | $205.37 | $219.10 | $219.10 | +6.68% | $222.78 | 1.68% | None | `VCP` | Unava | Unava | Unava | YES (EXHAUSTED) | 4.2 | `REJECTED`(LATE_CHASE / MOVE_EXHAUSTED, INSUFFICIENT_REMAINING_RR) |
| 34 | `BE` | $180.38 | $175.01 | $175.01 | -2.98% | $136.88 | 21.79% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 39.8 | `REJECTED`(INSUFFICIENT_REMAINING_RR, EXCESSIVE_STOP_RISK) |
| 35 | `BKNG` | $151.63 | $154.33 | $154.33 | +1.78% | $143.55 | 6.99% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 29.8 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 36 | `BLK` | $1090.96 | $1085.01 | $1085.01 | -0.55% | $1105.47 | -1.89% | REGULATORY: BlackRock Discloses Opening Position | `VCP` | Avail | Avail | Avail | NO (EARLY) | 60.0 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 37 | `BMY` | $61.02 | $62.42 | $62.42 | +2.29% | $58.44 | 6.38% | None | `VCP` | Unava | Unava | Unava | NO (EARLY) | 34.5 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 38 | `BSX` | $42.73 | $43.71 | $43.71 | +2.31% | $46.97 | 7.46% | None | `VCP` | Unava | Unava | Unava | YES (DEVELOPING) | 28.7 | `REJECTED`(INSUFFICIENT_REMAINING_RR) |
| 39 | `BX` | $112.46 | $112.00 | $112.00 | -0.41% | $105.50 | 5.80% | ANALYST_RATING: UBS Maintains Neutral Rating on | `VCP` | Avail | Avail | Unava | NO (EARLY) | 51.7 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 40 | `C` | $108.98 | $108.20 | $108.20 | -0.72% | $107.01 | 1.10% | OTHER_MATERIAL: Citi Vietnam Receives 2026 Corpo | `IDLE` | Avail | Avail | Unava | NO (EARLY) | 41.8 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 41 | `CAH` | $267.79 | $268.10 | $268.10 | +0.12% | $285.08 | 6.33% | None | `VCP` | Avail | Avail | Avail | NO (EARLY) | 49.7 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 42 | `CAT` | $530.10 | $524.02 | $524.02 | -1.15% | $508.11 | 3.04% | ANALYST_RATING: JPMorgan Adjusts Caterpillar Pri | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 48.5 | `APPROACHING` |
| 43 | `CCJ` | $62.61 | $61.82 | $61.82 | -1.26% | $56.75 | 8.20% | None | `IDLE` | Avail | Unava | Unava | NO (EARLY) | 37.8 | `REJECTED`(NO_TECHNICAL_SETUP) |
| 44 | `CDNS` | $297.44 | $293.74 | $293.74 | -1.24% | $278.09 | 5.33% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 39.0 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 45 | `CEG` | $233.25 | $230.93 | $230.93 | -0.99% | $225.43 | 2.38% | ANALYST_RATING: Goldman Sachs Adjusts Price Targ | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 46.9 | `APPROACHING` |
| 46 | `CF` | $115.58 | $121.34 | $121.34 | +4.98% | $110.61 | 8.84% | ANALYST_RATING: Canaccord Genuity Initiates Cove | `VCP` | Avail | Avail | Unava | NO (EARLY) | 27.5 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 47 | `CHKP` | $171.15 | $184.90 | $184.90 | +8.03% | $185.99 | 0.59% | None | `IDLE` | Unava | Unava | Unava | YES (EXHAUSTED) | 0.0 | `REJECTED`(LATE_CHASE / MOVE_EXHAUSTED, INSUFFICIENT_REMAINING_RR) |
| 48 | `CHTR` | $174.59 | $180.50 | $180.50 | +3.38% | $184.39 | 2.15% | None | `IDLE` | Avail | Avail | Avail | YES (DEVELOPING) | 30.5 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 49 | `CI` | $265.31 | $272.50 | $272.50 | +2.71% | $258.80 | 5.03% | OTHER_MATERIAL: Cigna Exits Individual Medical I | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 30.5 | `REJECTED`(NO_TECHNICAL_SETUP) |
| 50 | `CL` | $98.17 | $99.26 | $99.26 | +1.11% | $101.81 | 2.57% | None | `VCP` | Unava | Unava | Unava | YES (DEVELOPING) | 26.7 | `REJECTED`(INSUFFICIENT_REMAINING_RR) |
| 51 | `CMCSA` | $26.29 | $26.32 | $26.32 | +0.11% | $27.69 | 5.21% | None | `IDLE` | Unava | Unava | Unava | NO (EARLY) | 36.4 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 52 | `CMG` | $39.41 | $40.51 | $40.51 | +2.79% | $41.03 | 1.28% | None | `IDLE` | Unava | Unava | Unava | YES (DEVELOPING) | 24.2 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 53 | `CMI` | $422.58 | $501.00 | $501.00 | +18.56% | $400.51 | 20.06% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 30.5 | `REJECTED`(NO_TECHNICAL_SETUP) |
| 54 | `COHR` | $239.12 | $231.31 | $231.31 | -3.27% | $276.75 | 19.64% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 40.2 | `REJECTED`(INSUFFICIENT_REMAINING_RR, EXCESSIVE_STOP_RISK) |
| 55 | `COIN` | $100.58 | $98.39 | $98.39 | -2.18% | $90.32 | 8.20% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 38.9 | `REJECTED`(EXCESSIVE_STOP_RISK, NO_TECHNICAL_SETUP) |
| 56 | `COST` | $1066.93 | $1069.15 | $1069.15 | +0.21% | $1123.67 | 5.10% | None | `VCP` | Avail | Avail | Avail | NO (EARLY) | 49.7 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 57 | `CRCL` | $45.88 | $44.86 | $44.86 | -2.22% | $43.11 | 3.90% | None | `IDLE` | Avail | Avail | Unava | NO (EARLY) | 37.6 | `REJECTED`(EXCESSIVE_STOP_RISK) |
| 58 | `CRM` | $169.41 | $173.52 | $173.52 | +2.43% | $163.75 | 5.63% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 24.5 | `REJECTED`(INSUFFICIENT_REMAINING_RR, NO_TECHNICAL_SETUP) |
| 59 | `CRWD` | $234.62 | $230.66 | $230.66 | -1.69% | $194.70 | 15.59% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 41.8 | `REJECTED`(INSUFFICIENT_REMAINING_RR, EXCESSIVE_STOP_RISK) |
| 60 | `CRWV` | $43.93 | $42.74 | $42.74 | -2.71% | $37.40 | 12.49% | None | `IDLE` | Avail | Avail | Unava | NO (EARLY) | 38.5 | `REJECTED`(INSUFFICIENT_REMAINING_RR, EXCESSIVE_STOP_RISK) |
| 61 | `CSCO` | $116.10 | $114.64 | $114.64 | -1.26% | $121.24 | 5.76% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 37.4 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 62 | `CSX` | $48.19 | $48.36 | $48.36 | +0.35% | $47.50 | 1.78% | None | `VCP` | Unava | Unava | Unava | NO (EARLY) | 31.7 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 63 | `CTAS` | $220.42 | $214.00 | $214.00 | -2.91% | $233.46 | 9.09% | None | `VCP` | Avail | Avail | Avail | NO (EARLY) | 47.2 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 64 | `CVS` | $82.07 | $85.86 | $85.86 | +4.62% | $77.71 | 9.49% | None | `IDLE` | Avail | Unava | Unava | NO (EARLY) | 27.1 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 65 | `CVX` | $210.06 | $206.92 | $206.92 | -1.49% | $205.34 | 0.76% | None | `VCP` | Unava | Unava | Unava | YES (DEVELOPING) | 24.0 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 66 | `DASH` | $166.39 | $165.00 | $165.00 | -0.83% | $151.59 | 8.13% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 39.8 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 67 | `DDOG` | $174.49 | $171.30 | $171.30 | -1.82% | $149.84 | 12.53% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 39.8 | `REJECTED`(INSUFFICIENT_REMAINING_RR, EXCESSIVE_STOP_RISK) |
| 68 | `DELL` | $330.03 | $304.60 | $304.60 | -7.71% | $265.00 | 13.00% | None | `IDLE` | Avail | Avail | Avail | YES (DEVELOPING) | 9.6 | `REJECTED`(INSUFFICIENT_REMAINING_RR, EXCESSIVE_STOP_RISK) |
| 69 | `DIS` | $132.44 | $132.42 | $132.42 | -0.02% | $133.89 | 1.11% | None | `IDLE` | Avail | Unava | Unava | NO (EARLY) | 36.2 | `APPROACHING` |
| 70 | `DPZ` | $365.98 | $357.75 | $357.75 | -2.25% | $371.04 | 3.71% | None | `VCP` | Avail | Avail | Avail | NO (EARLY) | 47.9 | `APPROACHING` |
| 71 | `DUK` | $129.07 | $129.13 | $129.13 | +0.04% | $132.99 | 2.99% | None | `VCP` | Unava | Unava | Unava | NO (EARLY) | 38.9 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 72 | `ENPH` | $19.71 | $19.62 | $19.62 | -0.48% | $19.08 | 2.75% | None | `IDLE` | Unava | Unava | Unava | NO (EARLY) | 28.7 | `REJECTED`(EXCESSIVE_STOP_RISK) |
| 73 | `ENVX` | $1.06 | $1.11 | $1.11 | +4.22% | $0.98 | 11.71% | None | `IDLE` | Unava | Unava | Unava | NO (EARLY) | 23.5 | `REJECTED`(INSUFFICIENT_REMAINING_RR, EXCESSIVE_STOP_RISK) |
| 74 | `EOSE` | $1.41 | $1.39 | $1.39 | -1.07% | $1.11 | 20.14% | None | `IDLE` | Unava | Unava | Unava | NO (EARLY) | 38.7 | `REJECTED`(EXCESSIVE_STOP_RISK, WIDE_SPREAD) |
| 75 | `ETN` | $319.97 | $315.47 | $315.47 | -1.41% | $301.43 | 4.45% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 39.8 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 76 | `EXPE` | $248.15 | $253.17 | $253.17 | +2.02% | $231.49 | 8.56% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 29.8 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 77 | `FCX` | $51.35 | $51.02 | $51.02 | -0.65% | $45.39 | 11.04% | None | `IDLE` | Avail | Unava | Unava | NO (EARLY) | 37.1 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 78 | `FDX` | $300.22 | $294.15 | $294.15 | -2.02% | $293.50 | 0.22% | None | `VCP` | Unava | Unava | Unava | YES (DEVELOPING) | 19.5 | `REJECTED`(INSUFFICIENT_REMAINING_RR) |
| 79 | `FLNC` | $5.03 | $4.95 | $4.95 | -1.59% | $3.41 | 31.11% | None | `IDLE` | Unava | Unava | Unava | NO (EARLY) | 32.6 | `REJECTED`(EXCESSIVE_STOP_RISK, NO_TECHNICAL_SETUP) |
| 80 | `FSLR` | $140.71 | $149.22 | $149.22 | +6.05% | $136.71 | 8.38% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 30.5 | `REJECTED`(EXCESSIVE_STOP_RISK, NO_TECHNICAL_SETUP) |
| 81 | `FTNT` | $171.39 | $168.89 | $168.89 | -1.46% | $186.37 | 10.35% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 36.5 | `REJECTED`(EXCESSIVE_STOP_RISK, NO_TECHNICAL_SETUP) |
| 82 | `GE` | $335.04 | $332.57 | $332.57 | -0.74% | $343.59 | 3.31% | None | `Breakout` | Avail | Avail | Avail | NO (EARLY) | 52.4 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 83 | `GEV` | $691.66 | $686.41 | $686.41 | -0.76% | $671.79 | 2.13% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 39.8 | `REJECTED`(INSUFFICIENT_REMAINING_RR, EXCESSIVE_STOP_RISK) |
| 84 | `GILD` | $169.46 | $175.68 | $175.68 | +3.67% | $179.68 | 2.28% | None | `IDLE` | Unava | Unava | Unava | YES (EXHAUSTED) | 0.0 | `REJECTED`(LATE_CHASE / MOVE_EXHAUSTED, INSUFFICIENT_REMAINING_RR) |
| 85 | `GM` | $81.70 | $82.93 | $82.93 | +1.51% | $87.54 | 5.56% | None | `IDLE` | Avail | Unava | Unava | YES (DEVELOPING) | 27.0 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 86 | `GOOG` | $268.44 | $264.00 | $264.00 | -1.65% | $259.08 | 1.86% | None | `IDLE` | Avail | Avail | Avail | NO (DEVELOPING) | 36.2 | `APPROACHING` |
| 87 | `GOOGL` | $271.98 | $267.88 | $267.88 | -1.51% | $262.07 | 2.17% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 39.8 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 88 | `GS` | $790.59 | $786.00 | $786.00 | -0.58% | $772.74 | 1.69% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 39.8 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 89 | `GSK` | $50.49 | $52.54 | $52.54 | +4.06% | $52.90 | 0.69% | None | `IDLE` | Unava | Unava | Unava | YES (EXHAUSTED) | 0.0 | `REJECTED`(LATE_CHASE / MOVE_EXHAUSTED, INSUFFICIENT_REMAINING_RR) |
| 90 | `HD` | $345.25 | $350.00 | $350.00 | +1.37% | $363.65 | 3.90% | None | `VCP` | Avail | Avail | Avail | YES (DEVELOPING) | 35.0 | `REJECTED`(INSUFFICIENT_REMAINING_RR) |
| 91 | `HON` | $227.30 | $235.00 | $235.00 | +3.39% | $238.45 | 1.47% | None | `VCP` | Avail | Unava | Unava | YES (LATE) | 33.4 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 92 | `HOOD` | $69.19 | $67.55 | $67.55 | -2.37% | $61.26 | 9.31% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 39.8 | `REJECTED`(INSUFFICIENT_REMAINING_RR, EXCESSIVE_STOP_RISK) |
| 93 | `IBM` | $278.35 | $275.99 | $275.99 | -0.85% | $290.34 | 5.20% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 36.5 | `REJECTED`(NO_TECHNICAL_SETUP) |
| 94 | `INTC` | $53.25 | $52.43 | $52.43 | -1.54% | $49.16 | 6.24% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 39.8 | `REJECTED`(INSUFFICIENT_REMAINING_RR, EXCESSIVE_STOP_RISK) |
| 95 | `INTU` | $279.24 | $277.56 | $277.56 | -0.60% | $263.13 | 5.20% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 39.0 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 96 | `IONQ` | $30.00 | $29.21 | $29.21 | -2.63% | $20.28 | 30.57% | None | `IDLE` | Avail | Unava | Unava | NO (EARLY) | 37.1 | `REJECTED`(INSUFFICIENT_REMAINING_RR, EXCESSIVE_STOP_RISK) |
| 97 | `IREN` | $13.73 | $13.42 | $13.42 | -2.26% | $11.34 | 15.48% | None | `IDLE` | Unava | Unava | Unava | NO (EARLY) | 42.6 | `REJECTED`(EXCESSIVE_STOP_RISK, NO_TECHNICAL_SETUP) |
| 98 | `ISRG` | $395.69 | $394.41 | $394.41 | -0.32% | $394.47 | -0.01% | None | `IDLE` | Unava | Unava | Unava | NO (EARLY) | 27.2 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 99 | `JD` | $26.39 | $27.04 | $27.04 | +2.46% | $27.93 | 3.29% | None | `IDLE` | Unava | Unava | Unava | YES (DEVELOPING) | 18.9 | `REJECTED`(INSUFFICIENT_REMAINING_RR) |
| 100 | `JNJ` | $257.26 | $258.15 | $258.15 | +0.35% | $262.61 | -1.73% | None | `VCP` | Avail | Avail | Avail | NO (EARLY) | 38.8 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 101 | `JOBY` | $3.52 | $3.49 | $3.49 | -0.85% | $3.26 | 6.59% | None | `IDLE` | Unava | Unava | Unava | NO (EARLY) | 33.5 | `REJECTED`(INSUFFICIENT_REMAINING_RR, EXCESSIVE_STOP_RISK) |
| 102 | `JPM` | $303.26 | $302.01 | $302.01 | -0.41% | $309.18 | -2.37% | None | `VCP` | Avail | Avail | Avail | NO (EARLY) | 43.3 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 103 | `KHC` | $25.00 | $25.02 | $25.02 | +0.06% | $26.69 | 6.67% | None | `IDLE` | Unava | Unava | Unava | NO (EARLY) | 35.5 | `REJECTED`(WIDE_SPREAD, NO_TECHNICAL_SETUP) |
| 104 | `KKR` | $87.98 | $91.95 | $91.95 | +4.51% | $87.55 | 4.79% | None | `IDLE` | Avail | Avail | Unava | NO (EARLY) | 27.7 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 105 | `KLAC` | $136.00 | $134.18 | $134.18 | -1.34% | $122.39 | 8.79% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 39.8 | `REJECTED`(INSUFFICIENT_REMAINING_RR, EXCESSIVE_STOP_RISK) |
| 106 | `KMB` | $103.77 | $107.02 | $107.02 | +3.14% | $104.42 | 2.43% | None | `VCP` | Unava | Unava | Unava | NO (EARLY) | 27.2 | `REJECTED`(INSUFFICIENT_REMAINING_RR) |
| 107 | `KO` | $95.16 | $95.56 | $95.56 | +0.42% | $100.56 | 5.23% | None | `VCP` | Unava | Unava | Unava | NO (EARLY) | 43.4 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 108 | `KTOS` | $32.94 | $32.47 | $32.47 | -1.43% | $26.60 | 18.08% | None | `IDLE` | Unava | Unava | Unava | NO (EARLY) | 32.6 | `REJECTED`(EXCESSIVE_STOP_RISK, NO_TECHNICAL_SETUP) |
| 109 | `LAES` | $3.38 | $3.39 | $3.39 | +0.30% | $4.29 | 26.55% | None | `IDLE` | Unava | Unava | Unava | NO (EARLY) | 40.0 | `REJECTED`(EXCESSIVE_STOP_RISK, WIDE_SPREAD) |
| 110 | `LIN` | $508.21 | $508.04 | $508.04 | -0.03% | $492.74 | 3.01% | None | `VCP` | Avail | Avail | Avail | NO (EARLY) | 38.0 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 111 | `LLY` | $1369.54 | $1370.01 | $1370.01 | +0.04% | $1475.25 | 7.68% | None | `VCP` | Avail | Avail | Avail | NO (EARLY) | 45.9 | `WAIT` |
| 112 | `LMT` | $618.63 | $601.08 | $601.08 | -2.84% | $628.76 | 4.61% | None | `VCP` | Avail | Avail | Avail | NO (EARLY) | 46.4 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 113 | `LOW` | $228.32 | $236.21 | $236.21 | +3.46% | $243.48 | 3.08% | None | `IDLE` | Avail | Unava | Unava | YES (LATE) | 17.9 | `REJECTED`(INSUFFICIENT_REMAINING_RR) |
| 114 | `LRCX` | $177.90 | $175.02 | $175.02 | -1.62% | $171.53 | 1.99% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 39.8 | `REJECTED`(INSUFFICIENT_REMAINING_RR, EXCESSIVE_STOP_RISK) |
| 115 | `LUNR` | $9.87 | $9.71 | $9.71 | -1.62% | $8.01 | 17.56% | None | `IDLE` | Unava | Unava | Unava | NO (EARLY) | 33.5 | `REJECTED`(INSUFFICIENT_REMAINING_RR, EXCESSIVE_STOP_RISK) |
| 116 | `LVS` | $36.90 | $40.94 | $40.94 | +10.95% | $34.82 | 14.95% | None | `IDLE` | Unava | Unava | Unava | NO (EARLY) | 25.8 | `REJECTED`(NO_TECHNICAL_SETUP) |
| 117 | `MA` | $663.44 | $663.18 | $663.18 | -0.04% | $681.99 | 2.84% | None | `VCP` | Avail | Avail | Avail | NO (EARLY) | 47.2 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 118 | `MAR` | $421.37 | $422.11 | $422.11 | +0.18% | $433.30 | 2.65% | None | `VCP` | Avail | Avail | Avail | NO (EARLY) | 50.9 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 119 | `MARA` | $5.07 | $5.02 | $5.02 | -0.99% | $4.42 | 11.95% | None | `IDLE` | Unava | Unava | Unava | NO (EARLY) | 34.2 | `REJECTED`(EXCESSIVE_STOP_RISK, NO_TECHNICAL_SETUP) |
| 120 | `MBLY` | $4.27 | $4.26 | $4.26 | -0.23% | $4.17 | 2.11% | None | `IDLE` | Unava | Unava | Unava | NO (EARLY) | 31.6 | `REJECTED`(EXCESSIVE_STOP_RISK, WIDE_SPREAD) |
| 121 | `MCD` | $283.33 | $283.20 | $283.20 | -0.05% | $286.66 | 1.22% | None | `VCP` | Avail | Unava | Unava | NO (EARLY) | 43.7 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 122 | `MCK` | $1081.55 | $1000.86 | $1000.86 | -7.46% | $1118.01 | 11.71% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 38.2 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 123 | `MDLZ` | $65.37 | $65.97 | $65.97 | +0.92% | $61.51 | 6.76% | None | `VCP` | Unava | Unava | Unava | NO (EARLY) | 35.2 | `WAIT` |
| 124 | `MDT` | $89.88 | $90.41 | $90.41 | +0.59% | $89.64 | 0.85% | None | `IDLE` | Unava | Unava | Unava | NO (EARLY) | 22.7 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 125 | `MELI` | $1420.26 | $1411.16 | $1411.16 | -0.64% | $1333.54 | 5.50% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 39.8 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 126 | `META` | $649.56 | $639.32 | $639.32 | -1.58% | $688.00 | 7.61% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 40.9 | `REJECTED`(NO_TECHNICAL_SETUP) |
| 127 | `MO` | $77.32 | $77.66 | $77.66 | +0.44% | $79.87 | 2.85% | None | `VCP` | Unava | Unava | Unava | NO (EARLY) | 38.1 | `REJECTED`(INSUFFICIENT_REMAINING_RR) |
| 128 | `MRK` | $139.48 | $139.87 | $139.87 | +0.28% | $131.36 | 6.08% | None | `IDLE` | Avail | Avail | Unava | NO (EARLY) | 30.5 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 129 | `MRNA` | $238.63 | $235.20 | $235.20 | -1.44% | $271.39 | 15.39% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 37.4 | `REJECTED`(INSUFFICIENT_REMAINING_RR, EXCESSIVE_STOP_RISK) |
| 130 | `MRVL` | $145.18 | $142.41 | $142.41 | -1.91% | $117.80 | 17.28% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 39.8 | `REJECTED`(INSUFFICIENT_REMAINING_RR, EXCESSIVE_STOP_RISK) |
| 131 | `MS` | $162.38 | $162.00 | $162.00 | -0.23% | $160.66 | 0.83% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 34.3 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 132 | `MSFT` | $441.51 | $436.75 | $436.75 | -1.08% | $435.70 | 0.24% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 40.9 | `APPROACHING` |
| 133 | `MSTR` | $64.29 | $62.96 | $62.96 | -2.07% | $60.13 | 4.50% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 39.8 | `REJECTED`(INSUFFICIENT_REMAINING_RR, EXCESSIVE_STOP_RISK) |
| 134 | `MU` | $709.96 | $701.77 | $701.77 | -1.15% | $548.13 | 21.89% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 47.3 | `REJECTED`(EXCESSIVE_STOP_RISK, NO_TECHNICAL_SETUP) |
| 135 | `NCLH` | $18.75 | $18.92 | $18.92 | +0.91% | $19.60 | 3.59% | None | `IDLE` | Unava | Unava | Unava | NO (EARLY) | 41.1 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 136 | `NEE` | $82.42 | $82.64 | $82.64 | +0.26% | $78.64 | 4.84% | None | `VCP` | Unava | Unava | Unava | NO (EARLY) | 35.2 | `APPROACHING` |
| 137 | `NEM` | $107.50 | $108.53 | $108.53 | +0.96% | $93.90 | 13.48% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 32.5 | `REJECTED`(NO_TECHNICAL_SETUP) |
| 138 | `NET` | $330.90 | $336.00 | $336.00 | +1.54% | $265.74 | 20.91% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 31.8 | `REJECTED`(INSUFFICIENT_REMAINING_RR, EXCESSIVE_STOP_RISK) |
| 139 | `NFLX` | $60.00 | $59.38 | $59.38 | -1.03% | $56.56 | 4.75% | None | `IDLE` | Unava | Unava | Unava | NO (EARLY) | 33.5 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 140 | `NKE` | $34.09 | $33.92 | $33.92 | -0.50% | $32.89 | 3.04% | None | `IDLE` | Unava | Unava | Unava | NO (EARLY) | 27.2 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 141 | `NOC` | $574.05 | $588.50 | $588.50 | +2.52% | $596.03 | 1.28% | None | `VCP` | Avail | Avail | Avail | YES (LATE) | 29.6 | `REJECTED`(INSUFFICIENT_REMAINING_RR) |
| 142 | `NOW` | $79.95 | $78.70 | $78.70 | -1.56% | $75.48 | 4.09% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 38.9 | `REJECTED`(EXCESSIVE_STOP_RISK) |
| 143 | `NRG` | $98.22 | $99.82 | $99.82 | +1.63% | $86.75 | 13.09% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 31.8 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 144 | `NVDA` | $125.44 | $123.87 | $123.87 | -1.25% | $123.88 | -0.01% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 38.9 | `REJECTED`(EXCESSIVE_STOP_RISK) |
| 145 | `NVO` | $40.56 | $40.92 | $40.92 | +0.89% | $43.24 | 5.67% | None | `VCP` | Unava | Unava | Unava | NO (EARLY) | 52.0 | `WAIT` |
| 146 | `NXT` | $68.27 | $74.11 | $74.11 | +8.55% | $63.16 | 14.78% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 29.8 | `REJECTED`(INSUFFICIENT_REMAINING_RR, EXCESSIVE_STOP_RISK) |
| 147 | `OKLO` | $18.40 | $17.97 | $17.97 | -2.34% | $17.28 | 3.84% | None | `IDLE` | Unava | Unava | Unava | NO (EARLY) | 33.5 | `REJECTED`(INSUFFICIENT_REMAINING_RR, EXCESSIVE_STOP_RISK) |
| 148 | `OKTA` | $196.25 | $205.61 | $205.61 | +4.77% | $166.80 | 18.88% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 29.7 | `REJECTED`(EXCESSIVE_STOP_RISK, NO_TECHNICAL_SETUP) |
| 149 | `ORCL` | $96.86 | $94.37 | $94.37 | -2.57% | $92.27 | 2.23% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 38.9 | `REJECTED`(EXCESSIVE_STOP_RISK) |
| 150 | `PANW` | $439.18 | $433.97 | $433.97 | -1.19% | $481.24 | 10.89% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 38.2 | `REJECTED`(INSUFFICIENT_REMAINING_RR, EXCESSIVE_STOP_RISK) |
| 151 | `PEP` | $134.19 | $134.50 | $134.50 | +0.23% | $135.80 | -0.97% | None | `VCP` | Avail | Unava | Unava | NO (EARLY) | 36.1 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 152 | `PG` | $173.72 | $176.80 | $176.80 | +1.77% | $178.24 | 0.81% | None | `VCP` | Unava | Unava | Unava | YES (LATE) | 27.8 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 153 | `PH` | $924.05 | $966.00 | $966.00 | +4.54% | $865.84 | 10.37% | None | `VCP` | Avail | Avail | Avail | NO (EARLY) | 38.8 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 154 | `PL` | $12.40 | $10.35 | $10.35 | -16.57% | $9.71 | 6.18% | None | `IDLE` | Unava | Unava | Unava | YES (EXHAUSTED) | 0.0 | `REJECTED`(LATE_CHASE / MOVE_EXHAUSTED, INSUFFICIENT_REMAINING_RR) |
| 155 | `PLTR` | $180.95 | $176.85 | $176.85 | -2.27% | $142.28 | 19.55% | None | `IDLE` | Avail | Avail | Avail | YES (DEVELOPING) | 24.1 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 156 | `PLUG` | $1.06 | $1.04 | $1.04 | -1.89% | $0.83 | 20.19% | None | `IDLE` | Unava | Unava | Unava | NO (EARLY) | 32.6 | `REJECTED`(EXCESSIVE_STOP_RISK, NO_TECHNICAL_SETUP) |
| 157 | `PM` | $181.87 | $187.99 | $187.99 | +3.37% | $179.32 | 4.61% | None | `VCP` | Avail | Avail | Avail | NO (EARLY) | 38.7 | `APPROACHING` |
| 158 | `PYPL` | $54.55 | $54.24 | $54.24 | -0.56% | $54.34 | -0.18% | None | `VCP` | Unava | Unava | Unava | NO (EARLY) | 37.2 | `REJECTED`(INSUFFICIENT_REMAINING_RR) |
| 159 | `QBTS` | $9.23 | $8.96 | $8.96 | -2.92% | $6.08 | 32.20% | None | `IDLE` | Unava | Unava | Unava | NO (EARLY) | 33.5 | `REJECTED`(INSUFFICIENT_REMAINING_RR, EXCESSIVE_STOP_RISK) |
| 160 | `QCOM` | $151.93 | $150.12 | $150.12 | -1.19% | $149.13 | 0.66% | None | `IDLE` | Unava | Unava | Unava | NO (EARLY) | 28.2 | `REJECTED`(INSUFFICIENT_REMAINING_RR, EXCESSIVE_STOP_RISK) |
| 161 | `QUBT` | $5.53 | $5.38 | $5.38 | -2.71% | $3.98 | 26.02% | None | `IDLE` | Unava | Unava | Unava | NO (EARLY) | 32.6 | `REJECTED`(EXCESSIVE_STOP_RISK, NO_TECHNICAL_SETUP) |
| 162 | `RBRK` | $105.13 | $108.27 | $108.27 | +2.99% | $96.94 | 10.46% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 29.0 | `REJECTED`(INSUFFICIENT_REMAINING_RR, EXCESSIVE_STOP_RISK) |
| 163 | `RCL` | $326.52 | $331.64 | $331.64 | +1.57% | $345.81 | 4.27% | None | `IDLE` | Avail | Avail | Avail | YES (DEVELOPING) | 30.5 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 164 | `REGN` | $1035.78 | $993.00 | $993.00 | -4.13% | $1068.00 | 7.55% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 38.2 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 165 | `REYN` | $24.43 | $22.64 | $22.64 | -7.33% | $26.53 | 17.18% | None | `IDLE` | Unava | Unava | Unava | NO (EARLY) | 31.9 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 166 | `RGTI` | $10.67 | $10.38 | $10.38 | -2.72% | $6.87 | 33.81% | None | `IDLE` | Unava | Unava | Unava | NO (EARLY) | 33.5 | `REJECTED`(INSUFFICIENT_REMAINING_RR, EXCESSIVE_STOP_RISK) |
| 167 | `RIOT` | $17.80 | $17.52 | $17.52 | -1.54% | $14.88 | 15.04% | None | `IDLE` | Unava | Unava | Unava | NO (EARLY) | 35.5 | `REJECTED`(INSUFFICIENT_REMAINING_RR, EXCESSIVE_STOP_RISK) |
| 168 | `RIVN` | $11.02 | $10.86 | $10.86 | -1.41% | $10.28 | 5.30% | None | `IDLE` | Unava | Unava | Unava | NO (EARLY) | 32.6 | `REJECTED`(EXCESSIVE_STOP_RISK, NO_TECHNICAL_SETUP) |
| 169 | `RKLB` | $56.62 | $55.37 | $55.37 | -2.21% | $42.12 | 23.93% | None | `IDLE` | Avail | Avail | Unava | NO (EARLY) | 37.6 | `REJECTED`(EXCESSIVE_STOP_RISK, NO_TECHNICAL_SETUP) |
| 170 | `ROK` | $384.48 | $398.12 | $398.12 | +3.55% | $360.47 | 9.46% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 29.8 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 171 | `RTX` | $204.75 | $205.95 | $205.95 | +0.59% | $205.62 | -0.16% | None | `VCP` | Unava | Unava | Unava | NO (EARLY) | 45.6 | `REJECTED`(INSUFFICIENT_REMAINING_RR) |
| 172 | `RUN` | $7.12 | $7.03 | $7.03 | -1.26% | $6.40 | 8.96% | None | `IDLE` | Unava | Unava | Unava | NO (EARLY) | 33.5 | `REJECTED`(INSUFFICIENT_REMAINING_RR, EXCESSIVE_STOP_RISK) |
| 173 | `S` | $31.92 | $31.27 | $31.27 | -2.04% | $34.19 | 9.34% | None | `IDLE` | Unava | Unava | Unava | NO (EARLY) | 31.9 | `REJECTED`(INSUFFICIENT_REMAINING_RR, EXCESSIVE_STOP_RISK) |
| 174 | `SBUX` | $104.18 | $104.04 | $104.04 | -0.13% | $98.63 | 5.20% | None | `VCP` | Avail | Unava | Unava | NO (EARLY) | 40.5 | `WAIT` |
| 175 | `SCCO` | $144.19 | $150.10 | $150.10 | +4.10% | $130.30 | 13.19% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 29.8 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 176 | `SCHW` | $92.44 | $93.51 | $93.51 | +1.16% | $87.37 | 6.57% | None | `VCP` | Avail | Unava | Unava | NO (EARLY) | 36.1 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 177 | `SLV` | $39.28 | $39.25 | $39.25 | -0.08% | $34.48 | 12.15% | None | `IDLE` | Unava | Unava | Unava | NO (EARLY) | 23.5 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 178 | `SMCI` | $22.37 | $21.91 | $21.91 | -2.06% | $20.76 | 5.25% | None | `IDLE` | Unava | Unava | Unava | NO (EARLY) | 32.6 | `REJECTED`(EXCESSIVE_STOP_RISK, NO_TECHNICAL_SETUP) |
| 179 | `SMR` | $2.77 | $2.74 | $2.74 | -1.08% | $2.73 | 0.18% | None | `IDLE` | Unava | Unava | Unava | NO (EARLY) | 38.7 | `REJECTED`(EXCESSIVE_STOP_RISK, WIDE_SPREAD) |
| 180 | `SNDK` | $85.45 | $83.48 | $83.48 | -2.31% | $67.02 | 19.72% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 40.5 | `REJECTED`(EXCESSIVE_STOP_RISK, NO_TECHNICAL_SETUP) |
| 181 | `SNOW` | $279.45 | $274.43 | $274.43 | -1.80% | $251.08 | 8.51% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 39.0 | `REJECTED`(INSUFFICIENT_REMAINING_RR, EXCESSIVE_STOP_RISK) |
| 182 | `SNPS` | $442.21 | $449.67 | $449.67 | +1.69% | $388.69 | 13.56% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 31.8 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 183 | `SO` | $93.97 | $93.24 | $93.24 | -0.78% | $97.02 | 4.05% | None | `VCP` | Unava | Unava | Unava | NO (EARLY) | 40.9 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 184 | `SOFI` | $12.65 | $12.49 | $12.49 | -1.30% | $11.95 | 4.32% | None | `IDLE` | Unava | Unava | Unava | NO (EARLY) | 41.0 | `REJECTED`(EXCESSIVE_STOP_RISK) |
| 185 | `SPCX` | $139.21 | $136.24 | $136.24 | -2.13% | $147.29 | 8.11% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 36.5 | `REJECTED`(EXCESSIVE_STOP_RISK, NO_TECHNICAL_SETUP) |
| 186 | `SPGI` | $460.76 | $475.00 | $475.00 | +3.09% | $485.99 | 2.31% | None | `VCP` | Avail | Avail | Avail | YES (LATE) | 32.1 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 187 | `STX` | $504.86 | $496.26 | $496.26 | -1.70% | $432.04 | 12.94% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 38.9 | `REJECTED`(EXCESSIVE_STOP_RISK, NO_TECHNICAL_SETUP) |
| 188 | `SYK` | $295.00 | $295.47 | $295.47 | +0.16% | $294.52 | 0.32% | None | `IDLE` | Avail | Unava | Unava | NO (EARLY) | 21.8 | `REJECTED`(INSUFFICIENT_REMAINING_RR) |
| 189 | `SYM` | $31.95 | $32.07 | $32.07 | +0.38% | $30.32 | 5.44% | None | `IDLE` | Avail | Unava | Unava | NO (EARLY) | 27.8 | `REJECTED`(EXCESSIVE_STOP_RISK, NO_TECHNICAL_SETUP) |
| 190 | `T` | $22.46 | $22.45 | $22.45 | -0.04% | $23.68 | 5.48% | None | `VCP` | Unava | Unava | Unava | NO (EARLY) | 38.8 | `WAIT` |
| 191 | `TENB` | $53.35 | $54.99 | $54.99 | +3.07% | $58.43 | 6.26% | None | `IDLE` | Avail | Unava | Unava | YES (DEVELOPING) | 27.8 | `REJECTED`(INSUFFICIENT_REMAINING_RR, EXCESSIVE_STOP_RISK) |
| 192 | `TER` | $211.26 | $206.00 | $206.00 | -2.49% | $190.91 | 7.33% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 39.8 | `REJECTED`(INSUFFICIENT_REMAINING_RR, EXCESSIVE_STOP_RISK) |
| 193 | `TJX` | $132.99 | $140.46 | $140.46 | +5.62% | $132.37 | 5.76% | None | `VCP` | Avail | Avail | Unava | NO (EARLY) | 35.8 | `WATCH` |
| 194 | `TLN` | $358.08 | $361.42 | $361.42 | +0.93% | $400.71 | 10.87% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 48.2 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 195 | `TMUS` | $161.49 | $165.07 | $165.07 | +2.22% | $157.87 | 4.36% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 29.0 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 196 | `TRGP` | $307.42 | $280.00 | $280.00 | -8.92% | $272.98 | 2.51% | None | `IDLE` | Unava | Unava | Unava | YES (EXHAUSTED) | 0.0 | `REJECTED`(LATE_CHASE / MOVE_EXHAUSTED, INSUFFICIENT_REMAINING_RR) |
| 197 | `TSLA` | $347.77 | $340.26 | $340.26 | -2.16% | $343.60 | -0.98% | None | `IDLE` | Unava | Unava | Unava | NO (EARLY) | 32.7 | `REJECTED`(INSUFFICIENT_REMAINING_RR, EXCESSIVE_STOP_RISK) |
| 198 | `TSM` | $324.30 | $320.73 | $320.73 | -1.10% | $318.48 | 0.70% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 39.8 | `REJECTED`(INSUFFICIENT_REMAINING_RR, EXCESSIVE_STOP_RISK) |
| 199 | `TTWO` | $225.81 | $224.24 | $224.24 | -0.69% | $244.81 | 9.17% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 38.1 | `REJECTED`(NO_TECHNICAL_SETUP) |
| 200 | `U` | $52.48 | $51.24 | $51.24 | -2.35% | $56.21 | 9.70% | None | `IDLE` | Avail | Unava | Unava | NO (EARLY) | 35.5 | `REJECTED`(INSUFFICIENT_REMAINING_RR, EXCESSIVE_STOP_RISK) |
| 201 | `UBER` | $60.54 | $60.00 | $60.00 | -0.89% | $59.79 | 0.35% | None | `IDLE` | Unava | Unava | Unava | NO (EARLY) | 32.6 | `APPROACHING` |
| 202 | `UNH` | $346.04 | $346.03 | $346.03 | -0.00% | $319.13 | 7.77% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 29.8 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 203 | `V` | $430.47 | $429.50 | $429.50 | -0.23% | $442.23 | 2.96% | None | `VCP` | Avail | Avail | Avail | NO (EARLY) | 47.9 | `APPROACHING` |
| 204 | `VKTX` | $40.41 | $39.25 | $39.25 | -2.86% | $41.65 | 6.10% | None | `IDLE` | Unava | Unava | Unava | NO (EARLY) | 26.6 | `REJECTED`(INSUFFICIENT_REMAINING_RR, EXCESSIVE_STOP_RISK) |
| 205 | `VRT` | $170.45 | $166.50 | $166.50 | -2.32% | $160.03 | 3.89% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 38.9 | `REJECTED`(EXCESSIVE_STOP_RISK) |
| 206 | `VRTX` | $524.67 | $536.49 | $536.49 | +2.25% | $499.50 | 6.89% | None | `VCP` | Avail | Avail | Avail | NO (EARLY) | 38.0 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 207 | `VST` | $131.64 | $131.02 | $131.02 | -0.47% | $114.85 | 12.34% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 36.3 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 208 | `VZ` | $48.02 | $48.10 | $48.10 | +0.18% | $49.56 | 3.04% | None | `IDLE` | Unava | Unava | Unava | NO (EARLY) | 35.6 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 209 | `WDC` | $296.76 | $290.41 | $290.41 | -2.14% | $244.77 | 15.72% | None | `IDLE` | Avail | Avail | Avail | NO (EARLY) | 38.9 | `REJECTED`(EXCESSIVE_STOP_RISK, NO_TECHNICAL_SETUP) |
| 210 | `WFC` | $76.82 | $80.19 | $80.19 | +4.39% | $75.54 | 5.80% | None | `IDLE` | Avail | Unava | Unava | NO (EARLY) | 27.1 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 211 | `WKC` | $35.45 | $35.84 | $35.84 | +1.10% | $34.62 | 3.40% | None | `IDLE` | Unava | Unava | Unava | NO (EARLY) | 24.6 | `APPROACHING` |
| 212 | `WMT` | $124.63 | $126.33 | $126.33 | +1.36% | $133.19 | 5.43% | None | `VCP` | Unava | Unava | Unava | YES (DEVELOPING) | 26.7 | `REJECTED`(INSUFFICIENT_REMAINING_RR) |
| 213 | `XOM` | $161.01 | $158.03 | $158.03 | -1.85% | $156.67 | 0.86% | None | `VCP` | Unava | Unava | Unava | YES (DEVELOPING) | 24.0 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 214 | `XYZ` | $73.69 | $72.64 | $72.64 | -1.43% | $69.42 | 4.43% | None | `IDLE` | Avail | Unava | Unava | NO (EARLY) | 37.1 | `REJECTED`(INSUFFICIENT_REMAINING_RR, WIDE_SPREAD) |
| 215 | `ZS` | $262.12 | $283.31 | $283.31 | +8.08% | $309.58 | 9.27% | None | `IDLE` | Avail | Avail | Avail | YES (LATE) | 17.1 | `REJECTED`(INSUFFICIENT_REMAINING_RR, EXCESSIVE_STOP_RISK) |
