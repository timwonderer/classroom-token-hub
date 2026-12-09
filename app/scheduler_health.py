"""Executor liveness only; no class data or business commands (DOM-OPS-001)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile

from flask import current_app

from app.utils.canonical_temporal_resolver import SYSTEM_LEVEL_EVALUATION, canonical_temporal_resolver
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


def execution_signal(*, now) -> dict:
    """Pure bounded file read, shared by all web workers; never renew evidence."""
    signal = {"key": "background_jobs", "layer": "platform", "outcome": "UNKNOWN",
              "epistemic_state": "UNAVAILABLE", "diagnostic_code": "SCHEDULER_EVIDENCE_UNAVAILABLE",
              "checked_at": None}
    try:
        with _path().open("rb") as handle:
            raw = handle.read(257)
        if len(raw) > 256:
            return signal
        payload = json.loads(raw)
        if (not isinstance(payload, dict) or set(payload) != {"schema_version", "executed_at"}
                or payload["schema_version"] != "scheduler-heartbeat-v1"):
            return signal
        executed = parse_time(payload["executed_at"])
        age = (now - executed).total_seconds()
        if age < 0:
            return signal
        if age <= SCHEDULER_MAX_AGE_SECONDS:
            signal.update(outcome="PASS", epistemic_state="KNOWN", diagnostic_code="SCHEDULER_EXECUTING",
                          checked_at=executed.isoformat())
        else:
            signal.update(outcome="FAIL", epistemic_state="KNOWN", diagnostic_code="SCHEDULER_EXECUTION_OVERDUE",
                          checked_at=now.isoformat())
    except FileNotFoundError:
        signal.update(outcome="FAIL", epistemic_state="KNOWN", diagnostic_code="SCHEDULER_EXECUTION_MISSING",
                      checked_at=now.isoformat())
    except (OSError, ValueError, TypeError, OverflowError):
        pass
    return signal
