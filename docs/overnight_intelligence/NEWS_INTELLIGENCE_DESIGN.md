# News & Catalyst Intelligence Design (`news_intelligence.py`)

## 1. Design Principles
- **News Supports, Never Overrides Technicals:** Hard-enforced invariant (`allow_news_only_signals: false`, `ranking.py` `NO_TECHNICAL_SETUP` rejection): an AI or rule-based news interpretation **alone can NEVER create a BUY or SELL signal** without valid technical VCP/breakout/trigger-proximity structure.
- **Zero Future Leakage:** Articles published after `now_utc + 5m` are dropped (critical for point-in-time historical replay).
- **Zero Duplicate / Stale Noise:** Articles older than `max_article_age_hours` (default `36h`) are discarded; duplicates are removed by both canonical URL (stripping tracking query strings) and normalized headline token Jaccard similarity (`>= 0.72`).

---

## 2. Eleven Structured Catalyst Categories (`CatalystCategory`)
1. `EARNINGS_GUIDANCE` (base weight `90`)
2. `REGULATORY` (FDA/SEC/antitrust/tariffs/export controls — base `85`)
3. `CONTRACT_PARTNERSHIP` (multi-year supply/cloud/defense deals — base `82`)
4. `SEMICONDUCTOR_INFRA` (foundry, GPU, HBM, CoWoS, data center — base `78`)
5. `AI_TECHNOLOGY` (LLM, inference, hyperscaler compute — base `76`)
6. `COMPANY_ANNOUNCEMENT` (M&A, buybacks, splits, C-suite — base `76`)
7. `PRODUCT_LAUNCH` (next-gen product/chip rollouts — base `75`)
8. `ANALYST_RATING` (upgrades, downgrades, price target revisions — base `74`)
9. `MACROECONOMIC` (FOMC, CPI, PCE, payrolls, yields — base `70`)
10. `INDUSTRY` (sector peers, capex, supply chain — base `60`)
11. `OTHER_MATERIAL` (`45`) / `NOISE_OR_NONE` (`15`)

---

## 3. Seven-Question Per-Catalyst Evaluation
Every deduplicated `NewsCatalyst` explicitly answers:
1. **What happened?** Normalized headline (`what_happened`), preserving original `source` and `url`.
2. **When was it published?** Exact UTC timestamp (`published_at_utc`), rendered in dual `ET | SGT` on Telegram.
3. **Is it genuinely material?** True for structured categories 1–10 or >=2 directional sentiment hits.
4. **Market reaction:** Cross-references directional language against actual pre-market `gap_pct` (`POSITIVE | NEGATIVE | MIXED | NEUTRAL`).
5. **Already priced in?** Evaluates actual `move_consumed_ratio` (from `remaining_move.py`): `>= 65%` → `LIKELY_PRICED_IN` (`-25` score penalty); `35–65%` → `PARTIALLY_PRICED_IN`; `< 35%` → `NOT_PRICED_IN`.
6. **Is further movement plausible?** True only if `is_material` AND not `LIKELY_PRICED_IN` AND not `SPECULATIVE`.
7. **Confirmed vs. Speculative?** Classifies `EpistemicStatus`:
   - `SPECULATIVE`: contains rumor/unconfirmed language (`"reportedly"`, `"sources say"`, `"could"`, `"chatter"`) → `-20` penalty.
   - `CONFIRMED`: Tier-1 primary/wire source (Reuters, Bloomberg, WSJ, SEC/EDGAR, Business Wire, PR Newswire, CNBC, Benzinga, etc.) without speculative qualifiers → `+8` bonus.
   - `UNVERIFIED`: non-Tier-1 source → `-10` penalty.

---

## 4. Rate-Limit Efficiency Across 215 US Stocks
Fetching news for all 215 stocks every pre-market scan would exhaust Finnhub's 60 req/min free tier (~3.5 minutes). `OvernightIntelligenceEngine.scan_watchlist()` solves this with a **two-stage funnel**:
1. **Stage 1 (Fast Screen):** Batched quote snapshot (5 calls) + existing VCP/trigger + Remaining Move calculation for all 215 symbols.
2. **Stage 2 (Targeted News):** Fetch company news **only** for non-exhausted symbols with an active VCP/Breakout/Retest, within `<= 5%` of breakout trigger, or gapping `>= 1.5%` (typically 5–15 tickers → ~10–15 seconds on Finnhub free tier!).
