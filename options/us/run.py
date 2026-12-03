"""Standalone P4 US shadow REST observation runner CLI (zero import side effects).

Usage:
    venv/bin/python -m options.us.run --task verify
    venv/bin/python -m options.us.run --task h0-report
    OPTIONS_ENABLED=true OPTIONS_US_ENABLED=true venv/bin/python -m options.us.run --task morning
    OPTIONS_ENABLED=true OPTIONS_US_ENABLED=true venv/bin/python -m options.us.run --task entry
    OPTIONS_ENABLED=true OPTIONS_US_ENABLED=true venv/bin/python -m options.us.run --task exit
    OPTIONS_ENABLED=true OPTIONS_US_ENABLED=true venv/bin/python -m options.us.run --task panel40 --slot slot_1
    OPTIONS_ENABLED=true OPTIONS_US_ENABLED=true venv/bin/python -m options.us.run --task iv30

No Telegram alerts (P5), no WebSocket (P6), no trading-host calls (R5), no legacy imports.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Sequence

from options.core.flags import load_flags
from options.us.engine import UsShadowEngine
from options.us.signature import DEFAULT_SIGNATURE_PATH


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="P4 US Shadow REST Observation Runner")
    parser.add_argument(
        "--task",
        required=True,
        choices=("verify", "morning", "entry", "exit", "panel40", "iv30", "h0-report"),
    )
    parser.add_argument("--slot", default="slot_1", help="Slot label for --task panel40 (e.g. slot_1..slot_5)")
    parser.add_argument("--signature", type=Path, default=DEFAULT_SIGNATURE_PATH)
    parser.add_argument("--db-path", type=Path, default=None)
    parser.add_argument("--feed-validated", action="store_true")
    parser.add_argument("--feed-median-ratio", type=float, default=None)
    args = parser.parse_args(argv)

    flags = load_flags()
    with UsShadowEngine(
        flags=flags,
        signature_path=args.signature,
        db_path=args.db_path,
    ) as engine:
        if args.task == "verify":
            out = {
                "status": "VERIFIED",
                "signed_date": engine.package.signed_date,
                "signer": engine.package.signer,
                "h0_id": engine.package.h0_registry.experiment_id,
                "h0_sha256": engine.package.h0_registry.sha256,
                "h1a_id": engine.package.h1a_registry.experiment_id,
                "h1a_sha256": engine.package.h1a_registry.sha256,
                "h1b_id": engine.package.h1b_registry.experiment_id,
                "h1b_sha256": engine.package.h1b_registry.sha256,
                "universe_count": len(engine.package.universe_tickers),
                "deduped_universe_count": len(engine.deduped_universe),
                "universe_canonical_sha256": engine.package.universe_canonical_sha256,
                "panel40_canonical_sha256": engine.package.panel40_canonical_sha256,
                "not_covered": list(engine.package.not_covered_ids),
                "forward_start_date": engine.forward_start_date.isoformat(),
            }
        elif args.task == "morning":
            out = engine.run_morning_earnings_check()
        elif args.task == "entry":
            out = engine.run_entry_capture()
        elif args.task == "exit":
            out = engine.run_exit_capture()
        elif args.task == "panel40":
            out = engine.run_panel_40_sample(sample_slot=args.slot)
        elif args.task == "iv30":
            out = engine.run_daily_iv30_capture()
        elif args.task == "h0-report":
            out = engine.render_h0_report(
                feed_validation_completed=args.feed_validated,
                feed_validation_median_ratio=args.feed_median_ratio,
            )
        else:
            raise ValueError(f"Unsupported task: {args.task}")

    print(json.dumps(out, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
