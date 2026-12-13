"""
Standalone Shadow Runner for Fast-Trigger Module (Workstream B).
Gated by FAST_TRIGGER_ENABLED=true in .env (default OFF). Strictly log-only; zero Telegram alerts.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import logging
from pathlib import Path

from fast_trigger import (
    ArmedListStore,
    FastTriggerConfig,
    FastTriggerPoller,
    TriggerLogStore,
    build_paired_comparison,
    evaluate_variants_for_candidate,
    fill_outcomes_store,
    format_comparison_markdown,
)

logger = logging.getLogger("fast_trigger.runner")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Fast-Trigger US Shadow Poller & Reporter (Log-Only)")
    parser.add_argument("--poll-once", action="store_true", help="Run one closed-bar shadow poll across armed US symbols")
    parser.add_argument("--fill-outcomes", action="store_true", help="Fill post-trigger R/MAE/MFE outcomes for logged triggers")
    parser.add_argument("--report", action="store_true", help="Generate paired variant comparison report")
    parser.add_argument("--clear-armed", action="store_true", help="Clear armed list at US session end")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="[%(asctime)s] [%(levelname)s] %(message)s")
    cfg = FastTriggerConfig.from_env()
    base = Path(cfg.data_dir)
    base.mkdir(parents=True, exist_ok=True)
    armed_store = ArmedListStore(str(base / "armed_list.json"))
    trig_store = TriggerLogStore(str(base / "triggers.jsonl"))
    outcomes_path = str(base / "outcomes.jsonl")

    if args.clear_armed:
        armed_store.clear_session()
        print("Cleared armed list.")
        return 0

    if args.report:
        triggers = trig_store.load_all()
        outcomes = []
        if Path(outcomes_path).is_file():
            outcomes = [json.loads(ln) for ln in Path(outcomes_path).read_text().splitlines() if ln.strip()]
        rep = build_paired_comparison(triggers, outcomes)
        md = format_comparison_markdown(rep)
        out_md = base / "comparison_report.md"
        out_md.write_text(md, encoding="utf-8")
        print(md)
        return 0

    if not cfg.enabled:
        logger.info("FAST_TRIGGER_ENABLED is false (default OFF). Exiting without polling.")
        return 0

    poller = FastTriggerPoller(cfg)
    now = datetime.now(timezone.utc)
    armed = armed_store.load()
    if args.poll_once and armed:
        syms = [c.symbol for c in armed]
        b5 = poller.fetch_closed_bars(syms, 5, now_utc=now)
        b15 = poller.fetch_closed_bars(syms, 15, now_utc=now)
        b1h = poller.fetch_closed_bars(syms, 60, now_utc=now)
        fired = trig_store.fired_keys()
        new_events = []
        for cand in armed:
            evs = evaluate_variants_for_candidate(
                cand,
                bars_5m=b5.get(cand.symbol),
                bars_15m=b15.get(cand.symbol),
                bars_1h=b1h.get(cand.symbol),
                now_utc=now,
                t3_atr_buffer=cfg.t3_atr_buffer,
                already_fired_keys=fired,
            )
            new_events.extend(evs)
        n_written = trig_store.append_new(new_events)
        print(f"Fast-trigger poll complete: armed={len(armed)}, new_triggers_logged={n_written}")

    if args.fill_outcomes:
        triggers = trig_store.load_all()
        syms = sorted({t["symbol"] for t in triggers})
        b5 = poller.fetch_closed_bars(syms, 5, now_utc=now)
        n_upd = fill_outcomes_store(str(base / "triggers.jsonl"), outcomes_path, b5, cfg.cost_scenarios_rt)
        print(f"Fast-trigger outcome fill complete: updated={n_upd}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
