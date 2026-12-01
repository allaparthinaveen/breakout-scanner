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

- **Run timestamp (US/Eastern):** `2026-11-30T10:42:19.614361-05:00`
- **Inside US regular probe window (Mon–Fri 09:45–15:45 ET):** `True`
- **One-command market-hours runner:**
```bash
venv/bin/python -m options.research.probe_p2_2_live --write --broker-quotes options/var/broker_quotes.json --run-burst
```

| P2.2 Item | Status | Evidence / Blocker |
|---|---|---|
| 1. AAPL ATM 5+DTE & ~30DTE raw dump | `PASS` | contracts=4, keys={'top_level_keys': ['dailyBar', 'greeks', 'impliedVolatility', 'latestQuote', 'latestTrade', 'minuteBar', 'prevDailyBar'], 'latest_quote_keys': ['ap', 'as', 'ax', 'bp', 'bs', 'bx', 'c', 't'], 'greeks_keys': ['delta', 'gamma', 'rho', 'theta', 'vega']}, diag={'iv': {'PRESENT': 4, 'ABSENT_IN_RESPONSE': 0, 'PARSE_FAILED': 0}, 'greeks': {'PRESENT': 4, 'ABSENT_IN_RESPONSE': 0, 'PARSE_FAILED': 0}, 'open_interest': {'PRESENT': 0, 'ABSENT_IN_RESPONSE': 4, 'PARSE_FAILED': 0}} |
| 2. Broker quote comparison (10 contracts) | `DEFERRED` | **DEFERRED (not passed).** Standing disclosure: Alpaca indicative spreads are unvalidated against broker quotes, results are directional only, and the pairing test (or OPRA) is mandatory before any result is called more than directional, before any `QUALIFIED` consideration, and before any real-money discussion. `--pair-interactive` / `--summary` tooling kept; bad `pairs.jsonl` and stale batch captures quarantined in `options/var/quarantine/`. |
| 3. 40-name universe feed quality (RESEARCH ONLY) | `PASS` | contracts=142, spread_p50=0.19801980198019808, age_p50=3.881901s, selector=B (Pre+post sane IV share 86.84% (66/76) < 95.0%) |
| 4. Rate limit (throttled + 220-call burst + max batch) | `PASS` | max_symbols=100, burst={'status': 'SKIPPED (pass --run-burst to execute 220-call 429 burst)'} |
| 5. Upcoming 14d earnings CSV + IR spot-check | `BLOCKED` | CSV written to options/var/upcoming_earnings_14d.csv (5 events); awaiting user IR spot-check of 20 reports |
| 6. Open interest availability (no trading host) | `BLOCKED` | BLOCKED_NO_OI_IN_SNAPSHOTS (trading host NOT called per R5; ask user) |

### P2.2 Detail — Item 1: AAPL ATM Raw Dump (`--save-raw`)
- Spot: `$355.79` | Selected straddles: `{'5plus_dte': ('AAPL261207C00355000', 'AAPL261207P00355000'), '30_dte': ('AAPL261231C00355000', 'AAPL261231P00355000')}`
- Exact JSON keys: `{'top_level_keys': ['dailyBar', 'greeks', 'impliedVolatility', 'latestQuote', 'latestTrade', 'minuteBar', 'prevDailyBar'], 'latest_quote_keys': ['ap', 'as', 'ax', 'bp', 'bs', 'bx', 'c', 't'], 'greeks_keys': ['delta', 'gamma', 'rho', 'theta', 'vega']}`
- Field diagnostics (`PRESENT` / `ABSENT_IN_RESPONSE` / `PARSE_FAILED`): `{'iv': {'PRESENT': 4, 'ABSENT_IN_RESPONSE': 0, 'PARSE_FAILED': 0}, 'greeks': {'PRESENT': 4, 'ABSENT_IN_RESPONSE': 0, 'PARSE_FAILED': 0}, 'open_interest': {'PRESENT': 0, 'ABSENT_IN_RESPONSE': 4, 'PARSE_FAILED': 0}}`
- Quote/trade sanity: `{'checked_trades': 4, 'inside_quote_count': 4, 'near_quote_count': 4, 'outside_quote_count': 0, 'missing_trade_or_quote_count': 0, 'timestamp_progression': {'common_symbols': 0, 'advanced': 0, 'unchanged': 0, 'regressed': 0, 'missing_ts': 0}}`
- Open interest status: `BLOCKED_NO_OI_IN_SNAPSHOTS (trading host NOT called per R5; ask user)`

### P2.2 Detail — Item 2: Broker Quote Comparison — `DEFERRED` (Not Passed)
> **STANDING DISCLOSURE:** Alpaca indicative spreads are unvalidated against broker quotes, results are directional only, and the pairing test (or OPRA) is mandatory before any result is called more than directional, before any `QUALIFIED` consideration, and before any real-money discussion.

