"""Append-only evidence of nightly audit chain verification (DOM-OPS-002 §6.3).

The nightly coordinator appends one bounded line per run: counts per state and
dispatch failures, never a chain scope or class identity (DOM-OPS-001
INV-OPS-005A, §7). ``/health/status`` derives ``invariant_verification`` from
the newest line and never runs a check (SPEC-OPS-005 §VII, INV-ARC-016 §VI).
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from flask import current_app

from app.utils.canonical_temporal_resolver import (
    SYSTEM_LEVEL_EVALUATION,
    TemporalResolutionError,
    canonical_temporal_resolver,
)
from status.measurements import parse_time

SCHEMA_VERSION = "audit-verification-run-v1"
EVALUATOR_VERSION = "audit-chain-walk-v1"
# Owner ruling AC-4 (2026-12-20): one nightly interval plus slack.
MAX_AGE_SECONDS = 26 * 60 * 60
RETENTION_SECONDS = 35 * 24 * 60 * 60
MAX_LINE_BYTES = 1024
_TAIL_BYTES = 4096
_FIELDS = {"schema_version", "run_id", "evaluator_version", "started_at", "completed_at",
           "scopes", "verified", "invalid", "degraded", "dispatch_failed"}
_COUNTS = ("scopes", "verified", "invalid", "degraded", "dispatch_failed")


def _path() -> Path:
    return Path(current_app.config.get("AUDIT_VERIFICATION_PATH") or
                os.environ.get("AUDIT_VERIFICATION_PATH") or
                Path(current_app.instance_path) / "audit-verification.jsonl")


def _now():
    return canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="current_time").canonical_now_utc


def validate_run(record: object) -> dict:
    """Closed shape: exact fields, nonnegative counts that add up, ordered UTC times."""
    if not isinstance(record, dict) or set(record) != _FIELDS:
        raise ValueError("Invalid verification run fields")
    if record["schema_version"] != SCHEMA_VERSION or not isinstance(record["evaluator_version"], str):
        raise ValueError("Unknown verification run schema")
    if not isinstance(record["run_id"], str) or not 1 <= len(record["run_id"]) <= 64:
        raise ValueError("Invalid run id")
    for key in _COUNTS:
        value = record[key]
        if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= 1_000_000:
            raise ValueError("Invalid verification count")
    outcomes = record["verified"] + record["invalid"] + record["degraded"]
    listing_failed = (record["scopes"] == 0 and outcomes == 0 and record["dispatch_failed"] == 1)
    if not listing_failed and outcomes + record["dispatch_failed"] != record["scopes"]:
        raise ValueError("Verification counts do not add up")
    started, completed = parse_time(record["started_at"]), parse_time(record["completed_at"])
    if canonical_temporal_resolver(
        SYSTEM_LEVEL_EVALUATION, primitive="later_than", candidate=started, reference=completed,
    ).is_later:
        raise ValueError("Run completed before it started")
    return record


def _parse_line(line: bytes) -> dict:
    if len(line) > MAX_LINE_BYTES:
        raise ValueError("Oversized verification line")
    return validate_run(json.loads(line))


def _prune_expired(path: Path, now) -> None:
    """Retention only: drop lines past 35 days, and only when every line is readable."""
    try:
        with path.open("rb") as handle:
            raw = handle.read(MAX_LINE_BYTES * 400 + 1)
    except FileNotFoundError:
        return
    if len(raw) > MAX_LINE_BYTES * 400:
        return
    lines = [line for line in raw.split(b"\n") if line]
    cutoff = canonical_temporal_resolver(
        SYSTEM_LEVEL_EVALUATION, primitive="shift_timestamp", timestamp=now,
        elapsed_seconds=-RETENTION_SECONDS,
    ).shifted_timestamp_utc
    kept = []
    for line in lines:
        completed = parse_time(_parse_line(line)["completed_at"])  # raises: keep the file as it is
        if not canonical_temporal_resolver(
            SYSTEM_LEVEL_EVALUATION, primitive="earlier_than", candidate=completed, reference=cutoff,
        ).is_earlier:
            kept.append(line)
    if len(kept) == len(lines):
        return
    temporary = path.with_name(f".{path.name}.prune")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(b"".join(line + b"\n" for line in kept))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        try:
            os.unlink(temporary)
        except OSError:
            pass


def append_run(record: dict) -> bool:
    """Only the nightly coordinator calls this writer. Returns whether the line was kept."""
    line = json.dumps(validate_run(record), sort_keys=True, separators=(",", ":")).encode()
    if len(line) > MAX_LINE_BYTES:
        raise ValueError("Oversized verification line")
    path = _path()
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        descriptor = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        with os.fdopen(descriptor, "ab") as handle:
            handle.write(line + b"\n")
            handle.flush()
            os.fsync(handle.fileno())
    except OSError:
        # No exception text, paths, scopes or class data escape.
        current_app.logger.error("Audit verification evidence could not be recorded")
        return False
    try:
        _prune_expired(path, _now())
    except (OSError, ValueError, TypeError, TemporalResolutionError):
        current_app.logger.warning("Audit verification evidence retention was skipped")
    return True


def read_latest_run() -> bytes | None:
    """The newest line, read once before the evaluation time is captured. Never writes."""
    try:
        with _path().open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - _TAIL_BYTES))
            tail = handle.read(_TAIL_BYTES)
    except FileNotFoundError:
        return None
    except OSError:
        return b""  # Unreadable evidence is unavailable, like malformed evidence.
    lines = [line for line in tail.split(b"\n") if line]
    if not lines:
        return None if size == 0 else b""
    if len(lines) == 1 and size > len(tail):
        return b""  # The newest line did not fit the bounded tail.
    return lines[-1]


def verification_signal(raw: bytes | None, *, now) -> dict:
    """Derive ``invariant_verification`` from the newest run, at a time captured after the read."""
    signal = {"key": "invariant_verification", "layer": "platform", "outcome": "UNKNOWN",
              "epistemic_state": "UNAVAILABLE", "diagnostic_code": "AUDIT_EVIDENCE_UNAVAILABLE",
              "checked_at": None, "evaluator_version": None}
    if raw is None:
        signal["diagnostic_code"] = "AUDIT_CHECK_MISSING"
        return signal
    try:
        run = _parse_line(raw)
        completed = parse_time(run["completed_at"])
        if canonical_temporal_resolver(
            SYSTEM_LEVEL_EVALUATION, primitive="later_than", candidate=completed, reference=now,
        ).is_later:
            return signal  # Evidence from the future stays unavailable.
        signal["evaluator_version"] = run["evaluator_version"]
        if run["invalid"]:
            # A breach does not expire with time (owner ruling AC-4).
            signal.update(outcome="FAIL", epistemic_state="KNOWN",
                          diagnostic_code="AUDIT_CHAIN_INVALID", checked_at=completed.isoformat())
            return signal
        deadline = canonical_temporal_resolver(
            SYSTEM_LEVEL_EVALUATION, primitive="shift_timestamp", timestamp=completed,
            elapsed_seconds=MAX_AGE_SECONDS,
        ).shifted_timestamp_utc
        if canonical_temporal_resolver(
            SYSTEM_LEVEL_EVALUATION, primitive="later_than", candidate=now, reference=deadline,
        ).is_later:
            signal["diagnostic_code"] = "AUDIT_CHECK_OVERDUE"
        elif run["degraded"] or run["dispatch_failed"] or not run["scopes"]:
            signal["diagnostic_code"] = "AUDIT_CHECK_INCOMPLETE"
        else:
            signal.update(outcome="PASS", epistemic_state="KNOWN",
                          diagnostic_code="AUDIT_CHAINS_VERIFIED", checked_at=completed.isoformat())
    except (ValueError, TypeError, KeyError, OverflowError, TemporalResolutionError):
        signal["evaluator_version"] = None
        signal["diagnostic_code"] = "AUDIT_EVIDENCE_UNAVAILABLE"
    return signal
