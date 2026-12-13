# Deployment, Configuration & Rollback Guide

> **Policy:** Do **NOT** deploy or merge to `main` automatically. Merge only after owner review of tests, backtest comparison, and live dry-run validation on the feature branch.

---

## 1. Database / State Migration Requirements
- **Existing Scanner State:** **Zero breaking migrations.** Existing `data/portfolio_state_<mkt>.json`, `data/alert_dedup_<mkt>.json`, and `logs/forward_test_ledger.jsonl` remain 100% compatible.
- **New Pre-Market Alert Store:** Created automatically on first run at `data/premarket_alerts.sqlite` (SQLite WAL mode, two tables: `premarket_alert_events` and `premarket_symbol_state`). No manual SQL migration required.

---

## 2. Environment Variables & Configuration Example

Add to `/home/ec2-user/breakout-scanner/.env` (keep `OVERNIGHT_INTELLIGENCE_ENABLED=false` during initial rollout):

```dotenv
# Feature flag (default false = existing scanner runs identically to main)
OVERNIGHT_INTELLIGENCE_ENABLED=false

# Primary News Provider (Free tier: 60 req/min)
FINNHUB_API_KEY=your_finnhub_api_key

# Primary Extended-Hours Quote Provider (already present as OPTIONS_ALPACA_* if configured)
ALPACA_API_KEY=your_alpaca_key
ALPACA_SECRET_KEY=your_alpaca_secret
ALPACA_DATA_FEED=iex

# Optional Upgrade: Longbridge OpenAPI (Free US LV1 pre-market + overnight up to 500 symbols)
# LONGBRIDGE_APP_KEY=your_longbridge_app_key
# LONGBRIDGE_APP_SECRET=your_longbridge_app_secret
# LONGBRIDGE_ACCESS_TOKEN=your_longbridge_access_token
# LONGBRIDGE_ENABLE_OVERNIGHT=true
```

Configuration file: `config/overnight_intelligence.yaml` (all thresholds externalized: `$5 / $7.50 / $10` targets, `5% / 3% / 1% / 0%` proximity tiers, `max_move_consumed_ratio: 0.60`, `min_score_to_alert: 65.0`, `max_daily_alerts: 5`).

---

## 3. Staged Rollout Procedure (After Owner Approves Merge)

1. **Stage A — Local Dry-Run Verification (No Telegram Dispatched):**
   ```bash
   ./venv/bin/python premarket_scan.py --symbols NVDA,MSFT,AMD,AVGO,META --dry-run
   ```
   Verify real Alpaca quotes, Finnhub news, dual `ET | SGT` timestamps, and zero errors.
2. **Stage B — Merge Feature Branch to `main`:**
   ```bash
   git checkout main
   git merge --no-ff feature/overnight-premarket-intelligence
   git push origin main
   ```
3. **Stage C — Deploy to EC2 With Feature Flag OFF (Verify Existing Scanner Unchanged):**
   ```bash
   ssh ec2-user@<EC2_HOST>
   cd /home/ec2-user/breakout-scanner
   git pull origin main
   sudo systemctl restart breakout-scanner
   sudo journalctl -u breakout-scanner -n 40 --no-pager
   ```
   Confirm existing US & NSE 1H scans run normally with all Section 13 bug fixes active.
4. **Stage D — Enable Pre-Market Intelligence (Shadow / Live):**
   - Run one manual pre-market scan during `07:30–09:15 ET` (`20:30–22:15 SGT` winter / `19:30–21:15 SGT` summer):
     ```bash
     ./venv/bin/python premarket_scan.py --dry-run
     ```
   - Once verified, set `OVERNIGHT_INTELLIGENCE_ENABLED=true` in `.env` and restart `breakout-scanner` to activate automatic `07:30`, `08:30`, and `09:05 America/New_York` pre-market scans.

---

## 4. Instant Rollback Procedure

### Option 1 — Instant Feature Kill Switch (Zero Git Revert, <10 Seconds)
```bash
# In /home/ec2-user/breakout-scanner/.env:
OVERNIGHT_INTELLIGENCE_ENABLED=false
sudo systemctl restart breakout-scanner
```
Immediately disables all pre-market scheduling while retaining all Section 13 critical bug fixes.

### Option 2 — Full Code Rollback to Pre-Merge `main`
```bash
cd /home/ec2-user/breakout-scanner
git checkout d7b613a   # or git revert -m 1 <merge_commit_sha>
sudo systemctl restart breakout-scanner
```
Remove `data/premarket_alerts.sqlite` if desired (`rm -f data/premarket_alerts.sqlite*`). Existing `data/portfolio_state_*.json` and `data/alert_dedup_*.json` remain intact.
