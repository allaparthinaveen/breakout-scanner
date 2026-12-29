#!/usr/bin/env python3
"""
Standalone CLI Runner for Daily Trend (`S1`/`S2`) & Monthly Core (`S5`)
=======================================================================
Usage:
  ./venv/bin/python -m daily_trend.runner --market nse --paper
  ./venv/bin/python -m daily_trend.runner --market us --paper
  ./venv/bin/python -m daily_trend.runner --market all --mode scorecard
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import logging
import os
from pathlib import Path
from typing import Dict, List, Optional

from dotenv import find_dotenv, load_dotenv
import requests

from .config import MarketDailyConfig, get_market_config
from .data import fetch_daily_universe
from .formatter import format_daily_eod_digest_html, format_scorecard_markdown
from .momentum_engine import MonthlyBasketPlan, compute_monthly_basket
from .paper_ledger import DailyTrendPaperLedger
from .swing_engine import build_daily_pivot_armed_candidates, scan_eod_swing_candidates

_env = find_dotenv(usecwd=True)
if _env:
    load_dotenv(_env, override=False)
elif (Path.cwd() / ".env").is_file():
    load_dotenv(Path.cwd() / ".env", override=False)

logging.basicConfig(level=logging.INFO, format="[%(asctime)s] [%(levelname)s] [daily_trend] %(message)s")
logger = logging.getLogger("daily_trend.runner")


def _dispatch_telegram(html_text: str) -> bool:
    if os.getenv("DAILY_TREND_TELEGRAM_ENABLED", "false").lower() != "true":
        logger.info("Telegram disabled (DAILY_TREND_TELEGRAM_ENABLED != true). Skipping dispatch.")
        return False
    token = os.getenv("DAILY_TREND_TELEGRAM_BOT_TOKEN") or os.getenv("TELEGRAM_BOT_TOKEN")
    chat_id = os.getenv("DAILY_TREND_TELEGRAM_CHAT_ID") or os.getenv("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        logger.warning("Telegram credentials missing; skipping dispatch.")
        return False
    try:
        res = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": html_text[:4000], "parse_mode": "HTML"},
            timeout=10,
        )
        if not res.ok:
            logger.error(f"Telegram dispatch failed: HTTP {res.status_code}")
            return False
        return True
    except Exception as exc:
        logger.error(f"Telegram dispatch error: {type(exc).__name__}")
        return False


def run_market_eod(
    market: str,
    ledger: DailyTrendPaperLedger,
    paper_mode: bool = True,
    force_monthly: bool = False,
    notify: bool = False,
    symbols_override: Optional[List[str]] = None,
) -> Dict[str, object]:
    cfg: MarketDailyConfig = get_market_config(market)
    logger.info(f"Fetching daily universe for {cfg.market} ({cfg.swing_strategy} + {cfg.monthly.strategy_name})...")
    frames = fetch_daily_universe(cfg, symbols=symbols_override)
    bench_df = frames.get(cfg.benchmark_symbol)
    logger.info(f"[{cfg.market}] Loaded {len(frames)} valid daily symbols (benchmark present: {bench_df is not None}).")

    # Safety guard: NEVER liquidate or act on missing/network-failed market data!
    min_required = 2 if symbols_override is not None else 20
    if bench_df is None or len(frames) < min_required:
        logger.error(
            f"[{cfg.market}] Data completeness guard triggered (loaded={len(frames)}, bench={bench_df is not None}). "
            "Skipping EOD signals and monthly rebalance to prevent false CASH liquidation."
        )
        return {
            "market": cfg.market,
            "as_of_date": None,
            "symbols_loaded": len(frames),
            "candidates": 0,
            "lifecycle": {},
            "monthly_plan": None,
            "scorecard": ledger.get_scorecard(cfg),
            "telegram_sent": False,
            "aborted_data_incomplete": True,
        }

    # 1. Process pending fills, exits, and trailing stops on existing paper positions
    lifecycle = ledger.process_pending_and_open_swings(frames, cfg)

    # 2. Execute any queued monthly rebalance at next session's open
    monthly_exec = ledger.execute_pending_monthly_rebalance(frames, cfg)
    if monthly_exec:
        logger.info(f"[{cfg.market}] Executed monthly rebalance: {monthly_exec}")

    # 3. Scan for new EOD Swing Breakout candidates
    acct = ledger.get_swing_equity_and_cash(cfg, frames)
    regime, candidates = scan_eod_swing_candidates(
        frames, cfg, equity=acct["mtm_equity"], free_cash=acct["free_cash"], active_symbols=acct["open_symbols"]
    )
    if paper_mode:
        queued = ledger.queue_eod_signals(candidates[: cfg.max_active_trades], cfg)
        logger.info(f"[{cfg.market}] Swing candidates={len(candidates)} | Newly queued for next Open={len(queued)}")

    # 3b. Arm coiled Daily 55-Day High leaders + backfill Phase 4 tripwire next-day outcomes
    try:
        from fast_trigger.tripwire import backfill_tripwire_outcomes, save_daily_armed_candidates
        _, daily_armed = build_daily_pivot_armed_candidates(frames, cfg, lookback=55, max_below_pivot_pct=5.0, min_rs60_pct=0.0)
        n_daily_armed = save_daily_armed_candidates(cfg.market, daily_armed, as_of_date=regime.get("as_of_date") or str(datetime.now(timezone.utc).date()))
        logger.info(f"[{cfg.market}] 🎯 Armed {n_daily_armed} Daily 55D High breakout tripwire(s) for next session.")
        n_bf = backfill_tripwire_outcomes("data/fast_trigger/tripwire_events.jsonl", frames)
        if n_bf:
            logger.info(f"[{cfg.market}] 📝 Backfilled Phase 4 outcomes for {n_bf} logged tripwire event(s).")
    except Exception as _arm_err:
        logger.warning(f"[{cfg.market}] Daily 55D tripwire arming/backfill skipped: {_arm_err}")

    # 4. Evaluate Monthly Core (`S5`) when rebalance is due (or forced)
    as_of = regime.get("as_of_date") or str(datetime.now(timezone.utc).date())
    monthly_plan: Optional[MonthlyBasketPlan] = None
    if force_monthly or ledger.is_monthly_rebalance_due(cfg, as_of, bench_df):
        m_st = ledger.get_monthly_state(cfg)
        m_curr_syms = list(m_st["holdings"].keys())
        monthly_plan = compute_monthly_basket(frames, cfg, equity=m_st["equity"], current_symbols=m_curr_syms)
        if paper_mode:
            ledger.queue_monthly_plan(monthly_plan, cfg)
            logger.info(
                f"[{cfg.market}] Queued Monthly Core plan ({monthly_plan.regime_label}, {len(monthly_plan.picks)} picks)"
            )

    # 5. Record equity snapshots & build scorecard + EOD digest
    scorecard = ledger.get_scorecard(cfg, frames)
    if paper_mode and regime.get("as_of_date"):
        ledger.record_equity_snapshot(
            cfg, "SWING", as_of, scorecard["swing_equity"], acct["free_cash"], scorecard["swing_open"], regime.get("close")
        )
        m_st_now = ledger.get_monthly_state(cfg)
        ledger.record_equity_snapshot(
            cfg, "MONTHLY", as_of, scorecard["monthly_equity"], m_st_now["cash"], scorecard["monthly_positions"], regime.get("close")
        )

    digest_html = format_daily_eod_digest_html(
        cfg, regime, candidates, lifecycle, scorecard, monthly_plan=monthly_plan, paper_mode=paper_mode
    )
    print(digest_html)

    sent = False
    if notify and not paper_mode:
        sent = _dispatch_telegram(digest_html)
    elif notify and paper_mode:
        # Paper digests only send if DAILY_TREND_TELEGRAM_ENABLED=true explicitly
        sent = _dispatch_telegram(digest_html)

    return {
        "market": cfg.market,
        "as_of_date": as_of,
        "symbols_loaded": len(frames),
        "candidates": len(candidates),
        "lifecycle": lifecycle,
        "monthly_plan": monthly_plan,
        "scorecard": scorecard,
        "telegram_sent": sent,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Daily Trend (S1/S2) & Monthly Core (S5) Paper/EOD Runner")
    parser.add_argument("--market", choices=["us", "nse", "all"], default="all")
    parser.add_argument("--mode", choices=["daily", "monthly", "scorecard"], default="daily")
    parser.add_argument("--paper", action="store_true", default=True, help="Run in paper-ledger mode (default ON)")
    parser.add_argument("--notify", action="store_true", default=False, help="Dispatch Telegram if DAILY_TREND_TELEGRAM_ENABLED=true")
    parser.add_argument("--db", default="data/daily_trend/paper_ledger.sqlite")
    parser.add_argument("--scorecard-out", default="data/daily_trend/scorecard.md")
    args = parser.parse_args()

    ledger = DailyTrendPaperLedger(args.db)
    markets = ["US", "NSE"] if args.market == "all" else [args.market.upper()]

    ran_scorecards: Dict[str, Dict[str, object]] = {}
    if args.mode != "scorecard":
        for m in markets:
            res = run_market_eod(
                m,
                ledger=ledger,
                paper_mode=args.paper,
                force_monthly=(args.mode == "monthly"),
                notify=args.notify,
            )
            ran_scorecards[m] = res["scorecard"]

    # Always display BOTH US and NSE in scorecard.md so single-market crons never erase the other market
    scorecards = [
        ran_scorecards[m] if m in ran_scorecards else ledger.get_scorecard(get_market_config(m))
        for m in ("US", "NSE")
    ]

    md = format_scorecard_markdown(scorecards, datetime.now(timezone.utc).isoformat())
    out_p = Path(args.scorecard_out)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    out_p.write_text(md, encoding="utf-8")
    print("\n" + md)


if __name__ == "__main__":
    main()
