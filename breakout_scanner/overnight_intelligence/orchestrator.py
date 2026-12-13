"""
Overnight & Pre-Market Intelligence Orchestrator.
Scans the existing US watchlist (215 stocks), reuses existing BreakoutEngine/MultiSymbolScanner
technical state, fetches actual extended-hours quotes & news via pluggable providers,
computes remaining $5/$7.50/$10 movement, ranks high-conviction opportunities (2-5/day or 0),
and manages pre-trigger early alerts + separate market-open confirmation.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence
import logging

import pandas as pd

from breakout_scanner.config import load_config
from breakout_scanner.engine import BreakoutEngine
from breakout_scanner.friction import MarketFrictionEngine
from breakout_scanner.models import Setup
from breakout_scanner.providers.yfinance_provider import YFinanceProvider

from .config import OvernightIntelligenceConfig
from .market_context import CORE_BENCHMARKS, build_market_context, classify_move_attribution
from .models import (
    DataStatus,
    ExtendedHoursQuote,
    MarketContextSnapshot,
    MoveStatus,
    OpenConfirmationOutcome,
    OpenConfirmationResult,
    PreMarketOpportunity,
    PreTriggerAlertState,
    RemainingMoveAssessment,
    SessionPhase,
    TechnicalContext,
)
from .news_intelligence import evaluate_news_for_symbol
from .open_confirmation import evaluate_market_open_confirmation
from .pre_trigger_engine import PreTriggerAlertEngine
from .providers import (
    AlpacaMarketNewsProvider,
    CompositeNewsRouter,
    CompositeQuoteRouter,
    FinnhubNewsProvider,
    LongbridgeProvider,
    USMarketClock,
    YFinanceFallbackProvider,
)
from .ranking import rank_opportunities, score_opportunity
from .remaining_move import evaluate_remaining_movement
from .technical_context import build_technical_context, compute_intraday_vwap

logger = logging.getLogger("overnight_intelligence.orchestrator")


class OvernightIntelligenceEngine:
    """
    Independent, reusable overnight & pre-market intelligence layer integrated
    cleanly alongside the existing VCP breakout scanner without altering its BUY/SELL rules.
    """

    def __init__(
        self,
        config: Optional[OvernightIntelligenceConfig] = None,
        quote_router: Optional[CompositeQuoteRouter] = None,
        news_router: Optional[CompositeNewsRouter] = None,
        ohlcv_provider: Optional[YFinanceProvider] = None,
        pre_trigger_engine: Optional[PreTriggerAlertEngine] = None,
        clock: Optional[USMarketClock] = None,
    ) -> None:
        self.cfg = config or OvernightIntelligenceConfig()
        self.clock = clock or USMarketClock()
        self.ohlcv_provider = ohlcv_provider or YFinanceProvider()
        self.base_scanner_cfg = (
            load_config(self.cfg.base_scanner_profile)
            if Path(self.cfg.base_scanner_profile).is_file()
            else {}
        )
        self.friction_engine = MarketFrictionEngine(self.base_scanner_cfg)
        self.pre_trigger = pre_trigger_engine or PreTriggerAlertEngine(
            config=self.cfg.pre_trigger,
            clock=self.clock,
        )
        self.quote_router = quote_router or self._build_default_quote_router()
        self.news_router = news_router or self._build_default_news_router()

    def _build_default_quote_router(self) -> CompositeQuoteRouter:
        registry = {
            "alpaca": lambda: AlpacaMarketNewsProvider(
                feed=self.cfg.providers.alpaca_feed,
                timeout_sec=self.cfg.providers.request_timeout_sec,
                clock=self.clock,
            ),
            "longbridge": lambda: LongbridgeProvider(
                enable_overnight=self.cfg.providers.longbridge_enable_overnight,
                clock=self.clock,
            ),
            "finnhub": lambda: FinnhubNewsProvider(
                timeout_sec=self.cfg.providers.request_timeout_sec,
                clock=self.clock,
            ),
            "yfinance": lambda: YFinanceFallbackProvider(
                base_provider=self.ohlcv_provider,
                clock=self.clock,
            ),
        }
        provs = [registry[name]() for name in self.cfg.providers.quote_providers if name in registry]
        return CompositeQuoteRouter(provs)

    def _build_default_news_router(self) -> CompositeNewsRouter:
        registry = {
            "finnhub": lambda: FinnhubNewsProvider(
                timeout_sec=self.cfg.providers.request_timeout_sec,
                clock=self.clock,
            ),
            "alpaca": lambda: AlpacaMarketNewsProvider(
                feed=self.cfg.providers.alpaca_feed,
                timeout_sec=self.cfg.providers.request_timeout_sec,
                clock=self.clock,
            ),
            "longbridge": lambda: LongbridgeProvider(
                enable_overnight=self.cfg.providers.longbridge_enable_overnight,
                clock=self.clock,
            ),
        }
        provs = [registry[name]() for name in self.cfg.providers.news_providers if name in registry]
        return CompositeNewsRouter(provs)

    def load_watchlist(self, watchlist_path: Optional[str] = None) -> List[str]:
        path = Path(watchlist_path or self.cfg.watchlist_file)
        if not path.is_file():
            return []
        symbols: List[str] = []
        for raw in path.read_text(encoding="utf-8").splitlines():
            sym = raw.split("#")[0].split(",")[0].strip().upper()
            if sym and sym not in symbols:
                symbols.append(sym)
        return symbols

    def evaluate_symbol(
        self,
        symbol: str,
        quote: ExtendedHoursQuote,
        market_context: MarketContextSnapshot,
        existing_setup: Optional[Setup] = None,
        df_1h: Optional[pd.DataFrame] = None,
        df_daily: Optional[pd.DataFrame] = None,
        df_intraday_today: Optional[pd.DataFrame] = None,
        fetch_news: bool = True,
        now_utc: Optional[datetime] = None,
    ) -> PreMarketOpportunity:
        now = now_utc or datetime.now(timezone.utc)
        sym = symbol.upper()

        # Run existing BreakoutEngine if 1H or daily bars supplied and setup wasn't passed in
        setup = existing_setup
        if setup is None:
            if df_1h is not None and not df_1h.empty:
                engine = BreakoutEngine(self.base_scanner_cfg, sym)
                setup = engine.run(df_1h)
            elif df_daily is not None and not df_daily.empty and len(df_daily) >= 55:
                engine = BreakoutEngine(self.base_scanner_cfg, sym)
                setup = engine.run(df_daily)

        # Populate avg daily volume from daily bars if provider didn't supply it
        if quote.avg_daily_volume is None and df_daily is not None and not df_daily.empty and "Volume" in df_daily:
            adv = float(pd.to_numeric(df_daily["Volume"], errors="coerce").tail(20).mean())
            if adv > 0:
                quote.avg_daily_volume = round(adv, 1)
                if quote.premarket_volume is not None and quote.premarket_rvol is None:
                    # Typical pre-market baseline ~5% of ADV
                    pm_base = adv * 0.05
                    if pm_base > 0:
                        quote.premarket_rvol = round(quote.premarket_volume / pm_base, 2)
                        quote.rvol_baseline_desc = "premarket_vol / (5% of 20D ADV)"

        technical = build_technical_context(
            symbol=sym,
            setup=setup,
            quote=quote,
            df_1h=df_1h,
            df_daily=df_daily,
            df_intraday_today=df_intraday_today,
        )

        remaining_move = evaluate_remaining_movement(
            symbol=sym,
            quote=quote,
            technical=technical,
            daily_df=df_daily,
            config=self.cfg.dollar_targets,
            friction_engine=self.friction_engine,
        )

        raw_news = (
            self.news_router.fetch_company_news(sym, lookback_hours=self.cfg.news.max_article_age_hours, now_utc=now)
            if fetch_news
            else []
        )
        news_summary = evaluate_news_for_symbol(
            symbol=sym,
            articles=raw_news,
            gap_pct=quote.gap_pct,
            move_consumed_ratio=remaining_move.move_consumed_ratio,
            config=self.cfg.news,
            now_utc=now,
        )

        attribution = classify_move_attribution(
            symbol=sym,
            stock_gap_pct=quote.gap_pct,
            market_ctx=market_context,
            has_material_company_news=bool(news_summary.top_catalyst and news_summary.top_catalyst.is_material),
        )

        score_breakdown, liq_label, rejections = score_opportunity(
            quote=quote,
            technical=technical,
            news=news_summary,
            remaining_move=remaining_move,
            market_context=market_context,
            ranking_cfg=self.cfg.ranking,
            liquidity_cfg=self.cfg.liquidity,
        )

        alert_state, tier_hit, decision = self.pre_trigger.determine_state(
            quote=quote,
            technical=technical,
            remaining_move=remaining_move,
            has_rejections=bool(rejections),
            now_utc=now,
        )

        dir_label = "LONG CANDIDATE" if technical.direction == 1 else (
            "SHORT CANDIDATE" if technical.direction == -1 else "NEUTRAL"
        )

        reason_parts = []
        if rejections:
            reason_parts.append("Rejected: " + "; ".join(rejections[:2]))
        else:
            if technical.distance_to_trigger_pct is not None:
                reason_parts.append(f"{technical.distance_to_trigger_pct:.2f}% from {technical.setup_label} trigger")
            if remaining_move.remaining_upside_usd is not None:
                reason_parts.append(f"est. ${remaining_move.remaining_upside_usd:.2f} remaining upside ({remaining_move.move_status.value})")
            if news_summary.top_catalyst is not None:
                reason_parts.append(f"catalyst={news_summary.top_catalyst.category.value}")
            reason_parts.append(f"attribution={attribution}")

        return PreMarketOpportunity(
            symbol=sym,
            direction=technical.direction,
            direction_label=dir_label,
            alert_state=alert_state,
            decision=decision,
            quote=quote,
            technical=technical,
            news=news_summary,
            remaining_move=remaining_move,
            market_context=market_context,
            move_attribution=attribution,
            liquidity_assessment=liq_label,
            score=score_breakdown,
            rejection_reasons=rejections,
            reasoning="; ".join(reason_parts),
            proximity_tier_hit=tier_hit,
            generated_at_utc=now,
        )

    def _fetch_missing_daily_ohlcv(
        self,
        symbols: Sequence[str],
        daily_dfs: Dict[str, pd.DataFrame],
    ) -> Dict[str, pd.DataFrame]:
        """
        Fetches 6-month daily OHLCV for any symbols not already supplied by caller so
        BreakoutEngine, ATR, resistance pivots, and ADV always run in live scans.
        """
        out = dict(daily_dfs)
        missing = [s for s in symbols if s not in out]
        if not missing:
            return out

        # Prefer fast batched yfinance download when scanning multiple symbols with default YFinanceProvider
        use_batch = len(missing) > 1 and isinstance(self.ohlcv_provider, YFinanceProvider)
        if use_batch:
            try:
                import yfinance as yf
                raw = yf.download(
                    tickers=list(missing),
                    period="6mo",
                    interval="1d",
                    group_by="ticker",
                    auto_adjust=False,
                    progress=False,
                    threads=True,
                )
                if raw is not None and not raw.empty:
                    if isinstance(raw.columns, pd.MultiIndex):
                        lvl0 = set(raw.columns.get_level_values(0))
                        for sym in missing:
                            if sym not in lvl0:
                                continue
                            try:
                                sub = raw[sym][["Open", "High", "Low", "Close", "Volume"]].dropna()
                                if len(sub) >= 20:
                                    out[sym] = sub
                            except Exception:
                                continue
                    else:
                        sub = raw[["Open", "High", "Low", "Close", "Volume"]].dropna()
                        if len(sub) >= 20 and len(missing) == 1:
                            out[missing[0]] = sub
            except Exception as exc:
                logger.warning(f"Batched daily OHLCV download failed ({type(exc).__name__}); falling back per symbol.")

        # Fill any still-missing symbols (or injected/mock ohlcv_provider in tests)
        still_missing = [s for s in missing if s not in out]
        for sym in still_missing:
            try:
                df_d = self.ohlcv_provider.candles(sym, period="6mo", interval="1d")
                if df_d is not None and not df_d.empty and len(df_d) >= 20:
                    out[sym] = df_d
            except Exception:
                continue
        return out

    def scan_watchlist(
        self,
        symbols: Optional[Sequence[str]] = None,
        existing_setups: Optional[Dict[str, Setup]] = None,
        daily_dfs: Optional[Dict[str, pd.DataFrame]] = None,
        hourly_dfs: Optional[Dict[str, pd.DataFrame]] = None,
        now_utc: Optional[datetime] = None,
        auto_fetch_ohlcv: bool = True,
    ) -> Dict[str, object]:
        """
        Runs the full overnight/pre-market scan across the US watchlist:
        1. Fetches benchmark quotes + macro news -> MarketContextSnapshot
        2. Fetches extended-hours quotes in batches across all symbols
        3. Auto-loads 6mo daily OHLCV for symbols without caller-supplied DataFrames
        4. Evaluates technical + remaining move first, fetches company news only for
           promising pre-screened symbols (preserving Finnhub 60 rpm budget!)
        5. Ranks top opportunities (0 opportunities is an explicit valid outcome)
        """
        now = now_utc or datetime.now(timezone.utc)
        sym_list = [s.upper() for s in (symbols or self.load_watchlist())]
        existing_setups = existing_setups or {}
        daily_dfs = dict(daily_dfs) if daily_dfs is not None else {}
        hourly_dfs = hourly_dfs or {}
        if auto_fetch_ohlcv and sym_list:
            daily_dfs = self._fetch_missing_daily_ohlcv(sym_list, daily_dfs)

        bench_quotes = self.quote_router.fetch_extended_quotes(CORE_BENCHMARKS, now_utc=now)
        macro_news = self.news_router.fetch_macro_news(lookback_hours=24, now_utc=now)
        market_ctx = build_market_context(bench_quotes, macro_news=macro_news, now_utc=now)

        quotes = self.quote_router.fetch_extended_quotes(sym_list, now_utc=now)

        # Two-stage scan: fast technical + remaining-move screen first, then news for promising tickers
        all_evaluated: List[PreMarketOpportunity] = []
        for sym in sym_list:
            q = quotes.get(sym)
            if q is None:
                continue
            d_df = daily_dfs.get(sym)
            h_df = hourly_dfs.get(sym)
            setup = existing_setups.get(sym)

            # Fast pre-screen: only hit news API if symbol has gap >= 0.5% or active setup / near trigger
            prelim = self.evaluate_symbol(
                symbol=sym,
                quote=q,
                market_context=market_ctx,
                existing_setup=setup,
                df_1h=h_df,
                df_daily=d_df,
                fetch_news=False,
                now_utc=now,
            )
            promising = (
                not prelim.remaining_move.is_exhausted
                and (
                    prelim.technical.setup_label in ("VCP", "Breakout", "Retest")
                    or (prelim.technical.distance_to_trigger_pct is not None and prelim.technical.distance_to_trigger_pct <= 5.0)
                    or (q.gap_pct is not None and abs(q.gap_pct) >= 1.5)
                )
            )
            if promising:
                opp = self.evaluate_symbol(
                    symbol=sym,
                    quote=q,
                    market_context=market_ctx,
                    existing_setup=setup,
                    df_1h=h_df,
                    df_daily=d_df,
                    fetch_news=True,
                    now_utc=now,
                )
            else:
                opp = prelim
            all_evaluated.append(opp)

        top_ranked = rank_opportunities(all_evaluated, self.cfg.ranking)
        return {
            "as_of_utc": now,
            "session_phase": self.clock.session_phase(now).value,
            "session_date": self.clock.trading_session_date(now),
            "symbols_scanned": len(sym_list),
            "market_context": market_ctx,
            "all_evaluated": all_evaluated,
            "top_opportunities": top_ranked,
        }

    def confirm_at_open(
        self,
        opportunity: PreMarketOpportunity,
        open_quote: ExtendedHoursQuote,
        opening_bars_df: Optional[pd.DataFrame] = None,
        avg_first_15m_volume: Optional[float] = None,
        now_utc: Optional[datetime] = None,
    ) -> PreMarketOpportunity:
        """Evaluates regular-session open confirmation and updates alert state."""
        res = evaluate_market_open_confirmation(
            symbol=opportunity.symbol,
            direction=opportunity.direction,
            premarket_quote=opportunity.quote,
            open_quote=open_quote,
            technical=opportunity.technical,
            remaining_move=opportunity.remaining_move,
            market_context=opportunity.market_context,
            opening_bars_df=opening_bars_df,
            avg_first_15m_volume=avg_first_15m_volume,
            liquidity_cfg=self.cfg.liquidity,
            now_utc=now_utc,
        )
        opportunity.open_confirmation = res
        if res.outcome in (OpenConfirmationOutcome.CONFIRMED_BUY, OpenConfirmationOutcome.CONFIRMED_SELL):
            opportunity.alert_state = PreTriggerAlertState.CONFIRMED_ENTRY
            opportunity.decision = "CONFIRMED"
        elif res.outcome == OpenConfirmationOutcome.WAIT_FOR_RETEST:
            opportunity.alert_state = PreTriggerAlertState.RETEST_OPPORTUNITY
            opportunity.decision = "WAIT"
        elif res.outcome == OpenConfirmationOutcome.MOVE_EXHAUSTED:
            opportunity.alert_state = PreTriggerAlertState.LATE_CHASE
            opportunity.decision = "REJECTED"
        elif res.outcome == OpenConfirmationOutcome.REJECTED:
            opportunity.alert_state = PreTriggerAlertState.REJECTED
            opportunity.decision = "REJECTED"
        else:
            opportunity.alert_state = PreTriggerAlertState.OPENING_CONFIRMATION_PENDING
            opportunity.decision = "WAIT"
        return opportunity

    def persist_candidates(
        self,
        opportunities: Sequence[PreMarketOpportunity],
        now_utc: Optional[datetime] = None,
    ) -> int:
        """Persists pre-market candidate snapshots in SQLite for 09:46 ET open confirmation."""
        now = now_utc or datetime.now(timezone.utc)
        session_date = self.clock.trading_session_date(now)
        saved = 0
        for opp in opportunities:
            payload: Dict[str, Any] = {
                "symbol": opp.symbol,
                "direction": opp.direction,
                "premarket_high": opp.quote.premarket_high,
                "premarket_low": opp.quote.premarket_low,
                "premarket_price": opp.quote.effective_price,
                "prev_close": opp.quote.prev_close,
                "premarket_volume": opp.quote.premarket_volume,
                "avg_daily_volume": opp.quote.avg_daily_volume,
                "setup_label": opp.technical.setup_label,
                "existing_state": opp.technical.existing_state,
                "breakout_trigger": opp.technical.breakout_trigger,
                "support_level": opp.technical.support_level,
                "resistance_level": opp.technical.resistance_level,
                "is_exhausted": opp.remaining_move.is_exhausted,
                "is_late_chase": opp.remaining_move.is_late_chase,
                "move_status": opp.remaining_move.move_status.value,
                "score": opp.score.total_score,
            }
            self.pre_trigger.store.save_candidate(session_date, opp.symbol, payload, now_utc=now)
            saved += 1
        return saved

    def _fetch_opening_bars(self, symbol: str) -> Optional[pd.DataFrame]:
        """Fetches recent 5-minute intraday bars for regular-session open confirmation."""
        for prov in self.quote_router.providers:
            if not prov.is_configured():
                continue
            try:
                df = prov.fetch_intraday_bars(symbol, interval="5m", lookback_bars=30)
                if df is not None and not df.empty:
                    return df
            except Exception:
                continue
        return None

    def confirm_persisted_candidates(
        self,
        symbols: Optional[Sequence[str]] = None,
        now_utc: Optional[datetime] = None,
    ) -> List[OpenConfirmationResult]:
        """
        Loads today's persisted pre-market candidates (or explicit symbol subset),
        fetches live regular-session quotes & 5-minute opening bars, and evaluates
        market-open confirmation (09:46 ET).
        """
        now = now_utc or datetime.now(timezone.utc)
        session_date = self.clock.trading_session_date(now)
        candidates = self.pre_trigger.store.load_candidates(session_date)
        if symbols:
            wanted = {s.upper() for s in symbols}
            candidates = [c for c in candidates if str(c.get("symbol", "")).upper() in wanted]
        if not candidates:
            return []

        sym_list = [str(c["symbol"]).upper() for c in candidates]
        bench_quotes = self.quote_router.fetch_extended_quotes(CORE_BENCHMARKS, now_utc=now)
        market_ctx = build_market_context(bench_quotes, macro_news=[], now_utc=now)
        open_quotes = self.quote_router.fetch_extended_quotes(sym_list, now_utc=now)

        results: List[OpenConfirmationResult] = []
        ny_today = self.clock.to_ny(now).date()
        for c in candidates:
            sym = str(c["symbol"]).upper()
            oq = open_quotes.get(sym)
            if oq is None:
                oq = ExtendedHoursQuote(
                    symbol=sym,
                    provider="none",
                    session_phase=SessionPhase.REGULAR,
                    as_of_utc=now,
                    quote_status=DataStatus.UNAVAILABLE,
                )

            raw_bars = self._fetch_opening_bars(sym)
            opening_bars = None
            if raw_bars is not None and not raw_bars.empty:
                try:
                    idx_ny = raw_bars.index.tz_convert("America/New_York") if raw_bars.index.tz is not None else raw_bars.index.tz_localize("UTC").tz_convert("America/New_York")
                    today_mask = (idx_ny.date == ny_today) & (idx_ny.time >= datetime.strptime("09:30", "%H:%M").time())
                    sub = raw_bars.loc[today_mask]
                    if not sub.empty:
                        opening_bars = sub
                except Exception:
                    opening_bars = raw_bars.tail(6)

            vwap, vwap_status = compute_intraday_vwap(opening_bars)
            pm_q = ExtendedHoursQuote(
                symbol=sym,
                provider="persisted_premarket",
                session_phase=SessionPhase.PREMARKET,
                as_of_utc=now,
                prev_close=c.get("prev_close"),
                premarket_price=c.get("premarket_price"),
                premarket_high=c.get("premarket_high"),
                premarket_low=c.get("premarket_low"),
                premarket_volume=c.get("premarket_volume"),
                avg_daily_volume=c.get("avg_daily_volume"),
            )
            tech = TechnicalContext(
                symbol=sym,
                direction=int(c.get("direction", 1)),
                existing_state=str(c.get("existing_state", "CONTRACTION")),
                setup_label=str(c.get("setup_label", "VCP")),
                breakout_trigger=c.get("breakout_trigger"),
                support_level=c.get("support_level"),
                resistance_level=c.get("resistance_level"),
                intraday_vwap=vwap,
                vwap_status=vwap_status,
            )
            rm = RemainingMoveAssessment(
                symbol=sym,
                direction=int(c.get("direction", 1)),
                realistic_entry=c.get("premarket_price"),
                stop_loss=None,
                target_1=None,
                target_2=None,
                expected_5d_move_usd=None,
                already_moved_usd=None,
                move_consumed_ratio=None,
                remaining_upside_usd=None,
                remaining_downside_usd=None,
                distance_to_next_resistance_usd=None,
                risk_reward_ratio=None,
                estimated_friction_usd=None,
                estimated_friction_r=None,
                volatility_regime="NORMAL",
                move_status=MoveStatus(c.get("move_status", "EARLY")),
                is_late_chase=bool(c.get("is_late_chase", False)),
                is_exhausted=bool(c.get("is_exhausted", False)),
            )
            adv = c.get("avg_daily_volume")
            avg_15m_vol = (float(adv) * 0.08) if (adv and float(adv) > 0) else None
            res = evaluate_market_open_confirmation(
                symbol=sym,
                direction=int(c.get("direction", 1)),
                premarket_quote=pm_q,
                open_quote=oq,
                technical=tech,
                remaining_move=rm,
                market_context=market_ctx,
                opening_bars_df=opening_bars,
                avg_first_15m_volume=avg_15m_vol,
                liquidity_cfg=self.cfg.liquidity,
                now_utc=now,
            )
            results.append(res)
        return results