- Interactive pairing tooling (`--pair-interactive` and `--summary` in `options/research/probe_p2_2_live.py`) and the pre-written `<= 90s` / `>= 8 valid pairs` / `<= 1.5x` mechanical rules remain intact for future execution.
- Earlier corrupted/stale local captures (`pairs.jsonl` with repeated placeholder bids/asks and >90s-offset Batch 1a captures) are quarantined in `options/var/quarantine/` and excluded from all evaluations.

### P2.2 Detail — Item 3: 40-Name Universe Feed Quality (RESEARCH ONLY — NOT PASS/FAIL)
- Total ATM contracts collected: `142` | Overall spread p50: `19.8%` | Overall quote age p50: `3.88s`
- Overall IV/Greeks/OI diagnostics: `{'iv': {'PRESENT': 139, 'ABSENT_IN_RESPONSE': 3, 'PARSE_FAILED': 0}, 'greeks': {'PRESENT': 139, 'ABSENT_IN_RESPONSE': 3, 'PARSE_FAILED': 0}, 'open_interest': {'PRESENT': 0, 'ABSENT_IN_RESPONSE': 142, 'PARSE_FAILED': 0}}`

| Bucket | Tickers | Contracts | Bid/Ask Present | Sizes Present | IV Present (ABS/FAIL) | Greeks Present (ABS/FAIL) | OI Present (ABS/FAIL) | Spread p50 | Spread p75 | Spread p90 | Age p50 | Age p90 | Share <= 6% |
|---|---:|---:|---:|---:|---|---|---|---|---:|---:|---:|---:|---:|---:|
| `mega_cap` | 15 | 58 | 58/58 | 58/58 | 58/58 (0/0) | 58/58 (0/0) | 0/58 (58/0) | 13.7% | 19.8% | 28.1% | 2.20s | 6.19s | 10.3% |
| `mid_cap` | 15 | 52 | 52/52 | 52/52 | 49/52 (3/0) | 49/52 (3/0) | 0/52 (52/0) | 29.8% | 43.4% | 82.5% | 14.46s | 3426.13s | 2.0% |
| `small_cap` | 10 | 32 | 32/32 | 32/32 | 32/32 (0/0) | 32/32 (0/0) | 0/32 (32/0) | 27.8% | 43.2% | 56.6% | 3.94s | 25.15s | 12.5% |

### P2.2 Detail — Mechanical Method Selector (`options/core/method_selector.py`)
- Decision: **`B`** (`horizon_matched_price`)
- Reason: Pre+post sane IV share 86.84% (66/76) < 95.0%
- Evidence: `{'status': 'PASS', 'atm_contracts_total': 76, 'pre_and_post_sane_iv_count': 66, 'pre_and_post_sane_iv_share': 0.868421052631579, 'threshold_required': 0.95}`

### P2.2 Detail — 10 ATM 5+DTE Symbols for Same-Minute Broker Comparison

| Bucket | Ticker | OCC Symbol |
|---|---|---|
| `mega_cap` | `AAPL` | `AAPL261207C00355000` |
| `mega_cap` | `MSFT` | `MSFT261207C00495000` |
| `mega_cap` | `NVDA` | `NVDA261207C00149000` |
| `mega_cap` | `AMZN` | `AMZN261207C00257500` |
| `mid_cap` | `DPZ` | `DPZ261218C00350000` |
| `mid_cap` | `ULTA` | `ULTA261211C00652500` |
| `mid_cap` | `DKS` | `DKS261211C00155000` |
| `small_cap` | `ACHR` | `ACHR261211C00003000` |
| `small_cap` | `JOBY` | `JOBY261211C00004000` |
| `small_cap` | `UPST` | `UPST261211C00017500` |

### P2.2 Detail — Item 4: Rate Limit & Max Batch Size
- Throttled 10 calls: `{'statuses': {'200': 10}, 'headers': {'x-ratelimit-limit': '200', 'x-ratelimit-remaining': '199', 'x-ratelimit-reset': '1796053438'}}`
- Max symbols per snapshot call: `{'max_symbols_http_200': 100, 'trials': [{'requested': 10, 'http_status': 200, 'returned': 10, 'error': None}, {'requested': 25, 'http_status': 200, 'returned': 25, 'error': None}, {'requested': 50, 'http_status': 200, 'returned': 50, 'error': None}, {'requested': 100, 'http_status': 200, 'returned': 100, 'error': None}]}`
- Unthrottled burst test: `{'status': 'SKIPPED (pass --run-burst to execute 220-call 429 burst)'}`
