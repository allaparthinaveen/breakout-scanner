# Alpaca & Earnings Data Feasibility Probe (P2)

- **Generated (UTC):** `2026-11-29T14:13:27.985064+00:00`
- **Underlying probed:** `AAPL`
- **Configured Alpaca env:** `paper` (paper-only enforced by R5)
- **Credentials present (`OPTIONS_ALPACA_KEY_ID` / `OPTIONS_ALPACA_SECRET`):** `True`

> Every response below is recorded directly from live endpoints or marked `NOT_RUN` when credentials/inputs were not supplied. Nothing is fabricated.

---

## Five Alpaca Dimensions (Probed Separately)

### 1. Account Environment
- Endpoint: `https://paper-api.alpaca.markets/v2/account`
- HTTP status: `200` | Account status: `ACTIVE` | Account prefix: `PA` | Options level: `3`
- Error/snippet: `OK (redacted account details)`

### 2. API Authentication (Data Endpoints)
- Endpoint: `https://data.alpaca.markets/v1beta1/options/snapshots/AAPL`
- HTTP status: `200` | Authenticated: `True` | Contracts returned: `5`
- Error/snippet: `OK`

### 3. Market-Data Host (Production vs Sandbox)
- Production (`https://data.alpaca.markets`): HTTP `200`, contracts `5`
- Sandbox (`https://data.sandbox.alpaca.markets` / stream `wss://stream.data.sandbox.alpaca.markets/v1beta1/indicative`): HTTP `401`, contracts `0`, error `HTTP 401: Unauthorized`
- Overlapping symbols between prod and sandbox: `[]`

### 4. Market-Data Subscription (Basic Indicative vs Paid OPRA)
- Feed `indicative`: HTTP `200`, contracts `5`, error `None`, snippet `OK`
- Feed `opra`: HTTP `403`, contracts `0`, error `HTTP 403: Forbidden`, snippet `{"message":"OPRA agreement is not signed"}
`

### 5. Feed Quality (Exact Field Presence)
- Feed `indicative` (HTTP `200`, n=`20`): bid=20, ask=20, bid_size=20, ask_size=20, quote_ts=20, iv=0, delta=0, vega=0, oi=0
- Feed `opra` (HTTP `403`, n=`0`): bid=0, ask=0, bid_size=0, ask_size=0, quote_ts=0, iv=0, delta=0, vega=0, oi=0

---

## 6. 15-Minute Historical Restriction (Per Endpoint & Feed)

Tested symbol: `AAPL261130C00325000` at `2026-11-29T14:13:27.985064+00:00`

| Endpoint | Feed | Window | HTTP | Error / Snippet |
|---|---|---|---|---|
| `snapshots` | `indicative` | `latest` | `200` | OK |
| `quotes/latest` | `indicative` | `latest` | `200` | OK |
| `snapshots` | `opra` | `latest` | `403` | HTTP 403: Forbidden |
| `quotes/latest` | `opra` | `latest` | `403` | HTTP 403: Forbidden |
| `bars` | `default` | `last_10m` | `403` | HTTP 403: Forbidden |
| `bars` | `default` | `20m_to_60m_ago` | `200` | OK |
| `bars` | `default` | `last_5d` | `200` | OK |
| `trades` | `default` | `last_10m` | `403` | HTTP 403: Forbidden |
| `trades` | `default` | `20m_to_60m_ago` | `200` | OK |
| `trades` | `default` | `last_5d` | `200` | OK |
| `quotes` | `default` | `last_10m` | `404` | HTTP 404: Not Found |
| `quotes` | `default` | `20m_to_60m_ago` | `404` | HTTP 404: Not Found |
| `quotes` | `default` | `last_5d` | `404` | HTTP 404: Not Found |

## 7. History Depth (Feb 2024 Onward)

