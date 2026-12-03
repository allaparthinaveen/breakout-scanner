"""Write-once SQLite storage for P4 US shadow observation (ledger + H0 + panel40 + IV30).

Hard rules:
- ``ledger_rows`` is managed via ``options.core.ledger.OptionsLedger`` (write-once triggers +
  ``config_hash`` verification).
- ``h0_events``, ``panel_40_samples``, and ``iv30_daily_history`` are ALSO strictly write-once
  (SQLite ``BEFORE UPDATE`` and ``BEFORE DELETE`` abort triggers).
- Operational state tables (``morning_earnings_fetches``, ``open_shadow_positions``) are kept
  strictly separate from immutable observation logs.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from options.core.data_quality import EarningsFetchRecord
from options.core.ledger import LedgerRow, OptionsLedger, RegistryIntegrityError
from options.core.types import EarningsTiming, Market

UTC = timezone.utc

_AUX_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS h0_events (
    event_id TEXT PRIMARY KEY,
    experiment_id TEXT NOT NULL,
    config_hash TEXT NOT NULL,
    underlying TEXT NOT NULL,
    earnings_date TEXT NOT NULL,
    entry_session_date TEXT NOT NULL,
    is_burn_in INTEGER NOT NULL,
    passed_volume_gate INTEGER NOT NULL,
    stale_quote_excluded INTEGER NOT NULL,
    call_symbol TEXT,
    put_symbol TEXT,
    entry_spread_pct REAL,
    round_trip_cost_pct REAL,
    passed_cost_gate INTEGER NOT NULL,
    earnings_revalidation_json TEXT NOT NULL,
    volume_gate_json TEXT NOT NULL,
    rejection_reason TEXT,
    created_ts TEXT NOT NULL
);

CREATE TRIGGER IF NOT EXISTS trg_h0_events_no_update
BEFORE UPDATE ON h0_events
BEGIN
    SELECT RAISE(ABORT, 'h0_events is write-once: UPDATE forbidden');
END;

CREATE TRIGGER IF NOT EXISTS trg_h0_events_no_delete
BEFORE DELETE ON h0_events
BEGIN
    SELECT RAISE(ABORT, 'h0_events is write-once: DELETE forbidden');
END;

CREATE TABLE IF NOT EXISTS panel_40_samples (
    sample_id TEXT PRIMARY KEY,
    sample_ts_utc TEXT NOT NULL,
    bucket TEXT NOT NULL,
    underlying TEXT NOT NULL,
    symbol TEXT NOT NULL,
    expiry TEXT NOT NULL,
    dte INTEGER NOT NULL,
    bid REAL,
    ask REAL,
    mid REAL,
    spread_pct REAL,
    quote_ts_utc TEXT,
    quote_age_sec REAL,
    iv REAL,
    is_burn_in INTEGER NOT NULL,
    note TEXT NOT NULL
);

CREATE TRIGGER IF NOT EXISTS trg_panel40_no_update
BEFORE UPDATE ON panel_40_samples
BEGIN
    SELECT RAISE(ABORT, 'panel_40_samples is write-once: UPDATE forbidden');
END;

CREATE TRIGGER IF NOT EXISTS trg_panel40_no_delete
BEFORE DELETE ON panel_40_samples
BEGIN
    SELECT RAISE(ABORT, 'panel_40_samples is write-once: DELETE forbidden');
END;

CREATE TABLE IF NOT EXISTS iv30_daily_history (
    capture_id TEXT PRIMARY KEY,
    capture_date TEXT NOT NULL,
    capture_ts_utc TEXT NOT NULL,
    bucket TEXT NOT NULL,
    underlying TEXT NOT NULL,
    call_symbol TEXT,
    put_symbol TEXT,
    dte INTEGER,
    call_iv REAL,
    put_iv REAL,
    atm_iv_mid REAL,
    spot REAL,
    call_bid REAL,
    call_ask REAL,
    put_bid REAL,
    put_ask REAL,
    is_burn_in INTEGER NOT NULL
);

CREATE TRIGGER IF NOT EXISTS trg_iv30_no_update
BEFORE UPDATE ON iv30_daily_history
BEGIN
    SELECT RAISE(ABORT, 'iv30_daily_history is write-once: UPDATE forbidden');
END;

CREATE TRIGGER IF NOT EXISTS trg_iv30_no_delete
BEFORE DELETE ON iv30_daily_history
BEGIN
    SELECT RAISE(ABORT, 'iv30_daily_history is write-once: DELETE forbidden');
END;

CREATE TABLE IF NOT EXISTS morning_earnings_fetches (
    entry_session_date TEXT NOT NULL,
    underlying TEXT NOT NULL,
    earnings_date TEXT,
    timing TEXT NOT NULL,
    source TEXT NOT NULL,
    fetched_ts_utc TEXT NOT NULL,
    PRIMARY KEY (entry_session_date, underlying)
);

CREATE TABLE IF NOT EXISTS open_shadow_positions (
    signal_id TEXT PRIMARY KEY,
    experiment_id TEXT NOT NULL,
    strategy_id TEXT NOT NULL,
    strategy_version TEXT NOT NULL,
    config_hash TEXT NOT NULL,
    implied_move_method TEXT NOT NULL,
    underlying TEXT NOT NULL,
    earnings_date TEXT NOT NULL,
    entry_session_date TEXT NOT NULL,
    exit_session_date TEXT NOT NULL,
    exit_time_local TEXT NOT NULL,
    is_burn_in INTEGER NOT NULL,
    call_symbol TEXT NOT NULL,
    put_symbol TEXT NOT NULL,
    spot_entry REAL,
    entry_call_json TEXT NOT NULL,
    entry_put_json TEXT NOT NULL,
    method_b_json TEXT NOT NULL,
    volume_gate_json TEXT NOT NULL,
    earnings_revalidation_json TEXT NOT NULL,
    entry_ts_utc TEXT NOT NULL,
    closed_ts_utc TEXT
);
"""


