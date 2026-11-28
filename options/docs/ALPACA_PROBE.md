# Alpaca & Earnings Data Feasibility Probe (P2)

- **Generated (UTC):** `2026-11-28T18:07:04.103584+00:00`
- **Underlying probed:** `AAPL`
- **Configured Alpaca env:** `paper` (paper-only enforced by R5)
- **Credentials present (`OPTIONS_ALPACA_KEY_ID` / `OPTIONS_ALPACA_SECRET`):** `False`

> Every response below is recorded directly from live endpoints or marked `NOT_RUN` when credentials/inputs were not supplied. Nothing is fabricated.

---

## Five Alpaca Dimensions (Probed Separately)

**Status: `NOT_RUN`** — `OPTIONS_ALPACA_KEY_ID` and/or `OPTIONS_ALPACA_SECRET` are unset in `.env`.

To run the live Alpaca dimensions (strictly read-only GET, paper keys only):
```bash
# Add paper keys to .env (OPTIONS_ALPACA_KEY_ID, OPTIONS_ALPACA_SECRET, OPTIONS_ALPACA_ENV=paper)
venv/bin/python -m options.research.probe_alpaca --write
```

---

## 6. 15-Minute Historical Restriction (Per Endpoint & Feed)

**Status: `NOT_RUN`** (requires Alpaca paper credentials).

## 7. History Depth (Feb 2024 Onward)

**Status: `NOT_RUN`** (requires Alpaca paper credentials).

## 8. Rate-Limit Behaviour (Basic 200 Calls/Min)

**Status: `NOT_RUN`** (requires Alpaca paper credentials).

## 9. Indicative vs Real Broker Quotes (10 Contracts)

**Status: `AWAITING_USER_INPUT`** — supply 10 real broker quotes via `--broker-quotes <file.json>`.

Expected JSON format:
```json
[{"symbol": "AAPL260619C00200000", "broker_bid": 4.20, "broker_ask": 4.30}]
```

## 10. Earnings-Date Source (`yfinance` vs 20 Known Reports)

- Total events: `20` | Date exact: `20` | Off by 1d: `0` | Missing/Error: `0`
- Timing (BMO/AMC) exact: `20` | Unknown/ambiguous: `0` | Wrong: `0` | Fetch errors: `0`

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
