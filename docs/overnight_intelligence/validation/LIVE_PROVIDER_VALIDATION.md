# Live Provider Connectivity & Data Integrity Validation (`LIVE_PROVIDER_VALIDATION.md`)

- **Validation Branch:** `feature/overnight-premarket-intelligence` (branched from `main` @ `d7b613a`)
- **Validation Timestamp:** `2026-12-12 17:11–17:18 UTC` (`2026-12-12 12:11–12:18 EST` | `2026-12-13 01:11–01:18 SGT`)
- **Market Session During Live Probe:** **`CLOSED`** (Saturday US equity weekend — **weekday 04:00–09:30 ET live pre-market tick freshness has NOT yet been verified live**)
- **Mode:** Strictly read-only live API probes (zero mock substitution; zero order endpoints; zero Telegram dispatches; all credentials redacted)

---

## 1. Executive Summary Matrix

| Provider | Credentials in `.env` | SDK / Transport | Live Connection Status | Actual Quote Availability | Extended-Hours Availability | Actual L1 Bid/Ask Availability | Pre-Market Volume Availability | News Availability | Critical Defects / Limitations Found |
|---|---|---|---|---|---|---|---|---|---|
| **Alpaca (as-wired default)** | Present (via `OPTIONS_ALPACA_*` fallback) | REST (`requests`) | **FAIL — `HTTP 400`** | **0 / 215** (broken) | Broken | Broken | Broken | HTTP 200 (separate endpoint) | **CRITICAL BUG (`alpaca_provider.py:53-58`):** Inherits `OPTIONS_ALPACA_DATA_FEED=indicative` from `.env`, causing `/v2/stocks/snapshots?feed=indicative` to return `HTTP 400 {"message":"invalid feed: indicative"}`. |
| **Alpaca (`feed=iex`, explicit)** | Present | REST (`requests`, 50-sym batches) | **PASS — `HTTP 200`** (5/5 batches) | **215 / 215** (`last_price` + `prev_close`) | Regular/after-hours last trade (`iex` only ~2–3% US vol) | **137 / 215** `AVAILABLE`; **78 / 215** `PARTIAL` (`None`) | Observed on `dailyBar.v` (`regular_volume` on weekend; **unverified live in 04:00–09:30 ET**) | **PASS — `HTTP 200`** (`/v1beta1/news`, 12 live `NVDA` articles) | **HIGH BUG (`alpaca_provider.py:239-242`):** `fetch_intraday_bars()` omits `sort=desc`, returning **3-day-stale oldest bars (`2026-12-09`)** instead of latest bars! Also weekend/post-close IEX spreads are severely wide (`134 / 137` books > `0.50%`, e.g., `AAPL 9.65%`, `SPY 5.78%`). |
| **Alpaca (`feed=overnight`, explicit)** | Present | REST (`requests`, 50-sym batches) | **PASS — `HTTP 200`** | **215 / 215** | **Yes** (BOATS overnight `dailyBar` + `latestQuote`) | Returned when BOATS quotes present | Observed when traded | N/A | Works on free tier; `alpaca_provider.py:134` only auto-switches `iex → overnight` during `SessionPhase.OVERNIGHT` (`20:00–04:00 ET`), not during `PREMARKET`. |
| **Alpaca (`feed=sip`, explicit)** | Present (free tier) | REST (`requests`) | **BLOCKED — `HTTP 403`** | Unavailable | Unavailable | Unavailable | Unavailable | N/A | Returns `HTTP 403 {"message":"subscription does not permit querying recent SIP data"}` (requires paid ~$99/mo Alpaca Algo Trader Plus subscription). |
| **Finnhub** | **Missing** (`FINNHUB_API_KEY` unset) | REST (`requests`) | **UNCONFIGURED** | `UNAVAILABLE` (cleanly handled) | Not live-tested | Never provided by free `/quote` (`None` by design) | Never provided by free `/quote` (`None` by design) | **UNCONFIGURED** (cannot live-test without key) | `finnhub_provider.py:39` returns clean `UNAVAILABLE` / `[]` with zero fabrication, but primary configured news source (`news_providers: ["finnhub", "alpaca", "longbridge"]`) is inactive until `FINNHUB_API_KEY` is added to `.env`. |
| **Longbridge** | **Missing** (`LONGBRIDGE_*` unset) | `longbridge` SDK (**not installed** in `venv`) | **UNCONFIGURED** | `UNAVAILABLE` (cleanly handled) | Not live-tested | Not live-tested | Not live-tested | **UNCONFIGURED** (also `ContentContext` never auto-instantiated) | `longbridge_provider.py:59-81` degrades cleanly to `UNAVAILABLE`. **Code gap (`longbridge_provider.py:201`):** `fetch_company_news()` returns `[]` whenever `_content_ctx` isn't manually injected — never initializes `ContentContext(cfg)`. |
| **Yahoo Finance (Fallback)** | No key needed | `yfinance` | **PASS** (daily OHLCV: **215 / 215**) | Regular close / OHLCV only | Unreliable / unsupported for L1 | Explicitly `None` (`allow_synthetic_fallback=False`) | Explicitly `None` | Not used | Verified `yfinance_fallback.py:50` passes `allow_synthetic_fallback=False` — zero synthetic bid/ask or volume fabrication. |

