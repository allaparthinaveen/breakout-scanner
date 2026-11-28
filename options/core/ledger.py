"""Write-once SQLite ledger and frozen registry verification (Plan v3 Section 6.4).

Rules:
- One SQLite file per lane (US / NSE).
- Write-once rows keyed by ``signal_id`` (enforced by PRIMARY KEY + SQLite triggers).
- Every row stores all Section 6.4 experiment identity, quote, fill, cost, and rejection fields.
- Frozen registry files carry a canonical sha256; runner refuses to start if the
  registry hash mismatches its own content or what the ledger previously recorded.
- Report queries error if an experiment spans more than one strategy version.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping


class DuplicateSignalError(ValueError):
    """Raised when attempting to insert a signal_id that already exists."""


class LedgerIntegrityError(ValueError):
    """Raised when ledger immutability or idempotency consistency is violated."""


class RegistryIntegrityError(ValueError):
    """Raised when a frozen registry hash is invalid or mismatches the ledger."""


class MixedVersionReportError(ValueError):
    """Raised when a query/report spans more than one strategy version or config hash."""


def compute_registry_sha256(payload: Mapping[str, Any]) -> str:
    """Compute canonical SHA-256 over a registry dict excluding the 'sha256' key."""
    body = {k: v for k, v in payload.items() if k != "sha256"}
    canonical = json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


@dataclass(frozen=True)
class FrozenRegistry:
    """Validated frozen experiment parameter file from options/registry/."""

    experiment_id: str
    strategy_id: str
    strategy_version: str
    parameters: dict[str, Any]
    sha256: str


def load_frozen_registry(path: Path | str) -> FrozenRegistry:
    """Load and cryptographically verify a frozen registry JSON file."""
    p = Path(path)
    if not p.is_file():
        raise RegistryIntegrityError(f"Registry file not found: {p}")
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise RegistryIntegrityError(f"Invalid JSON in registry file {p}: {exc}") from exc

    required = ("experiment_id", "strategy_id", "strategy_version", "parameters", "sha256")
    missing = [k for k in required if k not in raw]
    if missing:
        raise RegistryIntegrityError(
            f"Registry file {p} missing required field(s): {', '.join(missing)}"
        )

    expected = compute_registry_sha256(raw)
    recorded = str(raw["sha256"])
    if recorded != expected:
        raise RegistryIntegrityError(
            f"Registry hash mismatch for {p}: recorded={recorded}, computed={expected}"
        )

    return FrozenRegistry(
        experiment_id=str(raw["experiment_id"]),
        strategy_id=str(raw["strategy_id"]),
        strategy_version=str(raw["strategy_version"]),
        parameters=dict(raw["parameters"]),
        sha256=recorded,
    )


@dataclass(frozen=True)
class LedgerRow:
    """Immutable ledger record carrying all Plan v3 Section 6.4 fields."""

    signal_id: str
    experiment_id: str
    strategy_id: str
    strategy_version: str
    config_hash: str
    market: str
    underlying: str
    contracts: list[dict[str, Any]]
    data_feed: str
    data_quality_status: str
    quote_timestamps: list[str | None]
    entry_assumption: str
    exit_assumption: str
    scenario_fills: dict[str, Any] | None
    simulated_costs: dict[str, Any] | None
    rejection_reason: str | None
    created_ts: str


_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS ledger_rows (
    signal_id TEXT PRIMARY KEY,
    experiment_id TEXT NOT NULL,
    strategy_id TEXT NOT NULL,
    strategy_version TEXT NOT NULL,
    config_hash TEXT NOT NULL,
    market TEXT NOT NULL,
    underlying TEXT NOT NULL,
    contracts_json TEXT NOT NULL,
    data_feed TEXT NOT NULL,
    data_quality_status TEXT NOT NULL,
    quote_timestamps_json TEXT NOT NULL,
    entry_assumption TEXT NOT NULL,
    exit_assumption TEXT NOT NULL,
    scenario_fills_json TEXT,
    simulated_costs_json TEXT,
    rejection_reason TEXT,
    created_ts TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_ledger_experiment
    ON ledger_rows (experiment_id, created_ts);

CREATE TRIGGER IF NOT EXISTS trg_ledger_no_update
BEFORE UPDATE ON ledger_rows
BEGIN
    SELECT RAISE(ABORT, 'ledger_rows is write-once: UPDATE forbidden');
END;

CREATE TRIGGER IF NOT EXISTS trg_ledger_no_delete
BEFORE DELETE ON ledger_rows
BEGIN
    SELECT RAISE(ABORT, 'ledger_rows is write-once: DELETE forbidden');
END;
"""


