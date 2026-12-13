"""
Nightly T+5 Shadow Paper-Trading Evaluator & Weekly Scorecard CLI.

Usage:
  ./venv/bin/python paper_eval.py --evaluate
  ./venv/bin/python paper_eval.py --report
  ./venv/bin/python paper_eval.py --evaluate --report
"""

from __future__ import annotations

import argparse
import logging
from pathlib import Path

from breakout_scanner.overnight_intelligence import ShadowPaperTradingLedger


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Shadow Paper-Trading Nightly Evaluator & Weekly Scorecard")
    parser.add_argument("--db", default="data/paper_trading/shadow_ledger.sqlite", help="Shadow ledger SQLite path")
    parser.add_argument("--evaluate", action="store_true", help="Evaluate open shadow paper trades through T+5")
    parser.add_argument("--report", action="store_true", help="Print and save weekly Markdown scorecard")
    parser.add_argument("--out", default="data/paper_trading/weekly_scorecard.md", help="Output path for Markdown scorecard")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="[%(asctime)s] [%(levelname)s] %(message)s")
    ledger = ShadowPaperTradingLedger(db_path=args.db)

    if args.evaluate:
        stats = ledger.evaluate_open_trades()
        print(f"Nightly paper evaluation complete: {stats}")

    if args.report or not args.evaluate:
        md = ledger.generate_scorecard_markdown()
        out_p = Path(args.out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(md, encoding="utf-8")
        print(md)
        print(f"Saved scorecard -> {out_p}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
