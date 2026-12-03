"""Cryptographic verification of ``options/registry/SIGNATURE.json`` and US v2 package hashes.

Hash methods documented and enforced here:
- ``compute_file_sha256(path)``: raw file bytes SHA-256 hex digest (equivalent to ``shasum -a 256``).
- ``compute_json_canonical_sha256(path)``: UTF-8 ``json.dumps(json.loads(text), sort_keys=True,
  separators=(",", ":"))`` SHA-256 hex digest over the full parsed JSON object (used for frozen
  universe JSONs such as ``universe_us_sp500_ndx100.json`` and ``universe_probe_40.json``).
- Registry canonical SHA-256: delegated to ``options.core.ledger.compute_registry_sha256``
  (same canonical serialization excluding the ``"sha256"`` key).
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from options.core.ledger import (
    FrozenRegistry,
    RegistryIntegrityError,
    load_frozen_registry,
)

DEFAULT_SIGNATURE_PATH = Path("options/registry/SIGNATURE.json")
REQUIRED_COVERED_EXPERIMENTS = ("H0-US-v2", "H1a-US-v2", "H1b-US-v2")
REQUIRED_NOT_COVERED_EXPERIMENTS = ("H0-NSE-v1", "H1a-NSE-v1", "H2-US-v1", "H3-US-v1")


def compute_file_sha256(path: Path | str) -> str:
    """Compute raw-byte SHA-256 hex digest of a file on disk."""
    p = Path(path)
    if not p.is_file():
        raise RegistryIntegrityError(f"File not found for hashing: {p}")
    return hashlib.sha256(p.read_bytes()).hexdigest()


def compute_json_canonical_sha256(path: Path | str) -> str:
    """Compute canonical JSON SHA-256 over the full parsed JSON object (no excluded keys).

    Method: ``hashlib.sha256(json.dumps(json.loads(text), sort_keys=True,
    separators=(",", ":")).encode("utf-8")).hexdigest()``.
    """
    p = Path(path)
    if not p.is_file():
        raise RegistryIntegrityError(f"JSON file not found for canonical hashing: {p}")
    try:
        parsed = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise RegistryIntegrityError(f"Invalid JSON in {p}: {exc}") from exc
    canonical = json.dumps(parsed, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


@dataclass(frozen=True)
class VerifiedUsV2Package:
    """Verified US v2 signed package loaded at P4 startup."""

    signature_path: Path
    signed_date: str
    signer: str
    h0_registry: FrozenRegistry
    h1a_registry: FrozenRegistry
    h1b_registry: FrozenRegistry
    universe_tickers: tuple[str, ...]
    universe_canonical_sha256: str
    panel40_buckets: dict[str, tuple[str, ...]]
    panel40_canonical_sha256: str
    not_covered_ids: tuple[str, ...]


def _verify_entry(entry: dict[str, Any], *, repo_root: Path) -> None:
    rel = str(entry["path"])
    full = repo_root / rel
    if not full.is_file():
        raise RegistryIntegrityError(f"Signed file missing on disk: {full}")

    expected_raw = str(entry["raw_file_sha256"])
    actual_raw = compute_file_sha256(full)
    if actual_raw != expected_raw:
        raise RegistryIntegrityError(
            f"Raw SHA-256 mismatch for {rel}: signature={expected_raw}, disk={actual_raw}"
        )

    expected_canon = entry.get("canonical_sha256")
    if expected_canon is None:
        return

    if rel.startswith("options/registry/") and rel.endswith(".json"):
        reg = load_frozen_registry(full)
        if reg.sha256 != str(expected_canon):
            raise RegistryIntegrityError(
                f"Registry canonical SHA-256 mismatch for {rel}: signature={expected_canon}, disk={reg.sha256}"
            )
    elif rel.endswith(".json"):
        actual_canon = compute_json_canonical_sha256(full)
        if actual_canon != str(expected_canon):
            raise RegistryIntegrityError(
                f"Universe canonical SHA-256 mismatch for {rel}: signature={expected_canon}, disk={actual_canon}"
            )


def verify_us_v2_signature(
    signature_path: Path | str = DEFAULT_SIGNATURE_PATH,
    *,
    repo_root: Path | str = Path("."),
) -> VerifiedUsV2Package:
    """Verify ``SIGNATURE.json`` and every covered US v2 artifact before starting P4."""
    root = Path(repo_root)
    sig_p = Path(signature_path)
    if not sig_p.is_absolute():
        sig_p = root / sig_p
    if not sig_p.is_file():
        raise RegistryIntegrityError(
            f"Missing SIGNATURE.json at {sig_p}; P4 refuses to start unsigned."
        )

    try:
        sig = json.loads(sig_p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise RegistryIntegrityError(f"Invalid JSON in {sig_p}: {exc}") from exc

    if sig.get("scope") != "US_V2_PACKAGE_ONLY":
        raise RegistryIntegrityError(
            f"Unexpected signature scope {sig.get('scope')!r}; expected 'US_V2_PACKAGE_ONLY'"
        )

    covered = sig.get("covered_files") or []
    superseded = sig.get("superseded_lineage") or []
    not_covered = sig.get("not_covered") or []

    for entry in covered:
        _verify_entry(entry, repo_root=root)
    for entry in superseded:
        if entry.get("status") != "SUPERSEDED":
            raise RegistryIntegrityError(f"Superseded entry missing SUPERSEDED status: {entry}")
        _verify_entry(entry, repo_root=root)

    not_covered_ids: list[str] = []
    for entry in not_covered:
        if entry.get("status") != "NOT_COVERED":
            raise RegistryIntegrityError(f"Excluded entry missing NOT_COVERED status: {entry}")
        _verify_entry(entry, repo_root=root)
        if entry.get("experiment_id"):
            not_covered_ids.append(str(entry["experiment_id"]))

    missing_nc = [eid for eid in REQUIRED_NOT_COVERED_EXPERIMENTS if eid not in not_covered_ids]
    if missing_nc:
        raise RegistryIntegrityError(
            f"SIGNATURE.json missing required NOT_COVERED entries: {missing_nc}"
        )

    covered_by_id = {
        str(e["experiment_id"]): e for e in covered if e.get("experiment_id")
    }
    for req_id in REQUIRED_COVERED_EXPERIMENTS:
        if req_id not in covered_by_id:
            raise RegistryIntegrityError(f"SIGNATURE.json missing covered experiment {req_id}")

    h0_reg = load_frozen_registry(root / str(covered_by_id["H0-US-v2"]["path"]))
    h1a_reg = load_frozen_registry(root / str(covered_by_id["H1a-US-v2"]["path"]))
    h1b_reg = load_frozen_registry(root / str(covered_by_id["H1b-US-v2"]["path"]))

    u_path = root / str(h0_reg.parameters["universe_file"])
    u_canon = compute_json_canonical_sha256(u_path)
    if u_canon != str(h0_reg.parameters["universe_canonical_sha256"]):
        raise RegistryIntegrityError(
            f"Universe hash in H0-US-v2 ({h0_reg.parameters['universe_canonical_sha256']}) "
            f"does not match disk ({u_canon})"
        )
    u_raw = json.loads(u_path.read_text(encoding="utf-8"))
    universe_tickers = tuple(str(t) for t in u_raw["tickers"])

    p40_path = root / str(h0_reg.parameters["intraday_40_name_panel_file"])
    p40_canon = compute_json_canonical_sha256(p40_path)
    p40_raw = json.loads(p40_path.read_text(encoding="utf-8"))
    panel40_buckets = {
        str(bk): tuple(str(t) for t in ts) for bk, ts in p40_raw["buckets"].items()
    }

    return VerifiedUsV2Package(
        signature_path=sig_p,
        signed_date=str(sig["signed_date"]),
        signer=str(sig["signer"]),
        h0_registry=h0_reg,
        h1a_registry=h1a_reg,
        h1b_registry=h1b_reg,
        universe_tickers=universe_tickers,
        universe_canonical_sha256=u_canon,
        panel40_buckets=panel40_buckets,
        panel40_canonical_sha256=p40_canon,
        not_covered_ids=tuple(not_covered_ids),
    )