class OptionsLedger:
    """Write-once SQLite ledger for one lane (US or NSE)."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path))
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL;")
        self._conn.execute("PRAGMA busy_timeout=5000;")
        self._conn.executescript(_SCHEMA_SQL)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> OptionsLedger:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def verify_experiment_hash(self, experiment_id: str, config_hash: str) -> None:
        """Refuse to proceed if ledger has rows for experiment_id with another config_hash."""
        cur = self._conn.execute(
            "SELECT DISTINCT config_hash FROM ledger_rows WHERE experiment_id = ?",
            (experiment_id,),
        )
        existing_hashes = {row["config_hash"] for row in cur.fetchall()}
        if existing_hashes and existing_hashes != {config_hash}:
            raise RegistryIntegrityError(
                f"Experiment {experiment_id!r} hash mismatch: "
                f"ledger has {sorted(existing_hashes)}, runner supplied {config_hash!r}"
            )

    def _insert_row(self, row: LedgerRow) -> None:
        self._conn.execute(
            """
            INSERT INTO ledger_rows (
                signal_id, experiment_id, strategy_id, strategy_version, config_hash,
                market, underlying, contracts_json, data_feed, data_quality_status,
                quote_timestamps_json, entry_assumption, exit_assumption,
                scenario_fills_json, simulated_costs_json, rejection_reason, created_ts
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                row.signal_id,
                row.experiment_id,
                row.strategy_id,
                row.strategy_version,
                row.config_hash,
                row.market,
                row.underlying,
                json.dumps(row.contracts, sort_keys=True),
                row.data_feed,
                row.data_quality_status,
                json.dumps(row.quote_timestamps),
                row.entry_assumption,
                row.exit_assumption,
                json.dumps(row.scenario_fills, sort_keys=True)
                if row.scenario_fills is not None
                else None,
                json.dumps(row.simulated_costs, sort_keys=True)
                if row.simulated_costs is not None
                else None,
                row.rejection_reason,
                row.created_ts,
            ),
        )
        self._conn.commit()

    def record(self, row: LedgerRow) -> None:
        """Strictly write-once insert; raises DuplicateSignalError on duplicate signal_id."""
        self.verify_experiment_hash(row.experiment_id, row.config_hash)
        try:
            self._insert_row(row)
        except sqlite3.IntegrityError as exc:
            raise DuplicateSignalError(
                f"Signal {row.signal_id!r} already exists in write-once ledger"
            ) from exc

    def record_idempotent(self, row: LedgerRow) -> bool:
        """Insert if absent (for crash recovery). Returns True if inserted, False if already recorded."""
        self.verify_experiment_hash(row.experiment_id, row.config_hash)
        existing = self.fetch_by_signal_id(row.signal_id)
        if existing is not None:
            if (
                existing.experiment_id != row.experiment_id
                or existing.config_hash != row.config_hash
            ):
                raise LedgerIntegrityError(
                    f"Existing signal {row.signal_id!r} conflicts on experiment_id/config_hash"
                )
            return False
        self._insert_row(row)
        return True

    @staticmethod
    def _from_db_row(db_row: sqlite3.Row) -> LedgerRow:
        return LedgerRow(
            signal_id=db_row["signal_id"],
            experiment_id=db_row["experiment_id"],
            strategy_id=db_row["strategy_id"],
            strategy_version=db_row["strategy_version"],
            config_hash=db_row["config_hash"],
            market=db_row["market"],
            underlying=db_row["underlying"],
            contracts=json.loads(db_row["contracts_json"]),
            data_feed=db_row["data_feed"],
            data_quality_status=db_row["data_quality_status"],
            quote_timestamps=json.loads(db_row["quote_timestamps_json"]),
            entry_assumption=db_row["entry_assumption"],
            exit_assumption=db_row["exit_assumption"],
            scenario_fills=(
                json.loads(db_row["scenario_fills_json"])
                if db_row["scenario_fills_json"] is not None
                else None
            ),
            simulated_costs=(
                json.loads(db_row["simulated_costs_json"])
                if db_row["simulated_costs_json"] is not None
                else None
            ),
            rejection_reason=db_row["rejection_reason"],
            created_ts=db_row["created_ts"],
        )

    def fetch_by_signal_id(self, signal_id: str) -> LedgerRow | None:
        cur = self._conn.execute(
            "SELECT * FROM ledger_rows WHERE signal_id = ?", (signal_id,)
        )
        row = cur.fetchone()
        return self._from_db_row(row) if row is not None else None

    def fetch_experiment_rows(self, experiment_id: str) -> list[LedgerRow]:
        """Fetch all rows for an experiment, refusing mixed strategy versions."""
        cur = self._conn.execute(
            "SELECT * FROM ledger_rows WHERE experiment_id = ? ORDER BY created_ts, signal_id",
            (experiment_id,),
        )
        rows = [self._from_db_row(r) for r in cur.fetchall()]
        versions = {
            (r.strategy_id, r.strategy_version, r.config_hash) for r in rows
        }
        if len(versions) > 1:
            raise MixedVersionReportError(
                f"Experiment {experiment_id!r} mixes multiple strategy versions: {sorted(versions)}"
            )
        return rows
