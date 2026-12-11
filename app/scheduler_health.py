"""Executor liveness only; no class data or business commands (DOM-OPS-001)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile

from flask import current_app

from app.utils.canonical_temporal_resolver import (
    SYSTEM_LEVEL_EVALUATION,
    TemporalResolutionError,
    canonical_temporal_resolver,
)
from status.measurements import parse_time
from status.platform import SCHEDULER_MAX_AGE_SECONDS

PROBE_JOB_ID = "scheduler_execution_probe"


def _path() -> Path:
    return Path(current_app.config.get("SCHEDULER_HEALTH_PATH") or
                os.environ.get("SCHEDULER_HEALTH_PATH") or
                Path(current_app.instance_path) / "scheduler-heartbeat.json")


def record_execution() -> None:
    """Only the scheduler's default executor calls this operational writer."""
    now = canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="current_time").canonical_now_utc
    path = _path()
    temporary = None
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, prefix=".scheduler-", delete=False) as handle:
            temporary = handle.name
            json.dump({"schema_version": "scheduler-heartbeat-v1", "executed_at": now.isoformat()}, handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except OSError:
        # No exception text, paths, process IDs, class data or credentials escape.
        current_app.logger.error("Scheduler execution evidence could not be recorded")
    finally:
        if temporary:
            try:
                os.unlink(temporary)
            except OSError:
                pass


def read_execution_evidence() -> bytes | None:
    """Read once before capturing evaluation time; never create or renew evidence."""
    try:
        with _path().open("rb") as handle:
            return handle.read(257)
    except FileNotFoundError:
        return None
    except OSError:
        return b""  # Unreadable evidence is unavailable, like malformed evidence.


def execution_signal(raw: bytes | None, *, now) -> dict:
    """Evaluate the captured evidence at a time obtained after that read."""
    signal = {"key": "background_jobs", "layer": "platform", "outcome": "UNKNOWN",
              "epistemic_state": "UNAVAILABLE", "diagnostic_code": "SCHEDULER_EVIDENCE_UNAVAILABLE",
              "checked_at": None}
    if raw is None:
        signal.update(outcome="FAIL", epistemic_state="KNOWN", diagnostic_code="SCHEDULER_EXECUTION_MISSING",
                      checked_at=now.isoformat())
        return signal
    try:
        if len(raw) > 256:
            return signal
        payload = json.loads(raw)
        if (not isinstance(payload, dict) or set(payload) != {"schema_version", "executed_at"}
                or payload["schema_version"] != "scheduler-heartbeat-v1"):
            return signal
        executed = parse_time(payload["executed_at"])
        # Exact instant comparisons: time_since truncates to whole seconds and would blur both boundaries.
        if canonical_temporal_resolver(
            SYSTEM_LEVEL_EVALUATION, primitive="later_than", candidate=executed, reference=now,
        ).is_later:
            return signal  # A heartbeat from the future stays UNKNOWN.
        deadline = canonical_temporal_resolver(
            SYSTEM_LEVEL_EVALUATION, primitive="shift_timestamp", timestamp=executed,
            elapsed_seconds=SCHEDULER_MAX_AGE_SECONDS,
        ).shifted_timestamp_utc
        if not canonical_temporal_resolver(
            SYSTEM_LEVEL_EVALUATION, primitive="later_than", candidate=now, reference=deadline,
        ).is_later:
            signal.update(outcome="PASS", epistemic_state="KNOWN", diagnostic_code="SCHEDULER_EXECUTING",
                          checked_at=executed.isoformat())
        else:
            signal.update(outcome="FAIL", epistemic_state="KNOWN", diagnostic_code="SCHEDULER_EXECUTION_OVERDUE",
                          checked_at=now.isoformat())
    except (ValueError, TypeError, OverflowError, TemporalResolutionError):
        pass
    return signal
