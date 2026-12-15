#!/usr/bin/env bash
# Daily Trend (S1/S2) & Monthly Core (S5) EOD Paper Cron Wrapper (portable Mac & EC2)
# Zero live orders. Telegram stays OFF unless DAILY_TREND_TELEGRAM_ENABLED=true in .env.
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PY="${DAILY_TREND_PYTHON:-$REPO_DIR/venv/bin/python}"
if [[ ! -x "$PY" && -x "$HOME/breakout-scanner/venv/bin/python" ]]; then
  PY="$HOME/breakout-scanner/venv/bin/python"
fi

MARKET="${1:-all}"
MODE="${2:-daily}"
LOG_DIR="$REPO_DIR/data/daily_trend"
LOG_FILE="$LOG_DIR/cron.log"

mkdir -p "$LOG_DIR"
cd "$REPO_DIR"

{
  echo "============================================================"
  echo "[$(date '+%Y-%m-%d %H:%M:%S %Z')] START daily_trend market=$MARKET mode=$MODE"
  "$PY" -m daily_trend.runner --market "$MARKET" --mode "$MODE" --paper
  echo "[$(date '+%Y-%m-%d %H:%M:%S %Z')] DONE daily_trend market=$MARKET mode=$MODE"
} >> "$LOG_FILE" 2>&1
