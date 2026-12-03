# N0 Specification: NSE Broker Data Bake-Off (Pre-Written Criteria)

> **STATUS: PRE-WRITTEN SPECIFICATION (Written BEFORE any live NSE broker probe runs)**  
> **Scope:** Read-only market-data probing ONLY. **No strategy code, no hypotheses, no backtests, no return calculations, no order/GTT/portfolio imports or endpoints.**

---

## 1. Mission & Hard Boundaries

- **Purpose:** Determine whether an affordable NSE options market-data source exists that meets the minimum technical requirements to evaluate an NSE buyer-only options lane. N0 is **not** a strategy test.
- **Isolation (R1–R5):**
  - All N0 code lives strictly under `options/nse/` and is gated behind `OPTIONS_NSE_ENABLED` (default `false` in `options/core/flags.py`).
  - **Market-data endpoints ONLY:** Strictly read-only HTTP `GET` (and read-only market-data WebSocket feed authorization when testing Criterion 7). Zero imports or calls to any order, GTT, basket, holdings, positions, margins, funds, or portfolio module/endpoint — enforced by both runtime URL/import guards (`options/nse/research/guards.py`) and AST unit tests (`options/tests/test_n0_nse_probe.py`).
  - Legacy scanner code and root `.env` / `.env.example` stay untouched. Broker credentials live in local gitignored `.env` under separate `OPTIONS_NSE_*` keys (documented in `options/.env.options.example`).
- **Market-Hours Rule:** Live probes execute **strictly during NSE regular market hours (`Mon–Fri 09:15–15:30 IST` ≈ `11:45–18:00 SGT`)**, verified against `options/core/market_calendar.py`. Off-hours runs mark live criteria **`BLOCKED`** and are **never** used to pass or fail any broker.
- **No Guessing / Strict Field Accounting (R6):**
  - Every raw broker response is redacted and dumped to gitignored `options/nse/research/reports/raw/`.
  - Every required field is audited explicitly as **`PRESENT`**, **`ABSENT_IN_RESPONSE`**, or **`PARSE_FAILED`** — never assumed, forward-filled, or synthesized.

---

## 2. Pre-Written Pass Criteria (Criteria 1–8)

| # | Criterion | Pre-Written Pass Requirement | Fail / Blocked Handling |
|---|---|---|---|
| **1** | **Real-time top-of-book bid & ask** | Live NSE market-hours quotes return valid `bid > 0`, `ask > bid`, `bid_size`, `ask_size`, and `quote_ts` for **both** NSE stock options (liquid F&O stocks) and index options (`NIFTY` / `BANKNIFTY`). | Missing bid/ask, zero sizes, or missing timestamps on active ATM contracts → **`FAIL`**. Off-hours or missing credentials → **`BLOCKED`**. |
| **2** | **Option chain / snapshot (OI, volume, IV / Greeks)** | Option chain or contract snapshot returns `open_interest`, `volume`, and either `iv`/`greeks` directly OR all inputs required to compute IV (`spot`, `strike`, `expiry`, `option_mid`, `right`) with `PARSE_FAILED = 0`. | Missing OI or volume on live ATM option chain → **`FAIL`** (note whether IV/Greeks are native vs derivable). |
| **3** | **WebSocket capacity & REST rate limits** | Documented and empirically checked REST rate limit (no unexpected 429s under polite polling), WebSocket subscription capacity, and practical symbols-per-connection ceiling sufficient for an NSE F&O earnings watchlist. | Hard cap too small to cover simultaneous ATM option chains or unrecoverable throttling → **`FAIL`**. |
| **4** | **Historical option data (bars, depth, expired contracts)** | Probe whether historical option OHLCV bars, historical depth/bid-ask, and **expired option contracts** are accessible via read-only API. Determines whether any offline NSE DEV feasibility work is possible. | Log exact HTTP status and payload per sub-check (`bars`, `depth`, `expired_contracts`); absence of expired contracts does not fabricate DEV — recorded verbatim as **`FAIL` (no DEV)** or **`PARTIAL`**. |
| **5** | **Auth behavior & static-IP requirement** | Document token lifetime, daily re-login mechanics, whether unattended EC2 operation is feasible, and **whether static-IP registration is required even for market-data endpoints** — **reported as empirically found, never assumed**. | Mandatory manual interactive login with no compliant automation path or undocumented IP block that breaks data-only access → **`FAIL`** or **`CONDITIONAL`** with exact operational constraint stated. |
| **6** | **Cost** | Document exact monthly API fee (INR + GST) and any minimum brokerage or offset conditions. | Informational / gating tie-breaker (prefer ₹0 Upstox if Criteria 1–5 pass). |
| **7** | **Session stability (09:15–15:30 IST)** | Connection-drop, heartbeat, and automatic reconnect test run across **one full NSE regular trading session (`09:15–15:30 IST`)**, logging total uptime, disconnects, max gap duration, and zero silent hangs. | Unrecovered drops or prolonged silent stalls during regular session → **`FAIL`**. Not yet run over full session → **`BLOCKED`**. |
| **8** | **Quote accuracy (paired app reading, 90-second rule)** | Live paired comparison of broker API top-of-book bid/ask against the broker's own mobile/web app using the **90-second rule** (`\|api_req_ts - app_read_ts\| <= 90s`, exclude `> 90s`, **never adjust**). Minimum `8` valid pairs (`< 8` → `INCONCLUSIVE_REPEAT`). | Report exact valid pair count, median API/app dollar-spread ratio, and share outside by `> 1` tick (`₹0.05`). Never adjust or cherry-pick pairs. |

---

## 3. Execution Order & Escalation Rule

1. **Test Upstox FIRST (`₹0` listed data/API cost).**
2. **Test Groww and Zerodha Kite Connect ONLY if Upstox fails any of Criteria 1–5.** If Upstox passes Criteria 1–5 (and subsequently Criteria 7–8), do not pay for Groww or Zerodha.
3. All three broker adapters live in `options/nse/research/probe_nse_broker.py` and emit the **exact same normalized output schema** for apples-to-apples side-by-side comparison in `options/docs/N0_BROKER_BAKEOFF.md`.

---

## 4. Post-N0 Gate (Before Any NSE Strategy Code)

- N0 delivers `options/docs/N0_BROKER_BAKEOFF.md` (side-by-side table, one-line verdict per criterion, recommendation) and **STOPS for user review**.
- Only after N0 identifies an acceptable NSE data source does the next step begin: an **`H1a-NSE` feasibility estimate** (events per season, observed spreads, and review of the implied-move definition for monthly-expiry horizon mismatch) prior to a dedicated NSE pre-registration.
