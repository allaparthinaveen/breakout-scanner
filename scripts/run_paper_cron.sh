#!/usr/bin/env bash
# Shadow Paper-Trading Cron Runner (portable: macOS & Linux/EC2)
# Strictly zero live broker orders & zero production Telegram alerts.
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PY="${PAPER_PYTHON:-$REPO_DIR/venv/bin/python}"
if [[ ! -x "$PY" && -x "$HOME/breakout-scanner/venv/bin/python" ]]; then
  PY="$HOME/breakout-scanner/venv/bin/python"
fi
LOG_DIR="$REPO_DIR/data/paper_trading"
LOG_FILE="$LOG_DIR/cron.log"
MODE="${1:-premarket}"

mkdir -p "$LOG_DIR"
cd "$REPO_DIR"

{
  echo "============================================================"
  echo "[$(date '+%Y-%m-%d %H:%M:%S %Z')] START shadow paper job: mode=$MODE (branch=$(git rev-parse --abbrev-ref HEAD 2>/dev/null || echo unknown))"
  if [[ ! -f "$REPO_DIR/premarket_scan.py" ]]; then
    echo "SKIP: premarket_scan.py not present on current git branch."
    exit 0
  fi
  case "$MODE" in
    premarket)
      "$PY" "$REPO_DIR/premarket_scan.py" --paper
      ;;
    confirm)
      "$PY" "$REPO_DIR/premarket_scan.py" --confirm-open --paper
      ;;
    evaluate)
      "$PY" "$REPO_DIR/paper_eval.py" --evaluate --report
      ;;
    *)
      echo "Unknown mode: $MODE (expected premarket | confirm | evaluate)"
      exit 1
      ;;
  esac
  echo "[$(date '+%Y-%m-%d %H:%M:%S %Z')] DONE shadow paper job: mode=$MODE"
} >> "$LOG_FILE" 2>&1
