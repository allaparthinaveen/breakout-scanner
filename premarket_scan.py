"""
Standalone CLI runner for Overnight & Pre-Market US Stock Intelligence.
Examples:
  ./venv/bin/python premarket_scan.py --dry-run
  ./venv/bin/python premarket_scan.py --symbols NVDA,AMD,MSFT --notify
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import logging
from pathlib import Path
from typing import List, Optional
from dotenv import find_dotenv, load_dotenv
import requests

from breakout_scanner.overnight_intelligence import (
    OpenConfirmationOutcome,
    OvernightIntelligenceConfig,
    OvernightIntelligenceEngine,
    PreTriggerAlertState,
    ShadowPaperTradingLedger,
    format_approaching_trigger_alert_html,
    format_open_confirmation_html,
    format_premarket_opportunity_report_html,
)
from breakout_scanner.run_logger import redact_secrets
from breakout_scanner.secrets import get_telegram_targets

_env = find_dotenv(usecwd=True)
if _env:
    load_dotenv(_env, override=False)
elif (Path.cwd() / ".env").is_file():
    load_dotenv(Path.cwd() / ".env", override=False)

logger = logging.getLogger("premarket_scan")


def dispatch_premarket_telegram(message: str) -> bool:
    targets = get_telegram_targets()
    if not targets:
        logger.warning("Telegram credentials missing; pre-market alert not sent.")
        return False
    all_ok = True
    for token, chat_id in targets:
        url = f"https://api.telegram.org/bot{token}/sendMessage"
        try:
            res = requests.post(
                url,
                json={"chat_id": chat_id, "text": message[:4000], "parse_mode": "HTML"},
                timeout=10,
            )
            if not res.ok:
                all_ok = False
                logger.error(f"Pre-market Telegram dispatch failed: HTTP {res.status_code}")
        except Exception as exc:
            all_ok = False
            safe_err, _ = redact_secrets(str(exc))
            logger.error(f"Pre-market Telegram error: {safe_err}")
    return all_ok


def run_premarket_cycle(
    cfg_path: str = "config/overnight_intelligence.yaml",
    symbols: Optional[List[str]] = None,
    notify: bool = False,
    dry_run: bool = False,
    paper_mode: bool = False,
    force: bool = False,
    paper_db_path: str = "data/paper_trading/shadow_ledger.sqlite",
) -> dict:
    cfg = OvernightIntelligenceConfig.from_yaml(cfg_path)
    engine = OvernightIntelligenceEngine(config=cfg)
    now = datetime.now(timezone.utc)

    # In shadow paper mode: strictly skip US weekends/holidays unless --force, and NEVER send prod Telegram alerts
    if paper_mode:
        notify = False
        ny_date = engine.clock.to_ny(now).date()
        if not force and not engine.clock.is_us_trading_day(ny_date):
            logger.info(f"[PAPER] Skipping pre-market scan: {ny_date} is not a US trading day.")
            return {
                "as_of_utc": now,
                "session_phase": engine.clock.session_phase(now).value,
                "session_date": engine.clock.trading_session_date(now),
                "symbols_scanned": 0,
                "top_opportunities": [],
                "all_evaluated": [],
                "dispatched_alerts": 0,
                "skipped_holiday": True,
            }

    result = engine.scan_watchlist(symbols=symbols, now_utc=now)
    top = result["top_opportunities"]
    dispatched = 0

    # Persist top pre-market candidates in SQLite so 09:46 ET --confirm-open can evaluate them
    if top and (not dry_run or paper_mode):
        engine.persist_candidates(top, now_utc=result["as_of_utc"])

    if paper_mode:
        ledger = ShadowPaperTradingLedger(db_path=paper_db_path, clock=engine.clock)
        paper_stats = ledger.record_premarket_scan(
            top_opportunities=top,
            all_evaluated=result.get("all_evaluated"),
            now_utc=result["as_of_utc"],
        )
        result["paper_stats"] = paper_stats
        logger.info(f"[PAPER] Logged pre-market scan: {paper_stats}")

    for opp in top:
        should_send = engine.pre_trigger.should_dispatch_alert(
            symbol=opp.symbol,
            state=opp.alert_state,
            tier_pct=opp.proximity_tier_hit,
            now_utc=result["as_of_utc"],
            record_if_new=(notify and not dry_run),
            meta={"score": opp.score.total_score, "decision": opp.decision},
        )
        if not should_send:
            continue
        msg = (
            format_approaching_trigger_alert_html(opp, clock=engine.clock)
            if opp.alert_state == PreTriggerAlertState.APPROACHING_TRIGGER
            else format_premarket_opportunity_report_html(opp, clock=engine.clock)
        )
        if notify and not dry_run:
            if dispatch_premarket_telegram(msg):
                dispatched += 1
        else:
            print(msg)
            print()

    result["dispatched_alerts"] = dispatched
    return result


def run_open_confirmation_cycle(
    cfg_path: str = "config/overnight_intelligence.yaml",
    symbols: Optional[List[str]] = None,
    notify: bool = False,
    dry_run: bool = False,
    paper_mode: bool = False,
    force: bool = False,
    paper_db_path: str = "data/paper_trading/shadow_ledger.sqlite",
) -> dict:
    """Evaluates persisted pre-market candidates after 09:30 ET market open (scheduled 09:46 ET)."""
    cfg = OvernightIntelligenceConfig.from_yaml(cfg_path)
    engine = OvernightIntelligenceEngine(config=cfg)
    now = datetime.now(timezone.utc)

    if paper_mode:
        notify = False
        ny_date = engine.clock.to_ny(now).date()
        if not force and not engine.clock.is_us_trading_day(ny_date):
            logger.info(f"[PAPER] Skipping open confirmation: {ny_date} is not a US trading day.")
            return {
                "as_of_utc": now,
                "session_date": engine.clock.trading_session_date(now),
                "candidates_evaluated": 0,
                "results": [],
                "dispatched_alerts": 0,
                "skipped_holiday": True,
            }

    results = engine.confirm_persisted_candidates(symbols=symbols, now_utc=now)
    dispatched = 0

    if paper_mode and results:
        sym_list = [r.symbol for r in results]
        open_quotes = engine.quote_router.fetch_extended_quotes(sym_list, now_utc=now)
        ledger = ShadowPaperTradingLedger(db_path=paper_db_path, clock=engine.clock)
        paper_stats = ledger.record_open_confirmation(results, open_quotes=open_quotes, now_utc=now)
        logger.info(f"[PAPER] Logged open confirmation: {paper_stats}")

    for res in results:
        if res.outcome in (OpenConfirmationOutcome.CONFIRMED_BUY, OpenConfirmationOutcome.CONFIRMED_SELL):
            state = PreTriggerAlertState.CONFIRMED_ENTRY
        elif res.outcome == OpenConfirmationOutcome.WAIT_FOR_RETEST:
            state = PreTriggerAlertState.RETEST_OPPORTUNITY
        elif res.outcome == OpenConfirmationOutcome.MOVE_EXHAUSTED:
            state = PreTriggerAlertState.LATE_CHASE
        elif res.outcome == OpenConfirmationOutcome.REJECTED:
            state = PreTriggerAlertState.REJECTED
        else:
            state = PreTriggerAlertState.OPENING_CONFIRMATION_PENDING

        should_send = engine.pre_trigger.should_dispatch_alert(
            symbol=res.symbol,
            state=state,
            tier_pct=0.0,
            now_utc=now,
            record_if_new=(notify and not dry_run),
            meta={"outcome": res.outcome.value, "open_price": res.open_price},
        )
        if not should_send:
            continue
        msg = format_open_confirmation_html(res, clock=engine.clock)
        if notify and not dry_run:
            if dispatch_premarket_telegram(msg):
                dispatched += 1
        else:
            print(msg)
            print()

    return {
        "as_of_utc": now,
        "session_date": engine.clock.trading_session_date(now),
        "candidates_evaluated": len(results),
        "results": results,
        "dispatched_alerts": dispatched,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Overnight & Pre-Market US Stock Intelligence Scanner")
    parser.add_argument("--config", default="config/overnight_intelligence.yaml")
    parser.add_argument("--symbols", default=None, help="Optional comma-separated US tickers")
    parser.add_argument("--confirm-open", action="store_true", help="Run post-09:30 ET market-open confirmation on persisted candidates")
    parser.add_argument("--paper", action="store_true", help="Shadow paper-trading mode (logs to SQLite ledger; never sends prod Telegram)")
    parser.add_argument("--force", action="store_true", help="Run even on US weekends/holidays (for manual testing)")
    parser.add_argument("--paper-db", default="data/paper_trading/shadow_ledger.sqlite", help="Shadow paper-trading SQLite path")
    parser.add_argument("--notify", action="store_true", help="Dispatch top deduplicated alerts to Telegram")
    parser.add_argument("--dry-run", action="store_true", help="Print formatted alerts without sending or recording")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="[%(asctime)s] [%(levelname)s] %(message)s")
    syms = [s.strip().upper() for s in args.symbols.split(",") if s.strip()] if args.symbols else None
    if args.confirm_open:
        res = run_open_confirmation_cycle(
            cfg_path=args.config,
            symbols=syms,
            notify=args.notify,
            dry_run=args.dry_run,
            paper_mode=args.paper,
            force=args.force,
            paper_db_path=args.paper_db,
        )
        print(
            f"Market-open confirmation complete (session={res['session_date']}): "
            f"candidates_evaluated={res['candidates_evaluated']}, dispatched={res['dispatched_alerts']}"
        )
        return 0
    res = run_premarket_cycle(
        cfg_path=args.config,
        symbols=syms,
        notify=args.notify,
        dry_run=args.dry_run,
        paper_mode=args.paper,
        force=args.force,
        paper_db_path=args.paper_db,
    )
    print(
        f"Pre-market scan complete ({res['session_phase']}, session={res['session_date']}): "
        f"scanned={res['symbols_scanned']}, top_opportunities={len(res['top_opportunities'])}, "
        f"dispatched={res['dispatched_alerts']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
