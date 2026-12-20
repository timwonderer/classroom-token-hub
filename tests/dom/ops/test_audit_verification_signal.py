"""Nightly audit chain verification: per-scope dispatch, append-only evidence, health signal.

DOM-OPS-001 INV-OPS-005A: one execution per scope, only redacted outcomes
aggregated, dispatch failures kept apart from violations. SPEC-OPS-005 §VII:
evidence is append-only and a pure GET derives the current signal from it.
INV-ARC-016 §VI and DOM-OPS-002 §6.3: ``invariant_verification`` FAILs on an
INVALID chain and is UNKNOWN, never FAIL, when evidence is missing, stale or
incomplete. Owner rulings 2026-12-20: AC-4 (26 hours; INVALID does not expire)
and AC-7 (work items are ``chain_heads`` keys).
"""
import json
from datetime import datetime, timezone

import pytest
from sqlalchemy import exc as sa_exc
from sqlalchemy import text

from app.audit_verification_evidence import (
    EVALUATOR_VERSION, SCHEMA_VERSION, append_run, read_latest_run, verification_signal,
)
from app.extensions import db
from app.utils import audit_verifier as verifier
from tests.dom.ops.test_audit_chain_verification import CLASS_LONG, CLASS_SHORT, _build_chain, _privileged_sql
from tests.helpers import temporal

NOON = datetime(2026, 12, 20, 12, tzinfo=timezone.utc)
DAY = 24 * 60 * 60


@pytest.fixture
def evidence(app, monkeypatch, tmp_path):
    path = tmp_path / "audit-verification.jsonl"
    monkeypatch.setitem(app.config, "AUDIT_VERIFICATION_PATH", str(path))
    return path


def _run(completed, **counts):
    record = {"schema_version": SCHEMA_VERSION, "run_id": "r" * 32, "evaluator_version": EVALUATOR_VERSION,
              "started_at": temporal.shifted(completed, seconds=-5).isoformat(),
              "completed_at": completed.isoformat(),
              "scopes": 3, "verified": 3, "invalid": 0, "degraded": 0, "dispatch_failed": 0}
    record.update(counts)
    return record


def _line(record):
    return json.dumps(record, sort_keys=True, separators=(",", ":")).encode()


# ─── Producer ───

def test_INV_OPS_005A__one_execution_per_scope_and_counts_only(app):
    _build_chain(CLASS_LONG, 5)
    short_scope = _build_chain(CLASS_SHORT, 12)
    _privileged_sql("DELETE FROM audit_events WHERE chain_scope = :s AND sequence_number > 10", s=short_scope)
    executed = []

    def execute(work_item):
        executed.append(work_item)
        return verifier.verify_scope_execution(work_item)

    run = verifier.run_verification_dispatch(execute=execute)
    assert sorted(executed) == sorted(verifier.list_verification_work_items())
    assert len(executed) == len(set(executed)) == run.scopes
    assert (run.invalid, run.degraded, run.dispatch_failed) == (1, 0, 0)
    assert run.verified == run.scopes - 1
    assert CLASS_SHORT not in json.dumps(run.__dict__)


def test_INV_OPS_005A__reduced_outcome_carries_no_scope(app):
    scope = _build_chain(CLASS_SHORT, 4)
    outcome = verifier.verify_scope_execution(scope)
    assert (outcome.state, outcome.failure_type, outcome.events_walked) == ("VERIFIED", None, 4)
    assert set(vars(outcome)) == {"state", "failure_type", "events_walked", "duration_ms"}


def test_INV_OPS_005A__execution_is_read_only(app, monkeypatch):
    scope = _build_chain(CLASS_SHORT, 2)

    def writes(chain_scope, limit=None):
        db.session.execute(text("UPDATE chain_heads SET event_count = event_count WHERE false"))

    monkeypatch.setattr(verifier, "verify_chain", writes)
    with pytest.raises(sa_exc.DBAPIError, match="read-only"):
        verifier.verify_scope_execution(scope)