| Era | Symbol | Endpoint | HTTP | Records |
|---|---|---|---|---|
| `2024-Q1` | `AAPL240315C00180000` | `bars` | `200` | `5` |
| `2024-Q1` | `AAPL240315C00180000` | `trades` | `200` | `5` |
| `2024-Q1` | `AAPL240315C00180000` | `quotes` | `404` | `0` |
| `2025-Q1` | `AAPL250321C00230000` | `bars` | `200` | `5` |
| `2025-Q1` | `AAPL250321C00230000` | `trades` | `200` | `5` |
| `2025-Q1` | `AAPL250321C00230000` | `quotes` | `404` | `0` |
| `2026-Q1` | `AAPL260320C00230000` | `bars` | `200` | `5` |
| `2026-Q1` | `AAPL260320C00230000` | `trades` | `200` | `5` |
| `2026-Q1` | `AAPL260320C00230000` | `quotes` | `404` | `0` |

## 8. Rate-Limit Behaviour (Basic 200 Calls/Min)

- Burst calls: `5` | Status counts: `{'200': 5}` | First 429 at call: `None`
- First call headers: `{'x-ratelimit-limit': '200', 'x-ratelimit-remaining': '199', 'x-ratelimit-reset': '1795961633'}`
- Last call headers: `{'x-ratelimit-limit': '200', 'x-ratelimit-remaining': '199', 'x-ratelimit-reset': '1795961636'}`

## 9. Indicative vs Real Broker Quotes (10 Contracts)

**Status: `AWAITING_USER_INPUT`** — supply 10 real broker quotes via `--broker-quotes <file.json>`.

Expected JSON format:
```json
[{"symbol": "AAPL260619C00200000", "broker_bid": 4.20, "broker_ask": 4.30}]
```

## 10. Earnings-Date Source (`yfinance` vs 35 Known Reports — historical, expected list not independent)

- Total events: `35` | Date exact: `35` | Off by 1d: `0` | Missing/Error: `0`
- Timing (BMO/AMC) exact: `34` | Unknown/ambiguous: `1` | Wrong: `0` | Fetch errors: `0`

| Ticker | Expected Date | Expected Timing | Observed Date | Observed Timing | Date Match | Timing Match |
|---|---|---|---|---|---|---|
| `AAPL` | `2025-01-30` | `AMC` | `2025-01-30` | `AMC` | `EXACT` | `EXACT` |
| `MSFT` | `2025-01-29` | `AMC` | `2025-01-29` | `AMC` | `EXACT` | `EXACT` |
| `NVDA` | `2025-02-26` | `AMC` | `2025-02-26` | `AMC` | `EXACT` | `EXACT` |
| `AMZN` | `2025-02-06` | `AMC` | `2025-02-06` | `AMC` | `EXACT` | `EXACT` |
| `GOOGL` | `2025-02-04` | `AMC` | `2025-02-04` | `AMC` | `EXACT` | `EXACT` |
| `META` | `2025-01-29` | `AMC` | `2025-01-29` | `AMC` | `EXACT` | `EXACT` |
| `TSLA` | `2025-01-29` | `AMC` | `2025-01-29` | `AMC` | `EXACT` | `EXACT` |
| `NFLX` | `2025-01-21` | `AMC` | `2025-01-21` | `AMC` | `EXACT` | `EXACT` |
| `AVGO` | `2025-03-06` | `AMC` | `2025-03-06` | `AMC` | `EXACT` | `EXACT` |
| `ORCL` | `2025-03-10` | `AMC` | `2025-03-10` | `AMC` | `EXACT` | `EXACT` |
| `JPM` | `2025-01-15` | `BMO` | `2025-01-15` | `BMO` | `EXACT` | `EXACT` |
| `BAC` | `2025-01-16` | `BMO` | `2025-01-16` | `BMO` | `EXACT` | `EXACT` |
| `UNH` | `2025-01-16` | `BMO` | `2025-01-16` | `BMO` | `EXACT` | `EXACT` |
| `JNJ` | `2025-01-22` | `BMO` | `2025-01-22` | `BMO` | `EXACT` | `EXACT` |
| `PG` | `2025-01-22` | `BMO` | `2025-01-22` | `BMO` | `EXACT` | `EXACT` |
| `WMT` | `2025-02-20` | `BMO` | `2025-02-20` | `BMO` | `EXACT` | `EXACT` |
| `HD` | `2025-02-25` | `BMO` | `2025-02-25` | `BMO` | `EXACT` | `EXACT` |
| `CAT` | `2025-01-30` | `BMO` | `2025-01-30` | `BMO` | `EXACT` | `EXACT` |
| `XOM` | `2025-01-31` | `BMO` | `2025-01-31` | `BMO` | `EXACT` | `EXACT` |
| `CVX` | `2025-01-31` | `BMO` | `2025-01-31` | `BMO` | `EXACT` | `EXACT` |
| `AAPL` | `2023-02-02` | `AMC` | `2023-02-02` | `AMC` | `EXACT` | `EXACT` |
| `MSFT` | `2023-01-24` | `AMC` | `2023-01-24` | `AMC` | `EXACT` | `EXACT` |
| `NVDA` | `2023-02-22` | `AMC` | `2023-02-22` | `AMC` | `EXACT` | `EXACT` |
| `AMZN` | `2023-02-02` | `AMC` | `2023-02-02` | `AMC` | `EXACT` | `EXACT` |
| `META` | `2023-02-01` | `AMC` | `2023-02-01` | `AMC` | `EXACT` | `EXACT` |
| `JPM` | `2023-01-13` | `BMO` | `2023-01-13` | `BMO` | `EXACT` | `EXACT` |
| `JNJ` | `2023-01-24` | `BMO` | `2023-01-24` | `BMO` | `EXACT` | `EXACT` |
| `WMT` | `2023-02-21` | `BMO` | `2023-02-21` | `BMO` | `EXACT` | `EXACT` |
| `HD` | `2023-02-21` | `BMO` | `2023-02-21` | `BMO` | `EXACT` | `EXACT` |
| `CAT` | `2023-01-31` | `BMO` | `2023-01-31` | `BMO` | `EXACT` | `EXACT` |
| `AFRM` | `2025-08-28` | `AMC` | `2025-08-28` | `AMC` | `EXACT` | `EXACT` |
| `BBY` | `2025-03-04` | `BMO` | `2025-03-04` | `BMO` | `EXACT` | `EXACT` |
| `AVAV` | `2025-06-24` | `AMC` | `2025-06-24` | `UNKNOWN` | `EXACT` | `UNKNOWN` |
| `ACHR` | `2026-03-02` | `AMC` | `2026-03-02` | `AMC` | `EXACT` | `EXACT` |
| `COHR` | `2025-08-13` | `AMC` | `2025-08-13` | `AMC` | `EXACT` | `EXACT` |

