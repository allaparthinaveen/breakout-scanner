"""
Pre-Trigger Alert Engine & Session-Scoped SQLite State Machine (Section 7).
Detects stocks approaching their existing breakout trigger BEFORE regular open
using configurable proximity tiers (e.g., 5%, 3%, 1%, 0% reached), manages all
10 required alert states, prevents duplicate Telegram notifications for the same
event, and automatically resets per US trading session (America/New_York).
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
import json
import sqlite3

from .config import PreTriggerConfig
from .models import (
    DataStatus,
    ExtendedHoursQuote,
    MoveStatus,
    PreTriggerAlertState,
    RemainingMoveAssessment,
    SessionPhase,
    TechnicalContext,
)
from .providers.base import USMarketClock


class PreTriggerAlertStore:
    """
    SQLite WAL state & deduplication store keyed by (session_date, symbol, event_key).
    Resets cleanly on every new US trading session date.
    """

    def __init__(self, db_path: str = "data/premarket_alerts.sqlite") -> None:
        self.db_path = str(db_path)
        p = Path(self.db_path)
        if p.parent and str(p.parent) != ".":
            p.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _init_db(self) -> None:
        with sqlite3.connect(self.db_path, timeout=10.0) as conn:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS premarket_alert_events (
                    session_date TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    event_key TEXT NOT NULL,
                    state TEXT NOT NULL,
                    tier_pct REAL,
                    recorded_at_utc TEXT NOT NULL,
                    meta_json TEXT,
                    PRIMARY KEY (session_date, symbol, event_key)
                );
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS premarket_symbol_state (
                    session_date TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    current_state TEXT NOT NULL,
                    updated_at_utc TEXT NOT NULL,
                    PRIMARY KEY (session_date, symbol)
                );
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS premarket_candidates (
                    session_date TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    updated_at_utc TEXT NOT NULL,
                    PRIMARY KEY (session_date, symbol)
                );
                """
            )
            conn.commit()

    def has_alerted(self, session_date: str, symbol: str, event_key: str) -> bool:
        with sqlite3.connect(self.db_path, timeout=10.0) as conn:
            row = conn.execute(
                "SELECT 1 FROM premarket_alert_events WHERE session_date = ? AND symbol = ? AND event_key = ?",
                (session_date, symbol.upper(), event_key),
            ).fetchone()
            return row is not None

    def record_alert(
        self,
        session_date: str,
        symbol: str,
        event_key: str,
        state: PreTriggerAlertState,
        tier_pct: Optional[float] = None,
        meta: Optional[Dict[str, Any]] = None,
        now_utc: Optional[datetime] = None,
    ) -> bool:
        """
        Atomically inserts the event key using INSERT OR IGNORE so concurrent
        workers never emit duplicate alerts. Returns True if newly recorded.
        """
        ts = (now_utc or datetime.now(timezone.utc)).isoformat()
        sym = symbol.upper()
        with sqlite3.connect(self.db_path, timeout=10.0) as conn:
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO premarket_alert_events
                (session_date, symbol, event_key, state, tier_pct, recorded_at_utc, meta_json)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (session_date, sym, event_key, state.value, tier_pct, ts, json.dumps(meta or {})),
            )
            conn.execute(
                """
                INSERT INTO premarket_symbol_state (session_date, symbol, current_state, updated_at_utc)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(session_date, symbol) DO UPDATE SET
                    current_state = excluded.current_state,
                    updated_at_utc = excluded.updated_at_utc
                """,
                (session_date, sym, state.value, ts),
            )
            conn.commit()
            return cur.rowcount == 1

    def get_symbol_state(self, session_date: str, symbol: str) -> Optional[PreTriggerAlertState]:
        with sqlite3.connect(self.db_path, timeout=10.0) as conn:
            row = conn.execute(
                "SELECT current_state FROM premarket_symbol_state WHERE session_date = ? AND symbol = ?",
                (session_date, symbol.upper()),
            ).fetchone()
            if row:
                try:
                    return PreTriggerAlertState(row[0])
                except Exception:
                    return None
        return None

    def save_candidate(
        self,
        session_date: str,
        symbol: str,
        payload: Dict[str, Any],
        now_utc: Optional[datetime] = None,
    ) -> None:
        """Persists a pre-market candidate snapshot for 09:46 ET market-open confirmation."""
        ts = (now_utc or datetime.now(timezone.utc)).isoformat()
        with sqlite3.connect(self.db_path, timeout=10.0) as conn:
            conn.execute(
                """
                INSERT INTO premarket_candidates (session_date, symbol, payload_json, updated_at_utc)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(session_date, symbol) DO UPDATE SET
                    payload_json = excluded.payload_json,
                    updated_at_utc = excluded.updated_at_utc
                """,
                (session_date, symbol.upper(), json.dumps(payload), ts),
            )
            conn.commit()

    def load_candidates(self, session_date: str) -> List[Dict[str, Any]]:
        """Loads persisted pre-market candidates for the given US trading session date."""
        with sqlite3.connect(self.db_path, timeout=10.0) as conn:
            rows = conn.execute(
                "SELECT payload_json FROM premarket_candidates WHERE session_date = ? ORDER BY symbol ASC",
                (session_date,),
            ).fetchall()
        out: List[Dict[str, Any]] = []
        for (raw,) in rows:
            try:
                out.append(json.loads(raw))
            except Exception:
                continue
        return out

    def prune_old_sessions(self, keep_session_date: str) -> int:
        with sqlite3.connect(self.db_path, timeout=10.0) as conn:
            cur = conn.execute(
                "DELETE FROM premarket_alert_events WHERE session_date < ?",
                (keep_session_date,),
            )
            conn.execute(
                "DELETE FROM premarket_symbol_state WHERE session_date < ?",
                (keep_session_date,),
            )
            conn.execute(
                "DELETE FROM premarket_candidates WHERE session_date < ?",
                (keep_session_date,),
            )
            conn.commit()
            return int(cur.rowcount or 0)


