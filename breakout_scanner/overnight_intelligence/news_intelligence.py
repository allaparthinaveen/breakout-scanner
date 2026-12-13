"""
News & Catalyst Intelligence Engine (Section 5).
Classifies catalysts into 11 structured categories, removes duplicates & stale items,
answers all 7 catalyst assessment questions, and enforces the hard rule that
news interpretation alone can NEVER create a BUY or SELL signal.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Sequence, Tuple
import re
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from .config import NewsConfig
from .models import (
    CatalystCategory,
    DataStatus,
    EpistemicStatus,
    NewsArticle,
    NewsCatalyst,
    NewsIntelligenceSummary,
)

# Credible wire / primary filing / established financial news domains/sources
TIER1_SOURCES = {
    "reuters", "bloomberg", "wsj", "wall street journal", "financial times", "cnbc",
    "sec", "edgar", "pr newswire", "business wire", "globenewswire", "dow jones",
    "associated press", "ap", "barron's", "marketwatch", "benzinga", "alpaca_benzinga",
}

SPECULATIVE_TERMS = (
    "rumor", "rumour", "reportedly", "could", "might", "may consider", "speculation",
    "unconfirmed", "sources say", "people familiar", "chatter", "whispers", "weighing",
)

POSITIVE_TERMS = (
    "beats", "beat", "raises guidance", "raised guidance", "upgrade", "upgraded",
    "outperform", "buy rating", "overweight", "wins contract", "awarded", "partnership",
    "fda approval", "approved", "record revenue", "strong demand", "accelerates",
    "breakthrough", "launches", "expands", "price target raised", "surge", "rally",
)

NEGATIVE_TERMS = (
    "misses", "miss", "cuts guidance", "lowers guidance", "downgrade", "downgraded",
    "underperform", "sell rating", "underweight", "probe", "investigation", "lawsuit",
    "recall", "offering", "dilution", "delay", "delayed", "halts", "warning",
    "sec subpoena", "export ban", "tariff hit", "slump", "plunge",
)

CATEGORY_RULES: List[Tuple[CatalystCategory, Tuple[str, ...], float]] = [
    (
        CatalystCategory.EARNINGS_GUIDANCE,
        ("earnings", "eps", "revenue", "guidance", "outlook", "q1", "q2", "q3", "q4", "quarterly results", "beats", "misses"),
        90.0,
    ),
    (
        CatalystCategory.REGULATORY,
        ("fda", "sec ", "doj", "ftc", "antitrust", "regulatory", "approval", "clearance", "tariff", "export restriction", "ban"),
        85.0,
    ),
    (
        CatalystCategory.CONTRACT_PARTNERSHIP,
        ("contract", "deal", "partnership", "collaboration", "agreement", "awarded", "multi-year", "supply deal", "joint venture"),
        82.0,
    ),
    (
        CatalystCategory.ANALYST_RATING,
        ("upgrade", "downgrade", "price target", "initiates", "reiterates", "overweight", "underweight", "outperform", "buy rating", "analyst"),
        74.0,
    ),
    (
        CatalystCategory.PRODUCT_LAUNCH,
        ("launch", "launches", "unveils", "introduces", "new chip", "new platform", "next-gen", "release", "rollout"),
        75.0,
    ),
    (
        CatalystCategory.SEMICONDUCTOR_INFRA,
        ("semiconductor", "foundry", "wafer", "gpu", "hbm", "asic", "data center", "datacenter", "packaging", "cowos", "lithography", "fab"),
        78.0,
    ),
    (
        CatalystCategory.AI_TECHNOLOGY,
        ("artificial intelligence", " ai ", "llm", "inference", "hyperscaler", "cloud compute", "ai infrastructure", "agentic"),
        76.0,
    ),
    (
        CatalystCategory.COMPANY_ANNOUNCEMENT,
        ("acquisition", "acquire", "merger", "buyback", "repurchase", "dividend", "ceo", "cfo", "restructuring", "spinoff", "split"),
        76.0,
    ),
    (
        CatalystCategory.MACROECONOMIC,
        ("fomc", "federal reserve", "fed ", "cpi", "pce", "inflation", "payroll", "jobs report", "treasury yield", "gdp", "rate cut", "rate hike"),
        70.0,
    ),
    (
        CatalystCategory.INDUSTRY,
        ("sector", "industry", "peers", "supply chain", "demand trend", "shipment", "capex"),
        60.0,
    ),
]


_TRACKING_QUERY_PREFIXES = ("utm_", "guce_", "fbclid", "gclid", "mc_", "ref", "ncid", "guccounter", "ocid")


def _canonical_url(url: str) -> str:
    """Normalizes URL while preserving identifying query params (e.g., Finnhub ?id=...) and stripping tracking params."""
    if not url:
        return ""
    try:
        p = urlparse(url.strip())
        kept_q = [
            (k, v)
            for k, v in parse_qsl(p.query, keep_blank_values=False)
            if not any(k.lower().startswith(pref) for pref in _TRACKING_QUERY_PREFIXES)
        ]
        clean_q = urlencode(sorted(kept_q))
        return urlunparse((p.scheme.lower(), p.netloc.lower(), p.path.rstrip("/"), "", clean_q, ""))
    except Exception:
        return url.strip().lower()


def _headline_tokens(text: str) -> set[str]:
    clean = re.sub(r"[^a-z0-9\s]", " ", text.lower())
    stop = {"the", "a", "an", "to", "for", "of", "in", "on", "at", "by", "with", "as", "and", "or", "is", "are", "stock", "shares"}
    return {tok for tok in clean.split() if len(tok) > 1 and tok not in stop}


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / float(len(a | b))


def classify_catalyst_category(headline: str, summary: str) -> Tuple[CatalystCategory, float]:
    blob = f" {headline} {summary} ".lower()
    for cat, keywords, base_weight in CATEGORY_RULES:
        if any(kw in blob for kw in keywords):
            return cat, base_weight
    if len(headline.strip()) >= 15:
        return CatalystCategory.OTHER_MATERIAL, 45.0
    return CatalystCategory.NOISE_OR_NONE, 15.0


def evaluate_news_for_symbol(
    symbol: str,
    articles: Sequence[NewsArticle],
    gap_pct: Optional[float] = None,
    move_consumed_ratio: Optional[float] = None,
    config: Optional[NewsConfig] = None,
    now_utc: Optional[datetime] = None,
) -> NewsIntelligenceSummary:
    """
    Filters stale and duplicate news, classifies catalysts, answers all 7
    required catalyst questions, and returns a structured summary.
    """
    cfg = config or NewsConfig()
    now = now_utc or datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=cfg.max_article_age_hours)

    if not articles:
        return NewsIntelligenceSummary(
            symbol=symbol.upper(),
            status=DataStatus.UNAVAILABLE,
            notes=["No recent news articles returned by configured news providers"],
        )

    # Sort newest first
    ordered = sorted(articles, key=lambda a: a.published_at_utc, reverse=True)
    seen_urls: set[str] = set()
    seen_token_sets: List[set[str]] = []
    stale_removed = 0
    duplicates_removed = 0
    catalysts: List[NewsCatalyst] = []

    for art in ordered:
        pub = art.published_at_utc
        if pub.tzinfo is None:
            pub = pub.replace(tzinfo=timezone.utc)
        if pub < cutoff or pub > now + timedelta(minutes=5):
            # Reject stale articles and guard against future-timestamp leakage in replay
            stale_removed += 1
            continue

        c_url = _canonical_url(art.url)
        toks = _headline_tokens(art.headline)
        is_dup = False
        if c_url and c_url in seen_urls:
            is_dup = True
        elif toks and any(_jaccard(toks, prev) >= cfg.headline_similarity_threshold for prev in seen_token_sets):
            is_dup = True

        if is_dup:
            duplicates_removed += 1
            continue

        if c_url:
            seen_urls.add(c_url)
        if toks:
            seen_token_sets.append(toks)

        cat, base_score = classify_catalyst_category(art.headline, art.summary)
        blob = f" {art.headline} {art.summary} ".lower()

        # Epistemic status: confirmed vs speculative vs unverified
        src_low = art.source.lower()
        is_tier1 = any(t in src_low for t in TIER1_SOURCES)
        has_spec = any(term in blob for term in SPECULATIVE_TERMS)
        if has_spec:
            epistemic = EpistemicStatus.SPECULATIVE
        elif is_tier1:
            epistemic = EpistemicStatus.CONFIRMED
        else:
            epistemic = EpistemicStatus.UNVERIFIED

        # Sentiment / market reaction
        pos_hits = sum(1 for t in POSITIVE_TERMS if t in blob)
        neg_hits = sum(1 for t in NEGATIVE_TERMS if t in blob)
        if gap_pct is not None:
            if gap_pct >= 0.75 and pos_hits >= neg_hits:
                reaction = "POSITIVE"
            elif gap_pct <= -0.75 and neg_hits >= pos_hits:
                reaction = "NEGATIVE"
            elif (gap_pct >= 1.0 and neg_hits > pos_hits) or (gap_pct <= -1.0 and pos_hits > neg_hits):
                reaction = "MIXED"
            elif pos_hits > neg_hits:
                reaction = "POSITIVE"
            elif neg_hits > pos_hits:
                reaction = "NEGATIVE"
            else:
                reaction = "NEUTRAL"
        else:
            reaction = "POSITIVE" if pos_hits > neg_hits else ("NEGATIVE" if neg_hits > pos_hits else "NEUTRAL")

        # Priced-in assessment using actual overnight/pre-market consumption
        age_hours = max(0.0, (now - pub).total_seconds() / 3600.0)
        if move_consumed_ratio is not None:
            if move_consumed_ratio >= 0.65:
                priced_in = "LIKELY_PRICED_IN"
            elif move_consumed_ratio >= 0.35:
                priced_in = "PARTIALLY_PRICED_IN"
            else:
                priced_in = "NOT_PRICED_IN"
        elif gap_pct is not None and abs(gap_pct) >= 8.0:
            priced_in = "LIKELY_PRICED_IN"
        elif age_hours <= 14.0:
            priced_in = "NOT_PRICED_IN"
        else:
            priced_in = "PARTIALLY_PRICED_IN"

        is_material = cat not in (CatalystCategory.NOISE_OR_NONE, CatalystCategory.OTHER_MATERIAL) or (pos_hits + neg_hits) >= 2
        further_plausible = is_material and priced_in != "LIKELY_PRICED_IN" and epistemic != EpistemicStatus.SPECULATIVE

        # Calibrated component score (0-100)
        score = base_score
        if epistemic == EpistemicStatus.CONFIRMED:
            score += 8.0
        elif epistemic == EpistemicStatus.SPECULATIVE:
            score -= 20.0
        else:
            score -= 10.0

        if age_hours <= 6.0:
            score += 6.0
        elif age_hours > 24.0:
            score -= 12.0

        if priced_in == "LIKELY_PRICED_IN":
            score -= 25.0
        elif priced_in == "NOT_PRICED_IN" and is_material:
            score += 5.0

        score = round(max(0.0, min(100.0, score)), 1)
        what_happened = art.headline[:180]
        reasoning = (
            f"{cat.value} ({epistemic.value}, {age_hours:.1f}h old, reaction={reaction}, "
            f"priced_in={priced_in}, further_move={'yes' if further_plausible else 'no'})"
        )

        catalysts.append(
            NewsCatalyst(
                article=art,
                category=cat,
                what_happened=what_happened,
                published_at_utc=pub,
                is_material=is_material,
                market_reaction=reaction,
                priced_in_assessment=priced_in,
                further_move_plausible=further_plausible,
                epistemic_status=epistemic,
                catalyst_score=score,
                reasoning=reasoning,
            )
        )
        if len(catalysts) >= cfg.max_articles_per_symbol:
            break

    if not catalysts:
        return NewsIntelligenceSummary(
            symbol=symbol.upper(),
            status=DataStatus.AVAILABLE,
            duplicates_removed=duplicates_removed,
            stale_removed=stale_removed,
            notes=["All fetched articles were stale or duplicates"],
        )

    catalysts.sort(key=lambda c: (c.is_material, c.catalyst_score), reverse=True)
    top = catalysts[0]
    pos_c = sum(1 for c in catalysts if c.market_reaction == "POSITIVE")
    neg_c = sum(1 for c in catalysts if c.market_reaction == "NEGATIVE")
    dom = "POSITIVE" if pos_c > neg_c else ("NEGATIVE" if neg_c > pos_c else "NEUTRAL")

    return NewsIntelligenceSummary(
        symbol=symbol.upper(),
        status=DataStatus.AVAILABLE,
        catalysts=catalysts,
        duplicates_removed=duplicates_removed,
        stale_removed=stale_removed,
        top_catalyst=top,
        aggregate_score=top.catalyst_score,
        dominant_sentiment=dom,
    )