---

## P2.2 Live Market-Hours Probe Completion

- **Run timestamp (US/Eastern):** `2026-11-29T11:31:50.537649-05:00`
- **Inside US regular probe window (Mon–Fri 09:45–15:45 ET):** `False`
- **One-command market-hours runner:**
```bash
venv/bin/python -m options.research.probe_p2_2_live --write --broker-quotes options/var/broker_quotes.json --run-burst
```

| P2.2 Item | Status | Evidence / Blocker |
|---|---|---|
| 1. AAPL ATM 5+DTE & ~30DTE raw dump | `BLOCKED` | Outside US regular market hours (09:45-15:45 ET Mon-Fri); run_ts_et=2026-11-29T11:31:50.537649-05:00 |
| 2. Broker quote comparison (10 contracts) | `BLOCKED` | Outside US regular market hours (09:45-15:45 ET Mon-Fri); run_ts_et=2026-11-29T11:31:50.537649-05:00; also supply options/var/broker_quotes.json with 10 live quotes |
| 3. 40-name universe feed quality (RESEARCH ONLY) | `BLOCKED` | Outside US regular market hours (09:45-15:45 ET Mon-Fri); run_ts_et=2026-11-29T11:31:50.537649-05:00; universe pre-committed in options/research/universe_probe_40.json |
| 4. Rate limit (throttled + 220-call burst + max batch) | `BLOCKED` | Outside US regular market hours (09:45-15:45 ET Mon-Fri); run_ts_et=2026-11-29T11:31:50.537649-05:00 |
| 5. Upcoming 14d earnings CSV + IR spot-check | `BLOCKED` | CSV written to options/var/upcoming_earnings_14d.csv (5 events); awaiting user IR spot-check of 20 reports |
| 6. Open interest availability (no trading host) | `BLOCKED` | Outside US regular market hours (09:45-15:45 ET Mon-Fri); run_ts_et=2026-11-29T11:31:50.537649-05:00 |