class PreTriggerAlertEngine:
    """
    Evaluates distance to existing breakout triggers, maps into the 10-state
    lifecycle, and enforces session-scoped event deduplication.
    """

    def __init__(
        self,
        config: Optional[PreTriggerConfig] = None,
        store: Optional[PreTriggerAlertStore] = None,
        clock: Optional[USMarketClock] = None,
    ) -> None:
        self.cfg = config or PreTriggerConfig()
        self.store = store or PreTriggerAlertStore(self.cfg.alert_db_path)
        self.clock = clock or USMarketClock()
        # Sort configured proximity tiers descending (e.g. [5.0, 3.0, 1.0, 0.0])
        self.tiers_desc = sorted([float(x) for x in self.cfg.proximity_tiers_pct], reverse=True)

    def match_proximity_tier(self, distance_to_trigger_pct: Optional[float]) -> Optional[float]:
        """
        Returns the tightest configured proximity threshold satisfied:
        - distance <= 0.0  -> 0.0 (trigger reached / crossed)
        - 0 < distance <= 1.0 -> 1.0
        - 1.0 < distance <= 3.0 -> 3.0
        - 3.0 < distance <= 5.0 -> 5.0
        - distance > max(tiers) -> None
        """
        if distance_to_trigger_pct is None:
            return None
        if distance_to_trigger_pct <= 0.0:
            return 0.0
        # Find smallest positive tier >= distance
        pos_tiers = sorted(t for t in self.tiers_desc if t > 0.0)
        for tier in pos_tiers:
            if distance_to_trigger_pct <= tier + 1e-9:
                return tier
        return None

    def determine_state(
        self,
        quote: ExtendedHoursQuote,
        technical: TechnicalContext,
        remaining_move: RemainingMoveAssessment,
        has_rejections: bool,
        now_utc: Optional[datetime] = None,
    ) -> Tuple[PreTriggerAlertState, Optional[float], str]:
        """
        Determines the PreTriggerAlertState, matched proximity tier, and decision label.
        Pre-market momentum NEVER directly emits CONFIRMED_ENTRY (regular-session confirmation required).
        """
        now = now_utc or datetime.now(timezone.utc)
        phase = quote.session_phase

        # Stale quote check
        if quote.quote_status == DataStatus.STALE:
            return PreTriggerAlertState.REJECTED, None, "REJECTED"

        # Critical exhaustion / late-chase rule
        if remaining_move.is_exhausted or remaining_move.move_status == MoveStatus.EXHAUSTED:
            return PreTriggerAlertState.LATE_CHASE, None, "REJECTED"

        if has_rejections:
            return PreTriggerAlertState.REJECTED, None, "REJECTED"

        if remaining_move.is_late_chase:
            return PreTriggerAlertState.LATE_CHASE, None, "REJECTED"

        # Expired / closed market guard (checked AFTER hard rejections so rejected setups never show WAIT)
        if phase == SessionPhase.CLOSED:
            return PreTriggerAlertState.EXPIRED, None, "WAIT"

        # Retest setup detected by existing BreakoutEngine
        if technical.setup_label == "Retest":
            return PreTriggerAlertState.RETEST_OPPORTUNITY, 0.0, "WAIT"

        tier = self.match_proximity_tier(technical.distance_to_trigger_pct)

        if phase == SessionPhase.OVERNIGHT:
            if tier is not None and tier == 0.0:
                return PreTriggerAlertState.TRIGGER_REACHED, 0.0, "WAIT"
            if tier is not None:
                return PreTriggerAlertState.APPROACHING_TRIGGER, tier, "APPROACHING"
            if quote.gap_pct is not None and abs(quote.gap_pct) >= 1.0:
                return PreTriggerAlertState.OVERNIGHT_DETECTED, None, "WATCH"
            return PreTriggerAlertState.EXPIRED, None, "WAIT"

        if phase == SessionPhase.PREMARKET:
            if tier is not None and tier == 0.0:
                # Trigger crossed pre-market -> pending regular-market open confirmation
                return PreTriggerAlertState.OPENING_CONFIRMATION_PENDING, 0.0, "WAIT"
            if tier is not None:
                return PreTriggerAlertState.APPROACHING_TRIGGER, tier, "APPROACHING"
            if quote.gap_pct is not None and abs(quote.gap_pct) >= 1.0:
                return PreTriggerAlertState.PREMARKET_OPPORTUNITY, None, "WATCH"
            return PreTriggerAlertState.EXPIRED, None, "WAIT"

        # Regular session: pre-trigger engine flags TRIGGER_REACHED / APPROACHING;
        # OpenConfirmationEngine upgrades to CONFIRMED_ENTRY when regular open confirms
        if tier is not None and tier == 0.0:
            return PreTriggerAlertState.TRIGGER_REACHED, 0.0, "WAIT"
        if tier is not None:
            return PreTriggerAlertState.APPROACHING_TRIGGER, tier, "APPROACHING"
        return PreTriggerAlertState.EXPIRED, None, "WAIT"

    def should_dispatch_alert(
        self,
        symbol: str,
        state: PreTriggerAlertState,
        tier_pct: Optional[float],
        now_utc: Optional[datetime] = None,
        record_if_new: bool = True,
        meta: Optional[Dict[str, Any]] = None,
    ) -> bool:
        """
        Checks session-scoped deduplication. Returns True only if this (session, symbol, state, tier)
        event has not already been alerted today.
        """
        if state in (PreTriggerAlertState.EXPIRED, PreTriggerAlertState.REJECTED, PreTriggerAlertState.LATE_CHASE):
            return False
        now = now_utc or datetime.now(timezone.utc)
        session_date = self.clock.trading_session_date(now)
        tier_tag = f"t{tier_pct:g}" if tier_pct is not None else "none"
        event_key = f"{state.value}:{tier_tag}"

        if self.store.has_alerted(session_date, symbol, event_key):
            return False
        if record_if_new:
            return self.store.record_alert(
                session_date=session_date,
                symbol=symbol,
                event_key=event_key,
                state=state,
                tier_pct=tier_pct,
                meta=meta,
                now_utc=now,
            )
        return True
