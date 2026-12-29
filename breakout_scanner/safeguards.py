import logging
import os
import time
from datetime import datetime, timezone
from typing import Dict, Optional, Any
from .models import Setup

logger = logging.getLogger(__name__)

class ProductionSafeguards:
    """
    Phase 9: Production safeguards for live execution.
    Contains pre-trade checks and global circuit breakers to prevent catastrophic losses.
    """
    def __init__(self, cfg: dict):
        self.cfg = cfg or {}
        self.kill_switch_active = False
        self.kill_switch_source: Optional[str] = None
        self.kill_switch_reason: Optional[str] = None
        self.daily_pnl = 0.0
        safeguards_cfg = self.cfg.get('safeguards', {}) or {}
        risk_cfg = self.cfg.get('risk', {}) or {}
        raw_max_loss = safeguards_cfg.get('max_daily_loss_pct', risk_cfg.get('max_daily_loss_pct', 2.0))
        self.max_daily_loss = float(raw_max_loss) / 100.0
        self.last_rejection_reason: Optional[str] = None
        self.kill_switch_file = (
            os.getenv("KILL_SWITCH_FILE")
            or safeguards_cfg.get('kill_switch_file', "data/KILL_SWITCH")
        )
        self.check_kill_switch_triggers()

    def _currency_symbol(self) -> str:
        curr = str(self.cfg.get("currency", "") or "").upper()
        return "₹" if curr == "INR" else "$"

    def check_kill_switch_triggers(self) -> bool:
        """
        Evaluates environment variables and lockfile triggers.
        Returns True if kill switch is active or engaged.
        """
        if self.kill_switch_active:
            return True

        if os.getenv("KILL_SWITCH", "").lower() in ("true", "1", "yes"):
            self.engage_kill_switch("KILL_SWITCH environment variable is set", source="env")
            return True

        if self.kill_switch_file and os.path.exists(self.kill_switch_file):
            self.engage_kill_switch(f"Kill switch file trigger detected: {self.kill_switch_file}", source="file")
            return True

        return False

    def engage_kill_switch(self, reason: str, source: str = "manual"):
        """Immediately halts all new trading activity."""
        self.kill_switch_active = True
        self.kill_switch_source = source
        self.kill_switch_reason = reason
        logger.critical(f"🛑 KILL SWITCH ENGAGED: {reason}")
        
    def reset_kill_switch(self):
        """Manually re-enables trading."""
        self.kill_switch_active = False
        self.kill_switch_source = None
        self.kill_switch_reason = None
        logger.info("🟢 Kill switch disengaged. System active.")

    def reset_daily_loss_kill_switch(self) -> bool:
        """
        Auto-resets a daily-loss circuit-breaker kill switch on a new trading session.
        Never clears manual, env-var, or lockfile kill switches.
        """
        self.daily_pnl = 0.0
        if self.kill_switch_active and self.kill_switch_source == "daily_loss":
            logger.info("🔄 [SAFEGUARDS] New trading session detected. Resetting prior day's daily-loss kill switch.")
            self.reset_kill_switch()
            return True
        return False
        
    def check_stale_data(
        self,
        symbol: str,
        latest_timestamp: Optional[float],
        max_delay_seconds: Optional[int] = None,
        timeframe_seconds: int = 0
    ) -> bool:
        """
        Validates that the incoming market data is not severely delayed.
        Fails CLOSED if stale-data enforcement is enabled and timestamp is missing/invalid.
        Accounts for candle open timestamp semantics via timeframe_seconds.
        """
        # Check if stale data enforcement is disabled in config
        if not self.cfg.get('safeguards', {}).get('enforce_stale_data', True):
            return True

        if latest_timestamp is None or latest_timestamp <= 0:
            logger.warning(f"⚠️ Missing or invalid timestamp for {symbol} ({latest_timestamp}); failing closed.")
            return False

        if max_delay_seconds is None:
            max_delay_seconds = int(self.cfg.get('safeguards', {}).get(
                'max_stale_data_seconds',
                self.cfg.get('risk', {}).get('max_stale_data_seconds', 600)
            ))

        now = time.time()
        effective_close = (
            latest_timestamp + timeframe_seconds
            if (now - latest_timestamp) > timeframe_seconds and timeframe_seconds > 0
            else latest_timestamp
        )
        delay = now - effective_close
        if delay > max_delay_seconds:
            logger.warning(f"⚠️ Stale Data Detected for {symbol}: Data is {int(delay)}s old (Max allowed: {max_delay_seconds}s).")
            return False
        return True
        
    def check_daily_loss_limit(self, current_capital: float, portfolio_state: Optional[Any] = None) -> bool:
        """
        Circuit breaker that trips if the daily loss exceeds the defined threshold.
        Syncs with persistent portfolio state if provided.
        """
        if portfolio_state is not None:
            self.daily_pnl = portfolio_state.get_total_daily_pnl()
            if portfolio_state.circuit_breaker_tripped:
                if not self.kill_switch_active:
                    self.engage_kill_switch(
                        portfolio_state.circuit_breaker_reason or "Persistent Circuit Breaker Tripped",
                        source="daily_loss",
                    )
                return False

        max_loss_cash = current_capital * self.max_daily_loss
        if self.daily_pnl <= -max_loss_cash:
            if not self.kill_switch_active:
                curr_sym = self._currency_symbol()
                self.engage_kill_switch(
                    f"Daily loss limit reached (-{curr_sym}{abs(self.daily_pnl):.2f})",
                    source="daily_loss",
                )
            return False
        return True
        
    def check_liquidity_spread(self, symbol: str, bid: float, ask: float, volume: float) -> bool:
        """
        Prevents entering trades during flash crashes, low liquidity, or widened spreads.
        """
        spread_pct = ((ask - bid) / ask) * 100 if ask > 0 else 999.0
        safeguards_cfg = self.cfg.get('safeguards', {}) or {}
        risk_cfg = self.cfg.get('risk', {}) or {}
        max_spread_pct = safeguards_cfg.get('max_spread_pct', risk_cfg.get('max_spread_pct', 0.5))
        
        if spread_pct > max_spread_pct:
            logger.warning(f"⚠️ Spread too wide for {symbol}: {spread_pct:.2f}% (Max: {max_spread_pct}%)")
            return False
            
        min_volume = safeguards_cfg.get('min_liquidity_volume', risk_cfg.get('min_liquidity_volume', 10000))
        if volume is None or volume < min_volume:
            logger.warning(f"⚠️ Volume missing or too low for {symbol}: {volume} (Min: {min_volume})")
            return False
            
        return True
        
    def pre_trade_validation(
        self,
        setup: Setup,
        current_capital: float,
        current_timestamp: Optional[float] = None,
        timeframe_seconds: int = 0,
        bid: Optional[float] = None,
        ask: Optional[float] = None,
        volume: Optional[float] = None,
        is_estimated_spread: bool = False,
        quote_source: Optional[str] = None,
    ) -> bool:
        """
        Master gatekeeper function. Must return True before any order/alert is sent to live path.
        Enforces:
        1. Kill-switch check (env / lockfile / manual)
        2. Daily loss limit circuit breaker
        3. Stale / missing timestamp fail-closed detection
        4. Stop direction sanity check (long stop < entry; short stop > entry)
        5. Real vs estimated bid-ask spread provenance and liquidity floor
        6. Max structural stop risk cap
        """
        self.last_rejection_reason = None
        if self.kill_switch_active or self.check_kill_switch_triggers():
            self.last_rejection_reason = "KILL_SWITCH: Kill switch is active"
            logger.info(f"[{setup.symbol}] Trade rejected: Kill switch is active.")
            return False
            
        if not self.check_daily_loss_limit(current_capital):
            self.last_rejection_reason = "DAILY_LOSS_LIMIT: Daily loss limit breached"
            return False

        # Fail CLOSED on missing/invalid timestamp whenever stale-data enforcement is active
        if self.cfg.get('safeguards', {}).get('enforce_stale_data', True):
            if current_timestamp is None or current_timestamp <= 0:
                self.last_rejection_reason = "MISSING_TIMESTAMP: Market data timestamp is missing or invalid"
                logger.warning(f"⚠️ [{setup.symbol}] Missing/invalid candle timestamp ({current_timestamp}); failing closed.")
                return False
            if not self.check_stale_data(setup.symbol, current_timestamp, timeframe_seconds=timeframe_seconds):
                max_delay_seconds = int(self.cfg.get('safeguards', {}).get(
                    'max_stale_data_seconds',
                    self.cfg.get('risk', {}).get('max_stale_data_seconds', 600)
                ))
                self.last_rejection_reason = f"STALE_DATA: Market data exceeds {max_delay_seconds}s staleness cap"
                return False

        # Validate stop direction whenever entry & stop are present
        if setup.entry is not None and setup.stop is not None and setup.entry > 0 and setup.stop > 0:
            state_val = setup.state.value if hasattr(setup.state, "value") else str(setup.state or "")
            direction = getattr(setup, "direction", 0)
            if direction not in (1, -1):
                direction = 1 if state_val == "BUY" else (-1 if state_val == "SELL" else 0)
            if direction == 1 and setup.stop >= setup.entry:
                self.last_rejection_reason = f"INVALID_STOP_DIRECTION: Long stop {setup.stop} >= entry {setup.entry}"
                logger.warning(f"[{setup.symbol}] Trade rejected by safeguards: {self.last_rejection_reason}")
                return False
            if direction == -1 and setup.stop <= setup.entry:
                self.last_rejection_reason = f"INVALID_STOP_DIRECTION: Short stop {setup.stop} <= entry {setup.entry}"
                logger.warning(f"[{setup.symbol}] Trade rejected by safeguards: {self.last_rejection_reason}")
                return False

        # Record quote provenance explicitly so downstream consumers distinguish real vs estimated spreads
        if quote_source is not None:
            setattr(setup, "quote_source", quote_source)
        setattr(setup, "is_estimated_spread", bool(is_estimated_spread))

        if bid is not None and ask is not None:
            require_real_quote = bool(self.cfg.get('safeguards', {}).get('require_real_quote_spread', False))
            if is_estimated_spread:
                if require_real_quote:
                    self.last_rejection_reason = "ESTIMATED_SPREAD_REJECTED: Real bid/ask quote unavailable"
                    logger.warning(f"⚠️ [{setup.symbol}] Rejected: only estimated spread available and require_real_quote_spread=True.")
                    return False
                logger.info(f"ℹ️ [{setup.symbol}] Spread check using ESTIMATED spread (no real Level-1 bid/ask quote).")
            if volume is None:
                self.last_rejection_reason = "MISSING_VOLUME: Liquidity volume unavailable"
                logger.warning(f"⚠️ Missing liquidity volume for {setup.symbol}; rejecting without synthetic fallback.")
                return False
            if not self.check_liquidity_spread(setup.symbol, bid, ask, volume):
                self.last_rejection_reason = "SPREAD_OR_LIQUIDITY: Wide spread or insufficient volume"
                return False

        max_stop_pct = self.cfg.get('rejection_gate', {}).get(
            'max_stop_pct',
            self.cfg.get('risk', {}).get('max_stop_pct', 5.0)
        )
        if setup.risk_pct is not None and setup.risk_pct > max_stop_pct:
            self.last_rejection_reason = f"MAX_STOP_BREACHED: Risk {setup.risk_pct:.2f}% > max {max_stop_pct:.2f}%"
            logger.warning(f"[{setup.symbol}] Trade rejected by safeguards: Risk {setup.risk_pct:.2f}% > max {max_stop_pct:.2f}%")
            return False
            
        # If all checks pass, order/alert is allowed
        return True