def test_INV_OPS_005A__dispatch_failure_is_not_a_violation(app):
    _build_chain(CLASS_LONG, 3)
    _build_chain(CLASS_SHORT, 3)
    failing = f"class:{CLASS_SHORT}"

    def execute(work_item):
        if work_item == failing:
            raise RuntimeError("worker unavailable")
        return verifier.verify_scope_execution(work_item)

    run = verifier.run_verification_dispatch(execute=execute)
    assert (run.invalid, run.degraded, run.dispatch_failed) == (0, 0, 1)
    assert run.verified == run.scopes - 1


def test_INV_OPS_005A__unlisted_work_is_one_dispatch_failure(app, monkeypatch):
    def unavailable():
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(verifier, "list_verification_work_items", unavailable)
    run = verifier.run_verification_dispatch()
    assert (run.scopes, run.verified, run.invalid, run.degraded, run.dispatch_failed) == (0, 0, 0, 0, 1)


def test_DOM_OPS_002__scope_whose_head_moved_is_walked_again(app, monkeypatch):
    from types import SimpleNamespace
    scope = _build_chain(CLASS_SHORT, 6)
    real = verifier._historical_head_snapshot
    calls = []

    def moves_once(chain_scope):
        calls.append(chain_scope)
        snapshot = real(chain_scope)
        if len(calls) == 2:
            return SimpleNamespace(latest_sequence=snapshot.latest_sequence + 1,
                                   event_count=snapshot.event_count + 1, latest_hash="f" * 64)
        return snapshot

    monkeypatch.setattr(verifier, "_historical_head_snapshot", moves_once)
    assert verifier.verify_scope_execution(scope).state == "VERIFIED"


def test_DOM_OPS_001__failure_logs_carry_no_internal_class_id(app, caplog):
    scope = _build_chain(CLASS_SHORT, 12)
    _privileged_sql("DELETE FROM audit_events WHERE chain_scope = :s AND sequence_number > 10", s=scope)
    with caplog.at_level("INFO", logger="app.utils.audit_verifier"):
        run = verifier.run_verification_dispatch()
    assert run.invalid == 1
    assert "CHAIN_HEAD_MISMATCH" in caplog.text
    assert CLASS_SHORT not in caplog.text and "class:" not in caplog.text


def test_nightly_job_records_a_run_the_signal_reads(app, evidence):
    from app.scheduled_tasks import run_audit_invariant_check_job
    _build_chain(CLASS_SHORT, 3)
    run_audit_invariant_check_job()
    record = json.loads(evidence.read_bytes().splitlines()[-1])
    assert record["verified"] == record["scopes"] >= 1
    assert CLASS_SHORT not in evidence.read_text()
    signal = verification_signal(read_latest_run(), now=temporal.now())
    assert (signal["outcome"], signal["diagnostic_code"]) == ("PASS", "AUDIT_CHAINS_VERIFIED")


# ─── Evidence ───

def test_SPEC_OPS_005__evidence_is_appended_never_replaced(app, evidence):
    with temporal.pinned_clock(NOON):
        assert append_run(_run(temporal.shifted(NOON, hours=-24)))
        assert append_run(_run(NOON, verified=2, degraded=1))
    lines = evidence.read_bytes().splitlines()
    assert len(lines) == 2
    assert json.loads(read_latest_run())["degraded"] == 1


def test_SPEC_OPS_005__retention_drops_only_expired_runs(app, evidence):
    old = _line(_run(temporal.shifted(NOON, hours=-36 * 24)))
    kept = _line(_run(temporal.shifted(NOON, hours=-34 * 24)))
    evidence.write_bytes(old + b"\n" + kept + b"\n")
    with temporal.pinned_clock(NOON):
        append_run(_run(NOON))
    assert evidence.read_bytes().splitlines() == [kept, _line(_run(NOON))]


def test_SPEC_OPS_005__unreadable_history_is_never_pruned(app, evidence):
    old = _line(_run(temporal.shifted(NOON, hours=-36 * 24)))
    evidence.write_bytes(old + b"\nnot json\n")
    with temporal.pinned_clock(NOON):
        append_run(_run(NOON))
    assert evidence.read_bytes().splitlines()[:2] == [old, b"not json"]