---

## 2. Detailed Live Probe Evidence

### 2.1 Alpaca Data API (`AlpacaMarketNewsProvider`)

#### A. Default Instantiation Failure (`CRITICAL`)
- **File & Lines:** [`alpaca_provider.py:53-58`](file:///Users/naveenallaparthi/github/breakout-scanner/breakout_scanner/overnight_intelligence/providers/alpaca_provider.py#L53-L58)
- **Root Cause:**
  ```python
  self.feed = (
      feed
      or os.getenv("ALPACA_DATA_FEED")
      or os.getenv("OPTIONS_ALPACA_DATA_FEED")
      or "iex"
  ).strip().lower()
  ```
  The repository `.env` sets `OPTIONS_ALPACA_DATA_FEED=indicative` (a valid feed ONLY for Alpaca's options API, NOT US equities). When `AlpacaMarketNewsProvider()` is instantiated without an explicit `feed=` argument (or if YAML `alpaca_feed` is omitted), it inherits `indicative`.
- **Observed Live Response:**
  - Endpoint: `GET https://data.alpaca.markets/v2/stocks/snapshots?symbols=AAPL,NVDA,MSFT,SPY,QQQ&feed=indicative`
  - Status: **`HTTP 400`**
  - Body: `{"message":"invalid feed: indicative"}`
- **Impact:** Complete quote blackout unless `feed="iex"` is explicitly passed (note: `OvernightIntelligenceConfig` YAML passes `alpaca_feed: "iex"`, which masks the bug inside `OvernightIntelligenceEngine`, but any direct instantiation of `AlpacaMarketNewsProvider()` breaks immediately).

#### B. Explicit `feed=iex` Snapshot Probe (5 Batches × 50 Symbols = 215 US Equities)
- **Batch Connectivity:** All 5 batches returned **`HTTP 200`** in <2 seconds total:
  - Batch 0 (`50` syms, starting `AAPL`): `HTTP 200`
  - Batch 1 (`50` syms, starting `GILD`): `HTTP 200`
  - Batch 2 (`50` syms, starting `OKLO`): `HTTP 200`
  - Batch 3 (`50` syms, starting `SOFI`): `HTTP 200`
  - Batch 4 (`15` syms, starting `WFC`): `HTTP 200`
- **Sample Live Snapshots Observed (Saturday `2026-12-12 17:11 UTC` — Friday Dec 11 Close/After-Hours State):**
  - `AAPL`: `quote_status=AVAILABLE`, `prev_close=341.34`, `last_price=339.27`, `bid=324.20`, `ask=358.83` (**spread = `9.65%`**), quote timestamp `2026-12-11T21:00:00Z`–`21:45:01Z`
  - `NVDA`: `quote_status=PARTIAL`, `prev_close=125.44`, `last_price=127.97`, `bid=None`, `ask=None` (IEX book empty post-close)
  - `MSFT`: `quote_status=PARTIAL`, `bid=None`, `ask=None`
  - `SPY`: `quote_status=AVAILABLE`, `prev_close=703.47`, `last_price=705.85`, `bid=688.90`, `ask=731.16` (**spread = `5.78%`**)
  - `QQQ`: `quote_status=AVAILABLE`, spread = `0.0109%`
- **Watchlist-Wide Book Quality (215 stocks on weekend IEX):**
  - `215 / 215` returned `last_price` and `prev_close`.
  - `137 / 215` returned non-zero `bid` and `ask` (`quote_status=AVAILABLE`); **`134 / 137` (`97.8%`) exceeded `max_spread_pct = 0.50%`** due to thin weekend/post-close IEX resting orders. Only **`3 / 215`** had `spread <= 0.50%`.
  - `78 / 215` returned `bid=None, ask=None` (`quote_status=PARTIAL`).
- **Feed Scope & Pricing Limitation:** Free `feed=iex` reflects the IEX exchange only (~2–3% of consolidated US volume) and carries wide spreads in thin extended-hours books. `feed=sip` returned **`HTTP 403`** (`subscription does not permit querying recent SIP data`).

#### C. Explicit `feed=overnight` Snapshot Probe
- **Observed Live Response:** **`HTTP 200`** across all 215 stocks (`215 / 215` populated `overnight_price` from BOATS overnight feed on free tier).
- **Wiring Gap:** `alpaca_provider.py:134` only requests `feed=overnight` during `SessionPhase.OVERNIGHT` (`20:00–04:00 ET`). During `SessionPhase.PREMARKET` (`04:00–09:30 ET`), it requests `feed=iex` only and therefore leaves `overnight_price = None` unless a separate overnight query is merged.

#### D. Alpaca Intraday Bars Defect (`HIGH`)
- **File & Lines:** [`alpaca_provider.py:228-262`](file:///Users/naveenallaparthi/github/breakout-scanner/breakout_scanner/overnight_intelligence/providers/alpaca_provider.py#L228-L262)
- **Observed Live Output:** `fetch_intraday_bars("NVDA", interval="5m", lookback_bars=10)` returned `10` rows whose latest timestamp was **`2026-12-09 18:00:00+00:00`** (3 days old!) instead of Friday `2026-12-11`!
- **Root Cause:** Line `241` passes `{"timeframe": tf, "start": start_utc, "limit": lookback_bars, "feed": self.feed, "adjustment": "raw"}` **without `"sort": "desc"`**. Alpaca's `/v2/stocks/{symbol}/bars` defaults to `sort=asc`, so `limit=10` returns the **oldest** 10 bars starting 3 days ago and truncates all recent bars.
- **Impact:** Any call to `compute_intraday_vwap()` or `evaluate_market_open_confirmation()` backed by `AlpacaMarketNewsProvider.fetch_intraday_bars()` would calculate VWAP and Opening Range Breakout (ORB) on **3-day-old bars**!

#### E. Alpaca News Probe (`/v1beta1/news`)
- **Observed Live Response:** **`HTTP 200`**
- **Sample Output (`NVDA`, 36h lookback):** Returned **12 live articles** (`source: fiscal.ai`, published `2026-12-11` to `2026-12-12`).
- **Full Dry-Run News Capture:** Across 40 pre-screened promising watchlist symbols, Alpaca News returned live timestamped articles for **`26 / 40`** symbols (e.g., `CAT` JPMorgan price target adjustment, `CEG` Goldman Sachs price target adjustment, `BAC` leadership announcement) with zero rate-limit (`HTTP 429`) errors.

#### F. Missing `.env` Loading in Standalone Provider Imports (`MEDIUM`)
- Neither `alpaca_provider.py`, `finnhub_provider.py`, `longbridge_provider.py`, nor `premarket_scan.py` calls `load_dotenv()`. `premarket_scan.py` only loads `.env` indirectly as a side-effect of importing `breakout_scanner.secrets`. Direct imports of provider classes in scripts or cron jobs without `load_dotenv()` silently see `is_configured() == False`.

---

### 2.2 Finnhub (`FinnhubNewsProvider`) — **Updated Live Verification (`2026-12-12 18:02 UTC` / `2026-12-13 02:02 SGT`)**
- **File:** [`finnhub_provider.py`](file:///Users/naveenallaparthi/github/breakout-scanner/breakout_scanner/overnight_intelligence/providers/finnhub_provider.py)
- **Live Status:** **CONNECTED — `HTTP 200` ✅** (`FINNHUB_API_KEY` provisioned in `.env` and auto-loaded via `load_dotenv()`).
- **Verified Live Probe Output:**
  - **Company News (`GET /api/v1/company-news`, `NVDA`, 72h):** **`HTTP 200`** — **`249` live timestamped articles** (freshest `2026-12-12T15:45:37+00:00`, within 2h of probe).
  - **Macro News (`GET /api/v1/news?category=general`, 48h):** **`HTTP 200`** — **`25` live articles** (`Reuters`, `CNBC`; freshest `2026-12-12T16:50:49+00:00`, within 70m of probe).
  - **Quotes (`GET /api/v1/quote`, `NVDA`, `AAPL`, `SPY`):** **`HTTP 200`** — `NVDA last=127.53 (prev=125.57, +1.56%)`, `AAPL last=338.65 (prev=341.43, -0.81%)`, `SPY last=705.29 (prev=703.50, +0.25%)`, timestamps `2026-12-11T21:00:00+00:00`. Honestly tagged `quote_status=PARTIAL`, `bid=None`, `ask=None` (zero fabrication).
  - **Composite News Router (`Finnhub + Alpaca`):** Live probe immediately uncovered a real bug in [`news_intelligence.py:105-110`](file:///Users/naveenallaparthi/github/breakout-scanner/breakout_scanner/overnight_intelligence/news_intelligence.py#L105-L110) where `_canonical_url()` stripped Finnhub's `?id=...` query parameter, collapsing 249 distinct articles into 1 URL (`dupes_removed=249`). **Fixed** to strip only tracking params (`utm_*`, `fbclid`, etc.) while preserving `?id=...`; re-verification confirmed `raw=257 → kept=8, dupes_removed=0`.
- **Feed Limitations (Confirmed):**
  - Free tier strictly **60 calls/min** (`_pace()` enforces `1.05s` interval).
  - `/api/v1/quote` does not supply L1 bid/ask or pre-market volume (`PARTIAL` by design).

---

### 2.3 Longbridge OpenAPI (`LongbridgeProvider`)
- **File:** [`longbridge_provider.py`](file:///Users/naveenallaparthi/github/breakout-scanner/breakout_scanner/overnight_intelligence/providers/longbridge_provider.py)
- **Live Status:** **UNCONFIGURED** (`LONGBRIDGE_APP_KEY`, `LONGBRIDGE_APP_SECRET`, `LONGBRIDGE_ACCESS_TOKEN` absent from `.env`; optional `longbridge` Python SDK is **not installed** in `venv`).
- **Verified Behavior When Unconfigured:**
  - `is_configured()` returns `False`.
  - `fetch_extended_quotes()` returns `DataStatus.UNAVAILABLE` with explicit note `"Longbridge OpenAPI credentials or 'longbridge' SDK not configured"`.
  - Zero fabricated data; zero `TradeContext` or order-routing imports.
- **Code Gaps Found During Static Inspection:**
  1. [`longbridge_provider.py:194-202`](file:///Users/naveenallaparthi/github/breakout-scanner/breakout_scanner/overnight_intelligence/providers/longbridge_provider.py#L194-L202): `fetch_company_news()` only runs if `self._content_ctx` was manually injected; unlike `_ensure_quote_ctx()`, there is no `_ensure_content_ctx()`, so live news via Longbridge will always return `[]`.
  2. [`longbridge_provider.py:154-156`](file:///Users/naveenallaparthi/github/breakout-scanner/breakout_scanner/overnight_intelligence/providers/longbridge_provider.py#L154-L156): Expects `bid_price` / `ask_price` attributes directly on `ctx.quote()` objects, which requires live verification against Longbridge's `SecurityQuote` schema (L1 depth may require `ctx.depth()`).

---

## 3. Rate Limits, Freshness & Unverified Live Conditions

| Check | Status | Notes |
|---|---|---|
| Alpaca 200 req/min rate limit respected | **PASS** | 215 symbols batched in 5 calls (`50/call`); 40 news calls completed with zero `HTTP 429`. |
| Stale quote detection (`>300s`) | **PARTIALLY VERIFIED** | Logic at `alpaca_provider.py:182` only marks `STALE` during `SessionPhase.PREMARKET` and `SessionPhase.REGULAR`. During `CLOSED` (weekend) or `OVERNIGHT`, stale timestamps are **not** marked `STALE`. |
| Live weekday pre-market (`04:00–09:30 ET`) quotes & pre-market volume | **NOT YET VERIFIED** | Validation executed on Saturday (`CLOSED`). Must be re-verified during a live Monday–Friday `07:30–09:15 ET` pre-market session before paper trading begins. |
| No synthetic data in new intelligence engine | **PASS** | Verified zero synthetic fallbacks (`yfinance_fallback.py:50` uses `allow_synthetic_fallback=False`; Alpaca/Finnhub/Longbridge leave missing fields `None`). |
| Secret redaction | **PASS** | No tokens, API keys, or secrets logged or printed. |