class UsShadowStore:
    """Unified US shadow SQLite store backed by write-once triggers."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self.ledger = OptionsLedger(self.db_path)
        self._conn = sqlite3.connect(str(self.db_path))
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA busy_timeout=5000;")
        self._conn.executescript(_AUX_SCHEMA_SQL)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()
        self.ledger.close()

    def __enter__(self) -> UsShadowStore:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def verify_h0_hash(self, experiment_id: str, config_hash: str) -> None:
        """Refuse to start if h0_events contains rows for experiment_id with another hash."""
        cur = self._conn.execute(
            "SELECT DISTINCT config_hash FROM h0_events WHERE experiment_id = ?",
            (experiment_id,),
        )
        hashes = {str(r["config_hash"]) for r in cur.fetchall()}
        if hashes and hashes != {config_hash}:
            raise RegistryIntegrityError(
                f"H0 experiment {experiment_id!r} hash mismatch: db={sorted(hashes)}, runner={config_hash!r}"
            )

    def record_ledger_row_idempotent(self, row: LedgerRow) -> bool:
        return self.ledger.record_idempotent(row)

    def record_h0_event_idempotent(self, row: Mapping[str, Any]) -> bool:
        """Write-once idempotent insert into ``h0_events``."""
        self.verify_h0_hash(str(row["experiment_id"]), str(row["config_hash"]))
        cur = self._conn.execute(
            "SELECT event_id, config_hash FROM h0_events WHERE event_id = ?",
            (row["event_id"],),
        )
        existing = cur.fetchone()
        if existing is not None:
            if str(existing["config_hash"]) != str(row["config_hash"]):
                raise RegistryIntegrityError(
                    f"Existing h0_event {row['event_id']!r} conflicts on config_hash"
                )
            return False

        self._conn.execute(
            """
            INSERT INTO h0_events (
                event_id, experiment_id, config_hash, underlying, earnings_date,
                entry_session_date, is_burn_in, passed_volume_gate, stale_quote_excluded,
                call_symbol, put_symbol, entry_spread_pct, round_trip_cost_pct,
                passed_cost_gate, earnings_revalidation_json, volume_gate_json,
                rejection_reason, created_ts
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(row["event_id"]),
                str(row["experiment_id"]),
                str(row["config_hash"]),
                str(row["underlying"]),
                str(row["earnings_date"]),
                str(row["entry_session_date"]),
                1 if row["is_burn_in"] else 0,
                1 if row["passed_volume_gate"] else 0,
                1 if row["stale_quote_excluded"] else 0,
                row.get("call_symbol"),
                row.get("put_symbol"),
                row.get("entry_spread_pct"),
                row.get("round_trip_cost_pct"),
                1 if row["passed_cost_gate"] else 0,
                json.dumps(row["earnings_revalidation"], sort_keys=True),
                json.dumps(row["volume_gate"], sort_keys=True),
                row.get("rejection_reason"),
                str(row["created_ts"]),
            ),
        )
        self._conn.commit()
        return True

    def record_panel40_sample_idempotent(self, row: Mapping[str, Any]) -> bool:
        cur = self._conn.execute(
            "SELECT sample_id FROM panel_40_samples WHERE sample_id = ?",
            (row["sample_id"],),
        )
        if cur.fetchone() is not None:
            return False
        self._conn.execute(
            """
            INSERT INTO panel_40_samples (
                sample_id, sample_ts_utc, bucket, underlying, symbol, expiry, dte,
                bid, ask, mid, spread_pct, quote_ts_utc, quote_age_sec, iv, is_burn_in, note
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(row["sample_id"]),
                str(row["sample_ts_utc"]),
                str(row["bucket"]),
                str(row["underlying"]),
                str(row["symbol"]),
                str(row["expiry"]),
                int(row["dte"]),
                row.get("bid"),
                row.get("ask"),
                row.get("mid"),
                row.get("spread_pct"),
                row.get("quote_ts_utc"),
                row.get("quote_age_sec"),
                row.get("iv"),
                1 if row["is_burn_in"] else 0,
                str(row.get("note", "information_only_not_part_of_h0_verdict")),
            ),
        )
        self._conn.commit()
        return True

    def record_iv30_daily_idempotent(self, row: Mapping[str, Any]) -> bool:
        cur = self._conn.execute(
            "SELECT capture_id FROM iv30_daily_history WHERE capture_id = ?",
            (row["capture_id"],),
        )
        if cur.fetchone() is not None:
            return False
        self._conn.execute(
            """
            INSERT INTO iv30_daily_history (
                capture_id, capture_date, capture_ts_utc, bucket, underlying,
                call_symbol, put_symbol, dte, call_iv, put_iv, atm_iv_mid, spot,
                call_bid, call_ask, put_bid, put_ask, is_burn_in
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(row["capture_id"]),
                str(row["capture_date"]),
                str(row["capture_ts_utc"]),
                str(row["bucket"]),
                str(row["underlying"]),
                row.get("call_symbol"),
                row.get("put_symbol"),
                row.get("dte"),
                row.get("call_iv"),
                row.get("put_iv"),
                row.get("atm_iv_mid"),
                row.get("spot"),
                row.get("call_bid"),
                row.get("call_ask"),
                row.get("put_bid"),
                row.get("put_ask"),
                1 if row["is_burn_in"] else 0,
            ),
        )
        self._conn.commit()
        return True

    def save_morning_earnings_fetch(
        self, entry_session_date: date, record: EarningsFetchRecord
    ) -> None:
        self._conn.execute(
            """
            INSERT OR REPLACE INTO morning_earnings_fetches (
                entry_session_date, underlying, earnings_date, timing, source, fetched_ts_utc
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                entry_session_date.isoformat(),
                record.underlying.upper(),
                record.earnings_date.isoformat() if record.earnings_date else None,
                record.timing.value,
                record.source,
                record.fetched_ts.astimezone(UTC).isoformat(),
            ),
        )
        self._conn.commit()

    def load_morning_earnings_fetch(
        self, entry_session_date: date, underlying: str
    ) -> EarningsFetchRecord | None:
        cur = self._conn.execute(
            """
            SELECT * FROM morning_earnings_fetches
            WHERE entry_session_date = ? AND underlying = ?
            """,
            (entry_session_date.isoformat(), underlying.upper()),
        )
        r = cur.fetchone()
        if r is None:
            return None
        return EarningsFetchRecord(
            underlying=str(r["underlying"]),
            market=Market.US,
            earnings_date=date.fromisoformat(r["earnings_date"]) if r["earnings_date"] else None,
            timing=EarningsTiming(str(r["timing"])),
            source=str(r["source"]),
            fetched_ts=datetime.fromisoformat(str(r["fetched_ts_utc"])).astimezone(UTC),
        )

    def save_open_position(self, pos: Mapping[str, Any]) -> bool:
        cur = self._conn.execute(
            "SELECT signal_id FROM open_shadow_positions WHERE signal_id = ?",
            (pos["signal_id"],),
        )
        if cur.fetchone() is not None:
            return False
        self._conn.execute(
            """
            INSERT INTO open_shadow_positions (
                signal_id, experiment_id, strategy_id, strategy_version, config_hash,
                implied_move_method, underlying, earnings_date, entry_session_date,
                exit_session_date, exit_time_local, is_burn_in, call_symbol, put_symbol,
                spot_entry, entry_call_json, entry_put_json, method_b_json,
                volume_gate_json, earnings_revalidation_json, entry_ts_utc, closed_ts_utc
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)
            """,
            (
                str(pos["signal_id"]),
                str(pos["experiment_id"]),
                str(pos["strategy_id"]),
                str(pos["strategy_version"]),
                str(pos["config_hash"]),
                str(pos["implied_move_method"]),
                str(pos["underlying"]),
                str(pos["earnings_date"]),
                str(pos["entry_session_date"]),
                str(pos["exit_session_date"]),
                str(pos["exit_time_local"]),
                1 if pos["is_burn_in"] else 0,
                str(pos["call_symbol"]),
                str(pos["put_symbol"]),
                pos.get("spot_entry"),
                json.dumps(pos["entry_call"], sort_keys=True),
                json.dumps(pos["entry_put"], sort_keys=True),
                json.dumps(pos["method_b"], sort_keys=True),
                json.dumps(pos["volume_gate"], sort_keys=True),
                json.dumps(pos["earnings_revalidation"], sort_keys=True),
                str(pos["entry_ts_utc"]),
            ),
        )
        self._conn.commit()
        return True

    def fetch_due_open_positions(self, exit_session_date: date) -> list[dict[str, Any]]:
        cur = self._conn.execute(
            """
            SELECT * FROM open_shadow_positions
            WHERE closed_ts_utc IS NULL AND exit_session_date <= ?
            ORDER BY exit_session_date, signal_id
            """,
            (exit_session_date.isoformat(),),
        )
        out: list[dict[str, Any]] = []
        for r in cur.fetchall():
            d = dict(r)
            d["entry_call"] = json.loads(d["entry_call_json"])
            d["entry_put"] = json.loads(d["entry_put_json"])
            d["method_b"] = json.loads(d["method_b_json"])
            d["volume_gate"] = json.loads(d["volume_gate_json"])
            d["earnings_revalidation"] = json.loads(d["earnings_revalidation_json"])
            out.append(d)
        return out

    def mark_position_closed(self, signal_id: str, closed_ts_utc: str) -> None:
        self._conn.execute(
            "UPDATE open_shadow_positions SET closed_ts_utc = ? WHERE signal_id = ?",
            (closed_ts_utc, signal_id),
        )
        self._conn.commit()

    def summarize_h0_events(
        self,
        *,
        experiment_id: str = "H0-US-v2",
        forward_start_date: date = date(2027, 1, 4),
        min_valid_gated_events: int = 30,
        min_passing_fraction: float = 0.80,
        feed_validation_completed: bool = False,
        feed_validation_median_ratio: float | None = None,
        max_median_spread_ratio: float = 1.5,
    ) -> dict[str, Any]:
        """Compute mechanical H0-US-v2 report with ALL signed mandatory outputs."""
        cur = self._conn.execute(
            "SELECT * FROM h0_events WHERE experiment_id = ? ORDER BY entry_session_date, event_id",
            (experiment_id,),
        )
        rows = [dict(r) for r in cur.fetchall()]

        burn_in_count = 0
        forward_candidates = 0
        stale_quote_exclusion_count = 0
        all_valid_non_stale = 0
        all_valid_pass = 0
        valid_gated_events_count = 0
        gated_pass_count = 0

        for r in rows:
            entry_d = date.fromisoformat(str(r["entry_session_date"]))
            if r["is_burn_in"] == 1 or entry_d < forward_start_date:
                burn_in_count += 1
                continue
            forward_candidates += 1
            if r["stale_quote_excluded"] == 1:
                stale_quote_exclusion_count += 1
                continue
            if r["round_trip_cost_pct"] is None:
                continue
            all_valid_non_stale += 1
            if r["passed_cost_gate"] == 1:
                all_valid_pass += 1
            if r["passed_volume_gate"] == 1:
                valid_gated_events_count += 1
                if r["passed_cost_gate"] == 1:
                    gated_pass_count += 1

        stale_rate = (
            stale_quote_exclusion_count / forward_candidates
            if forward_candidates > 0
            else None
        )
        all_events_pass_rate = (
            all_valid_pass / all_valid_non_stale if all_valid_non_stale > 0 else None
        )
        gated_pass_rate = (
            gated_pass_count / valid_gated_events_count
            if valid_gated_events_count > 0
            else None
        )

        # Mechanical verdict per signed H0-US-v2 contract
        if not feed_validation_completed:
            verdict = "BLOCKED_FEED_VALIDATION"
            verdict_note = (
                "Pre-verdict broker-pairing test or OPRA data not completed yet "
                "(deadline 2027-01-31 or before verdict)."
            )
        elif (
            feed_validation_median_ratio is not None
            and feed_validation_median_ratio > max_median_spread_ratio
        ):
            verdict = "INCONCLUSIVE"
            verdict_note = (
                f"Median Alpaca/broker dollar-spread ratio {feed_validation_median_ratio:.2f}x > "
                f"{max_median_spread_ratio:.1f}x; verdict is INCONCLUSIVE pending broker/OPRA evidence (never FAIL)."
            )
        elif valid_gated_events_count < min_valid_gated_events:
            verdict = "INSUFFICIENT_DATA"
            verdict_note = (
                f"Only {valid_gated_events_count} valid gated events (< {min_valid_gated_events}); "
                "extend measurement window to next season (never a pass)."
            )
        elif gated_pass_rate is not None and gated_pass_rate >= min_passing_fraction:
            verdict = "PASS_DIRECTIONAL_PROVISIONAL"
            verdict_note = (
                f"Gated pass rate {gated_pass_rate * 100.0:.1f}% >= {min_passing_fraction * 100.0:.1f}% "
                f"across {valid_gated_events_count} valid gated events."
            )
        else:
            verdict = "FAIL_CLOSE_US_LANE"
            verdict_note = (
                f"Gated pass rate {(gated_pass_rate or 0.0) * 100.0:.1f}% < {min_passing_fraction * 100.0:.1f}% "
                f"across {valid_gated_events_count} valid gated events; STOP RULE: US single-stock options lane closes."
            )

        return {
            "experiment_id": experiment_id,
            "forward_start_date": forward_start_date.isoformat(),
            "burn_in_count": burn_in_count,
            "forward_candidate_events": forward_candidates,
            "stale_quote_exclusion_count": stale_quote_exclusion_count,
            "stale_quote_exclusion_rate": stale_rate,
            "all_valid_events_count": all_valid_non_stale,
            "all_events_pass_rate": all_events_pass_rate,
            "valid_gated_events_count": valid_gated_events_count,
            "gated_pass_rate": gated_pass_rate,
            "min_valid_gated_events": min_valid_gated_events,
            "min_passing_fraction": min_passing_fraction,
            "verdict": verdict,
            "verdict_note": verdict_note,
        }
