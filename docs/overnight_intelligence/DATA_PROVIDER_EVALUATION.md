# Data Provider Evaluation — US Extended-Hours Quotes, L1 Bid/Ask & News

- **Audit Date:** 2026-12-11
- **Requirement:** Verify actual API capabilities, market coverage, licensing, pricing, and rate limits before integrating. Never fabricate missing bid/ask, spread, or extended-hours volume.

---

## 1. Side-by-Side Verified Provider Matrix

| Provider | Historical OHLCV | Pre-Market / Overnight Quotes | Actual L1 Bid/Ask | News & Catalysts | Pricing & Licensing | Rate Limits & Caps | Integration Status |
|---|---|---|---|---|---|---|---|
| **Finnhub** | Paid only (`$49.99+/mo`) | Last price via `/api/v1/quote` (no L1 book) | **No** (free `/quote` returns `c/h/l/o/pc` only) | **Excellent** (`/company-news`, `/news`, SEC filings, earnings) | **Free** personal non-commercial tier; paid from ~$49.99/mo | **60 req/min** free (30 req/sec global) | **Implemented** (`finnhub_provider.py`) — Primary News feed |
| **Alpaca Market Data** | **Yes** (7+ yrs bars) | Pre-market on `feed=iex` (free, thin ~2–3% market share) or `feed=sip` (`$99/mo`); overnight on `feed=overnight` (free BOATS) | **Yes** (batched `/v2/stocks/snapshots`, up to 50/call) | **Yes** (`GET /v1beta1/news`, Benzinga-backed) | **Free** Basic (`iex`/`overnight`); **$99/mo** Algo Trader Plus (`sip`) | **200 req/min** free (1,000 paid); 30 WS symbols free | **Implemented** (`alpaca_provider.py`) — Primary Quote feed (keys already in `.env`) |
| **Longbridge OpenAPI** | **Yes** (`QuoteContext`) | **Yes — US LV1 covers regular, pre-market, after-hours, AND overnight** (`LONGBRIDGE_ENABLE_OVERNIGHT=true`) | **Yes** (LV1 BBO / depth depending on quote card) | **Yes** (`ContentContext` news & topics) | **Free** API + US LV1 included with Longbridge OpenAPI activation | **500 symbols** subscribed (covers all 215 US tickers); **10 calls/sec**; max 5 concurrent | **Implemented Interface & SDK Adapter** (`longbridge_provider.py`) — Ready when `LONGBRIDGE_*` creds added |
| **Polygon.io** | **Yes** (2 yrs EOD free; 10+ yrs paid) | Paid only (`$199/mo` Advanced for real-time NBBO pre-market) | **Yes** (paid NBBO) | Limited vs Finnhub | Free EOD only; `$29` delayed; `$79` Dev; **`$199/mo`** real-time | 5 req/min free; unlimited paid | **Evaluated — Deferred** (too expensive vs Alpaca/Longbridge free tiers) |
| **Yahoo Finance (`yfinance`)** | **Yes** (existing 1H/1D backbone) | Unreliable / inconsistent | **No** (`FastInfo` lacks `.bid`/`.ask`) | Weak timestamps / uncategorized | Unofficial scraper (no SLA) | Undocumented 429 limits | **Retained for OHLCV + strictly non-fabricated fallback** (`yfinance_fallback.py`) |

---

## 2. Recommended Operating Configuration (User Selection A1)

1. **News Primary:** **Finnhub Free (`FINNHUB_API_KEY`)** → fallback/supplement **Alpaca Benzinga News** (already in `.env`). Two-stage watchlist scan fetches company news **only for pre-screened promising tickers** (typically 5–20 out of 215), keeping Finnhub well within its 60 req/min free limit!
2. **Extended-Hours Quotes Primary:** **Alpaca Batched Snapshots** (all 215 US tickers in **5 HTTP calls** — ~2 seconds total!).
   - **Important Transparent Limitation:** On Alpaca's free tier (`feed=iex`), pre-market volume and spreads reflect **IEX exchange only** (~2–3% of consolidated US volume). Every quote explicitly carries `feed_scope="iex"` and a warning note so the operator never confuses IEX liquidity with consolidated SIP.
   - **Recommended Zero-Cost Upgrade Path:** Activating **Longbridge OpenAPI** (`LONGBRIDGE_APP_KEY/APP_SECRET/ACCESS_TOKEN` + `pip install longbridge`) unlocks free consolidated US LV1 pre-market + overnight coverage for up to 500 symbols with zero code changes!
3. **Historical OHLCV Backbone:** Existing `YFinanceProvider` (`1h` 60d + `1d` 1y) preserved for 100% compatibility with `BreakoutEngine`.

---

## 3. Data Integrity & Timezone Guarantees

- **Zero Fabrication:** Missing bid/ask, spread, or extended-hours volume stays `None` with `DataStatus.UNAVAILABLE` / `DataStatus.PARTIAL` and applies a confidence penalty in `ranking.py`.
- **Staleness Guard:** Quotes older than `stale_quote_max_age_seconds` (default `300s`) during active pre-market/regular hours are marked `DataStatus.STALE` and rejected.
- **Timezone & Holiday Discipline:** `USMarketClock` uses `America/New_York` + `exchange_calendars` (`XNYS`) internally for holidays, DST (`EST` ↔ `EDT`), and overnight-to-next-session date attribution (`>= 20:00 ET`), while formatting every Telegram timestamp with dual `ET | SGT` (`Asia/Singapore`) labels.