def test_SPEC_OPS_005__counts_that_do_not_add_up_are_refused(app, evidence):
    with pytest.raises(ValueError):
        append_run(_run(NOON, verified=1))
    assert not evidence.exists()


# ─── Signal (owner ruling AC-4) ───

@pytest.mark.parametrize("age_seconds, counts, expected", [
    (60, {}, ("PASS", "KNOWN", "AUDIT_CHAINS_VERIFIED")),
    (26 * 60 * 60, {}, ("PASS", "KNOWN", "AUDIT_CHAINS_VERIFIED")),
    (26 * 60 * 60 + 1, {}, ("UNKNOWN", "UNAVAILABLE", "AUDIT_CHECK_OVERDUE")),
    (60, {"verified": 2, "invalid": 1}, ("FAIL", "KNOWN", "AUDIT_CHAIN_INVALID")),
    (40 * 60 * 60, {"verified": 2, "invalid": 1}, ("FAIL", "KNOWN", "AUDIT_CHAIN_INVALID")),
    (60, {"verified": 2, "degraded": 1}, ("UNKNOWN", "UNAVAILABLE", "AUDIT_CHECK_INCOMPLETE")),
    (60, {"verified": 2, "dispatch_failed": 1}, ("UNKNOWN", "UNAVAILABLE", "AUDIT_CHECK_INCOMPLETE")),
    (60, {"scopes": 0, "verified": 0, "dispatch_failed": 1}, ("UNKNOWN", "UNAVAILABLE", "AUDIT_CHECK_INCOMPLETE")),
    (60, {"scopes": 0, "verified": 0}, ("UNKNOWN", "UNAVAILABLE", "AUDIT_CHECK_INCOMPLETE")),
])
def test_INV_ARC_016__signal_from_newest_run(app, age_seconds, counts, expected):
    completed = temporal.shifted(NOON, seconds=-age_seconds)
    signal = verification_signal(_line(_run(completed, **counts)), now=NOON)
    assert (signal["outcome"], signal["epistemic_state"], signal["diagnostic_code"]) == expected
    if expected[0] == "UNKNOWN":
        assert signal["checked_at"] is None
    else:
        assert signal["checked_at"] == completed.isoformat()
        assert signal["evaluator_version"] == EVALUATOR_VERSION


@pytest.mark.parametrize("raw, diagnostic", [
    (None, "AUDIT_CHECK_MISSING"),
    (b"", "AUDIT_EVIDENCE_UNAVAILABLE"),
    (b"not json", "AUDIT_EVIDENCE_UNAVAILABLE"),
    (b"x" * 2048, "AUDIT_EVIDENCE_UNAVAILABLE"),
    (_line({"schema_version": SCHEMA_VERSION}), "AUDIT_EVIDENCE_UNAVAILABLE"),
    (_line(_run(temporal.shifted(NOON, seconds=1))), "AUDIT_EVIDENCE_UNAVAILABLE"),
])
def test_INV_ARC_016__missing_or_unusable_evidence_is_unknown_never_fail(app, raw, diagnostic):
    signal = verification_signal(raw, now=NOON)
    assert (signal["outcome"], signal["diagnostic_code"], signal["checked_at"]) == ("UNKNOWN", diagnostic, None)


def test_SPEC_OPS_005__health_status_reads_evidence_and_writes_nothing(client, app, evidence):
    evidence.write_bytes(_line(_run(temporal.shifted(NOON, hours=-2), verified=2, invalid=1)) + b"\n")
    before = evidence.read_bytes()
    with temporal.pinned_clock(NOON):
        response = client.get("/health/status")
    assert response.status_code == 200
    assert evidence.read_bytes() == before
    signal = next(s for s in response.json["signals"] if s["key"] == "invariant_verification")
    assert (signal["outcome"], signal["diagnostic_code"]) == ("FAIL", "AUDIT_CHAIN_INVALID")
    assert set(signal) == {"key", "layer", "outcome", "epistemic_state", "diagnostic_code",
                           "checked_at", "evaluator_version"}
