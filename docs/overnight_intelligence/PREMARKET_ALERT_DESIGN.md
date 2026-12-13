# Pre-Trigger Alert Engine & Market-Open Confirmation Design

## 1. Configurable Proximity Tiers (`config/overnight_intelligence.yaml`)
- Default tiers: `[5.0, 3.0, 1.0, 0.0]` (% distance below long breakout trigger / above short breakdown trigger).
- Trigger distance formula (long): `distance_pct = ((trigger - current_price) / current_price) * 100`.
  - Example: `prev_close = $100`, `trigger = $110`, `premarket_price = $106` → `distance = 3.77%` → matches the `5.0%` tier (`APPROACHING_TRIGGER`).
- Tighter tiers (`3%`, `1%`, `0%`) emit distinct, non-duplicate early warnings as price approaches the breakout level.

---

## 2. Ten-State Alert Lifecycle (`PreTriggerAlertState`)

```mermaid
stateDiagram-v2
    [*] --> OVERNIGHT_DETECTED: >=1% overnight gap
    [*] --> PREMARKET_OPPORTUNITY: >=1% premarket gap
    OVERNIGHT_DETECTED --> APPROACHING_TRIGGER: Within 5% / 3% / 1% of trigger
    PREMARKET_OPPORTUNITY --> APPROACHING_TRIGGER: Within 5% / 3% / 1% of trigger
    APPROACHING_TRIGGER --> TRIGGER_REACHED: Crossed overnight / regular
    APPROACHING_TRIGGER --> OPENING_CONFIRMATION_PENDING: Crossed in premarket (NEVER auto-entry)
    OPENING_CONFIRMATION_PENDING --> CONFIRMED_ENTRY: Post-09:30 ET continuation + valid spread + VWAP
    OPENING_CONFIRMATION_PENDING --> RETEST_OPPORTUNITY: Holding pivot cleanly / wait for retest
    OPENING_CONFIRMATION_PENDING --> LATE_CHASE: Move exhausted / overextended
    OPENING_CONFIRMATION_PENDING --> REJECTED: Opening reversal / wide spread / RISK_OFF
    APPROACHING_TRIGGER --> LATE_CHASE: >60% 5d expected move already gone
    APPROACHING_TRIGGER --> EXPIRED: Session closed
```

---

## 3. Session-Scoped SQLite WAL Deduplication (`PreTriggerAlertStore`)
- Database: `data/premarket_alerts.sqlite` (`PRAGMA journal_mode=WAL`).
- Primary key: `(session_date, symbol, event_key)` where `event_key = "<STATE>:t<tier>"` and `session_date` is resolved via `USMarketClock.trading_session_date()` (`America/New_York`, mapping Sunday/weekday `>= 20:00 ET` overnight sessions to the upcoming trading date).
- Uses atomic `INSERT OR IGNORE` so concurrent workers can never duplicate the same Telegram event, and automatically resets on every new US trading session!

---

## 4. Strict Separation of Pre-Market vs. Market-Open Confirmation (`open_confirmation.py`)
- **Hard Rule:** Pre-market momentum **never** emits `CONFIRMED_ENTRY`. Crossing the breakout trigger before 09:30 ET maps strictly to `OPENING_CONFIRMATION_PENDING` (`WAIT`).
- After regular market open (`09:30 ET`, recommended evaluation `09:45–09:46 ET` after initial 15m opening range):
  - Evaluates opening price vs. pre-market high/low (`ABOVE_PM_HIGH | INSIDE_PM_RANGE | BELOW_PM_LOW`),
  - Opening volume ratio,
  - **Actual L1 bid/ask spread** (if unavailable and `require_live_quotes_for_confirmed=true`, cannot confirm — holds at `WAIT FOR CONFIRMATION`),
  - Opening-Range Breakout (ORB),
  - Real intraday VWAP alignment,
  - Existing VCP breakout / retest quality,
  - Broad market `RISK_OFF` downside gate (blocks LONG confirmation when broad downside risk is active).
- Emits one of 6 explicit outcomes: `CONFIRMED BUY`, `CONFIRMED SELL`, `WAIT FOR RETEST`, `WAIT FOR CONFIRMATION`, `MOVE EXHAUSTED`, or `REJECTED`.
