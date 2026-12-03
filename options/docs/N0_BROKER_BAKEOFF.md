# N0 NSE Broker Bake-Off Report

- **Generated (IST):** `2026-12-03T09:57:45.913673+05:30`
- **Escalated past Upstox (Criteria 1–5 failure):** `False`
- **Pre-written criteria:** `options/docs/N0_SPEC.md`
- **Scope:** Read-only market-data probing ONLY. No strategy code, no backtests, no returns, no order/GTT/portfolio calls.

---

## Side-by-Side Comparison Table

| Criterion | Upstox (Primary — ₹0) | Groww (Escalation Only) | Zerodha Kite Connect (Escalation Only) |
|---|---|---|---|
| **1. Real-time bid/ask (stock & index, ts, sizes)** | `BLOCKED` — Missing credentials (OPTIONS_NSE_UPSTOX_ACCESS_TOKEN) in local gitignored .env | `BLOCKED` — Not run yet: N0_SPEC.md tests Upstox first (INR 0); escalate only if Upstox fails Criteria 1-5. | `BLOCKED` — Not run yet: N0_SPEC.md tests Upstox first (INR 0); escalate only if Upstox fails Criteria 1-5. |
| **2. Option chain / snapshot (OI, volume, IV/Greeks)** | `BLOCKED` — Missing credentials (OPTIONS_NSE_UPSTOX_ACCESS_TOKEN) in local gitignored .env | `BLOCKED` — Not run yet: N0_SPEC.md tests Upstox first (INR 0); escalate only if Upstox fails Criteria 1-5. | `BLOCKED` — Not run yet: N0_SPEC.md tests Upstox first (INR 0); escalate only if Upstox fails Criteria 1-5. |
| **3. WebSocket capacity & REST rate limits** | `BLOCKED` — Missing credentials (OPTIONS_NSE_UPSTOX_ACCESS_TOKEN) in local gitignored .env | `BLOCKED` — Not run yet: N0_SPEC.md tests Upstox first (INR 0); escalate only if Upstox fails Criteria 1-5. | `BLOCKED` — Not run yet: N0_SPEC.md tests Upstox first (INR 0); escalate only if Upstox fails Criteria 1-5. |
| **4. Historical option data (bars, depth, expired)** | `BLOCKED` — Missing credentials (OPTIONS_NSE_UPSTOX_ACCESS_TOKEN) in local gitignored .env | `BLOCKED` — Not run yet: N0_SPEC.md tests Upstox first (INR 0); escalate only if Upstox fails Criteria 1-5. | `BLOCKED` — Not run yet: N0_SPEC.md tests Upstox first (INR 0); escalate only if Upstox fails Criteria 1-5. |
| **5. Auth, daily re-login, EC2 & static-IP rule** | `BLOCKED` — Missing credentials (OPTIONS_NSE_UPSTOX_ACCESS_TOKEN) in local gitignored .env | `BLOCKED` — Not run yet: N0_SPEC.md tests Upstox first (INR 0); escalate only if Upstox fails Criteria 1-5. | `BLOCKED` — Not run yet: N0_SPEC.md tests Upstox first (INR 0); escalate only if Upstox fails Criteria 1-5. |
| **6. Monthly cost & brokerage conditions** | `INFO` — INR 0/month listed for trading & market-data APIs (verify live during probe) | `INFO` — INR 499/month + GST flat (Oct 2023 docs — treat as stale until verified) | `INFO` — Personal INR 0 (no market data); Kite Connect INR 500/month (credits offset if brokerage >= INR 500/mo from Nov 2026) |
| **7. Full-session stability (09:15–15:30 IST)** | `BLOCKED` — Missing credentials (OPTIONS_NSE_UPSTOX_ACCESS_TOKEN) in local gitignored .env | `BLOCKED` — Not run yet: N0_SPEC.md tests Upstox first (INR 0); escalate only if Upstox fails Criteria 1-5. | `BLOCKED` — Not run yet: N0_SPEC.md tests Upstox first (INR 0); escalate only if Upstox fails Criteria 1-5. |
| **8. Quote accuracy (paired app reading, 90s rule)** | `BLOCKED` — Missing credentials (OPTIONS_NSE_UPSTOX_ACCESS_TOKEN) in local gitignored .env | `BLOCKED` — Not run yet: N0_SPEC.md tests Upstox first (INR 0); escalate only if Upstox fails Criteria 1-5. | `BLOCKED` — Not run yet: N0_SPEC.md tests Upstox first (INR 0); escalate only if Upstox fails Criteria 1-5. |

## One-Line Verdict per Criterion

- **1. Real-time bid/ask (stock & index, ts, sizes):** Upstox=`BLOCKED` | Groww=`BLOCKED` | Zerodha=`BLOCKED`
- **2. Option chain / snapshot (OI, volume, IV/Greeks):** Upstox=`BLOCKED` | Groww=`BLOCKED` | Zerodha=`BLOCKED`
- **3. WebSocket capacity & REST rate limits:** Upstox=`BLOCKED` | Groww=`BLOCKED` | Zerodha=`BLOCKED`
- **4. Historical option data (bars, depth, expired):** Upstox=`BLOCKED` | Groww=`BLOCKED` | Zerodha=`BLOCKED`
- **5. Auth, daily re-login, EC2 & static-IP rule:** Upstox=`BLOCKED` | Groww=`BLOCKED` | Zerodha=`BLOCKED`
- **6. Monthly cost & brokerage conditions:** Upstox=`INFO` | Groww=`INFO` | Zerodha=`INFO`
- **7. Full-session stability (09:15–15:30 IST):** Upstox=`BLOCKED` | Groww=`BLOCKED` | Zerodha=`BLOCKED`
- **8. Quote accuracy (paired app reading, 90s rule):** Upstox=`BLOCKED` | Groww=`BLOCKED` | Zerodha=`BLOCKED`

## Recommendation

- **PENDING LIVE PROBE: Upstox Criteria 1–5 are currently `BLOCKED` (enable `OPTIONS_NSE_ENABLED=true`, supply `OPTIONS_NSE_UPSTOX_ACCESS_TOKEN` in local `.env`, and run during NSE regular hours 09:15–15:30 IST / 11:45–18:00 SGT). Do not pay for Groww or Zerodha until Upstox is tested live.**
- **Hard Gate:** No NSE strategy code or NSE pre-registration until N0 completes and the owner reviews this bake-off + the subsequent `H1a-NSE` feasibility estimate.
