# Plan v3.1 Addendum: Changes vs Plan v3

Every change introduced between Implementation Plan v3 and the v3.1 pre-P4 addendum, with a one-line reason:

| # | Area | Change vs Plan v3 | One-Line Reason |
|---|---|---|---|
| 1 | Branching (R1) | Use existing branch `options-scanner` (with tag `main-pre-options` at merge-base with `main`) instead of `options-engine`. | Matches user's pre-created branch without losing isolation guarantees. |
| 2 | Trading Host (R5) | Prohibit calling any Alpaca trading host (`paper-api.alpaca.markets`) even for read-only `/v2/account` or `/v2/options/contracts` without explicit user approval. | Eliminates all trading-host coupling and enforces strict data-host-only separation. |
| 3 | Qualification (6.3) | Add `INSUFFICIENT_DATA` level; restrict `REJECTED` to `n >= min_events` failing a gate or results positive only at `MID`/`P75`. | Separates uncollected/underpowered samples from genuinely falsified hypotheses. |
| 4 | Report Guard (6.2) | Render any metric computed on `n < 30` as `"n<30, not interpretable"` (always showing the count) in `stats.py` and backtest reports. | Prevents misleading small-sample return figures (e.g. `n=4`) from distorting decisions. |
| 5 | DEV Memo Hygiene | Append `Addendum A` to `P3_DEV_BACKTEST_MEMO.md` instead of rewriting prior text; relabel realized-move table as `"daily price data"`. | Preserves audit trail and distinguishes equity daily closes from indicative option quotes. |
| 6 | Probe Diagnostics | Add `--save-raw` (redacted dumps to gitignored `options/research/reports/raw/`) and split missing fields into `ABSENT_IN_RESPONSE` vs `PARSE_FAILED`. | Separates missing API payload fields from local parser bugs. |
| 7 | Dim 3 Authenticity | Remove sandbox symbol-overlap claim after HTTP 401; judge authenticity via P2.2 broker comparison plus quote/trade sanity checks (trade near quote + advancing timestamps). | Avoids drawing conclusions from an unauthorized sandbox endpoint. |
| 8 | Rate Limiting | Add `options/core/rate_limiter.py` enforcing `<= 150 calls/min`, `x-ratelimit-*` + `Retry-After` handling, 429 exponential backoff, and symbol batching. | Keeps live probes and P4 shadow polling safely inside Basic's 200 calls/min ceiling. |
| 9 | Earnings Confirmation | Require named source, BMO/AMC timing, and matching morning + pre-entry revalidation fetches with provenance timestamps stored on every row. | Prevents mis-timed entries caused by intraday earnings reschedules or ambiguous timestamps. |
| 10 | Live Market-Hours Probe | Require US regular hours (`09:45–15:45 ET`) on a pre-committed 40-name list (`universe_probe_40.json`), 10 same-minute broker quotes, 220-call 429 burst + max batch test, and 14d upcoming IR spot-check. | Closes Sunday off-hours gaps on ATM IV/Greeks, spreads, OI, and independent earnings accuracy. |
| 11 | Implied Move (v2) | Withdraw v1 `5+ DTE` straddle vs 1-day realized ratio; define Method A (`iv_event_extraction`) & Method B (`horizon_matched_price`) chosen by a pre-written 95% sane-IV selector rule, carrying `0.8` unfitted. | Fixes the v1 horizon mismatch discovered in DEV without post-hoc parameter fitting. |
| 12 | Burn-In Enforcement | Add `forward_start_date` (draft `2027-01-04`) to registry & `stats.py`; exclude pre-start rows from all qualification stats and report as `burn_in_count`. | Prevents operational burn-in captures from contaminating holdout qualification. |
| 13 | Universe Rule | Freeze `S&P 500 ∪ Nasdaq-100` (with date and SHA-256 hash); log all events and apply Section 6.6 liquidity gate at analysis time. | Eliminates hindsight bias from the 25-name hand-picked DEV list. |
| 14 | H2 Status | Mark H2 `BLOCKED_NO_IV_HISTORY` (3 active graduation tests: H1a-US, H1a-NSE, H1b-US) and add daily ATM 30DTE IV capture for the 40 names to P4. | Reflects lack of historical IV percentile data while building the series forward. |
| 15 | Signature Integrity | Never self-sign `PREREG_OPTIONS.md`; record user's explicit `"I sign"` in separate `options/registry/SIGNATURE.json` (hashes + date) without touching registry JSONs. | Keeps frozen SHA-256 registry hashes intact and enforces explicit human sign-off. |
| 16 | P4 Pre-Build Gate | Deliver a 2-page `options/docs/P4_SPEC.md` draft before writing any P4 production code. | Locks operational contracts, burn-in rules, and open probe dependencies upfront. |
