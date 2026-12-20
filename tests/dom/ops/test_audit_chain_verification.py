"""Nightly audit chain verification walks the complete chain to its head.

DOM-OPS-002 §7 defines ``VERIFIED`` as "Complete chain and HMAC verified", and
INV-ARC-016 §VI forbids a false ``VERIFIED``. ``verify_chain`` used to load the
first N events (1000 for the nightly job), never compare the walk with the
chain head, and label the prefix ``VERIFIED``. That missed every event past
1000, a removed tail at any chain length, and a chain whose events were all
removed ("Chain is empty"). These tests hold it to the complete walk.
"""
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from app.extensions import db
from app.models import ChainHead
from app.services.audit_service import emit_audit_event, system_audit_authority
from app.utils import audit_verifier as verifier

CLASS_LONG = "aaaaaaaa-0000-4000-8000-00000000000a"
CLASS_SHORT = "bbbbbbbb-0000-4000-8000-00000000000b"


def _build_chain(class_id, count):
    """Synthetic chain through the lawful system emit path (no business rows)."""
    with system_audit_authority("synthetic chain for verifier tests"):
        for index in range(count):
            emit_audit_event("verifier_test", index + 1, "INSERT", {"n": index + 1}, class_id=class_id)
            if index % 250 == 249:
                db.session.commit()
        db.session.commit()
    return f"class:{class_id}"


def _privileged_sql(statement, **params):
    """Corrupt an isolated test database the way a privileged actor could."""
    assert "test" in db.engine.url.database
    with db.engine.begin() as connection:
        connection.execute(text("ALTER TABLE audit_events DISABLE TRIGGER USER"))
        connection.execute(text(statement), params)
        connection.execute(text("ALTER TABLE audit_events ENABLE TRIGGER USER"))
    db.session.expire_all()


def test_INV_ARC_016__chain_past_old_ceiling_verifies_completely(app):
    scope = _build_chain(CLASS_LONG, 1205)
    result = verifier.verify_chain(scope)
    assert result.state == "VERIFIED"
    assert result.event_count == 1205
    assert result.last_good_hash == db.session.get(ChainHead, scope).latest_hash


def test_INV_ARC_016__tampering_past_old_ceiling_is_invalid(app):
    scope = _build_chain(CLASS_LONG, 1205)
    _privileged_sql(
        "UPDATE audit_events SET payload_digest = :bad WHERE chain_scope = :s AND sequence_number = 1100",
        bad="0" * 64, s=scope,
    )
    result = verifier.verify_chain(scope)
    assert (result.state, result.failure_type, result.first_bad_sequence) == ("INVALID", "BAD_HMAC", 1100)


def test_INV_ARC_016__removed_tail_is_invalid_at_any_length(app):
    scope = _build_chain(CLASS_SHORT, 12)
    _privileged_sql("DELETE FROM audit_events WHERE chain_scope = :s AND sequence_number > 10", s=scope)
    result = verifier.verify_chain(scope)
    assert (result.state, result.failure_type) == ("INVALID", "CHAIN_HEAD_MISMATCH")
    assert (result.event_count, result.first_bad_sequence) == (10, 11)


def test_INV_ARC_016__chain_with_every_event_removed_is_invalid_not_empty(app):
    scope = _build_chain(CLASS_SHORT, 3)
    _privileged_sql("DELETE FROM audit_events WHERE chain_scope = :s", s=scope)
    result = verifier.verify_chain(scope)
    assert (result.state, result.failure_type, result.event_count) == ("INVALID", "CHAIN_HEAD_MISMATCH", 0)


def test_INV_ARC_016__event_beyond_the_head_is_invalid(app):
    scope = _build_chain(CLASS_SHORT, 5)
    fourth_hash = db.session.execute(
        text("SELECT event_hash FROM audit_events WHERE chain_scope = :s AND sequence_number = 4"), {"s": scope},
    ).scalar_one()
    head = db.session.get(ChainHead, scope)
    # Synthetic corruption fixture: the head understates the chain by one event.
    with system_audit_authority("synthetic understated head"):
        head.latest_sequence, head.event_count, head.latest_hash = 4, 4, fourth_hash
        db.session.commit()
    result = verifier.verify_chain(scope)
    assert (result.state, result.failure_type, result.event_count) == ("INVALID", "CHAIN_HEAD_MISMATCH", 5)


def test_INV_ARC_016__inconsistent_head_count_is_invalid(app):
    scope = _build_chain(CLASS_SHORT, 4)
    head = db.session.get(ChainHead, scope)
    with system_audit_authority("synthetic inconsistent head"):
        head.event_count += 1
        db.session.commit()
    result = verifier.verify_chain(scope)
    assert (result.state, result.failure_type) == ("INVALID", "CHAIN_HEAD_MISMATCH")


def test_INV_ARC_016__genesis_head_with_no_events_is_verified(app, monkeypatch):
    genesis = SimpleNamespace(latest_sequence=0, event_count=0, latest_hash="genesis")
    monkeypatch.setattr(verifier, "_historical_head_snapshot", lambda scope: genesis)
    result = verifier.verify_chain("class:cccccccc-0000-4000-8000-00000000000c")
    assert (result.state, result.event_count) == ("VERIFIED", 0)


def test_INV_ARC_016__walk_limit_below_head_is_degraded_never_a_prefix(app):
    scope = _build_chain(CLASS_SHORT, 12)
    result = verifier.verify_chain(scope, limit=10)
    assert (result.state, result.failure_type) == ("DEGRADED", "WALK_INCOMPLETE")


def test_INV_ARC_016__head_moving_during_walk_is_degraded_not_invalid(app, monkeypatch):
    scope = _build_chain(CLASS_SHORT, 6)
    real = verifier._historical_head_snapshot
    calls = []

    def advancing(chain_scope):
        calls.append(chain_scope)
        snapshot = real(chain_scope)
        if len(calls) == 2:
            return SimpleNamespace(latest_sequence=snapshot.latest_sequence + 1,
                                   event_count=snapshot.event_count + 1, latest_hash="f" * 64)
        return snapshot

    monkeypatch.setattr(verifier, "_historical_head_snapshot", advancing)
    result = verifier.verify_chain(scope)
    assert (result.state, result.failure_type) == ("DEGRADED", "CHAIN_CHANGED_DURING_READ")


def test_INV_ARC_016__nightly_sweep_retries_a_scope_whose_head_moved(app, monkeypatch):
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
    results = verifier.run_full_invariant_check()
    assert [(r.chain_scope, r.state) for r in results] == [(scope, "VERIFIED")]


def test_INV_ARC_016__missing_signing_key_is_degraded_never_invalid(app, monkeypatch):
    scope = _build_chain(CLASS_SHORT, 3)
    monkeypatch.setattr(verifier, "_SIGNING_KEY", b"")
    result = verifier.verify_chain(scope)
    assert (result.state, result.failure_type) == ("DEGRADED", "AUDIT_KEY_UNAVAILABLE")


def test_INV_ARC_016__missing_head_is_degraded(app):
    result = verifier.verify_chain("class:dddddddd-0000-4000-8000-00000000000d")
    assert (result.state, result.failure_type) == ("DEGRADED", "MISSING_CHAIN_HEAD")


@pytest.mark.parametrize("count", [1, 999, 1000, 1001])
def test_INV_ARC_016__verified_always_means_walked_to_the_head(app, count):
    scope = _build_chain(CLASS_LONG, count)
    head = db.session.get(ChainHead, scope)
    result = verifier.verify_chain(scope)
    assert result.state == "VERIFIED"
    assert result.event_count == head.latest_sequence == head.event_count == count
    assert result.last_good_hash == head.latest_hash


def test_INV_ARC_016__nightly_sweep_reports_each_defect_by_scope(app):
    long_scope = _build_chain(CLASS_LONG, 1205)
    short_scope = _build_chain(CLASS_SHORT, 12)
    _privileged_sql("DELETE FROM audit_events WHERE chain_scope = :s AND sequence_number > 10", s=short_scope)
    results = {r.chain_scope: r for r in verifier.run_full_invariant_check()}
    assert (results[long_scope].state, results[long_scope].event_count) == ("VERIFIED", 1205)
    assert (results[short_scope].state, results[short_scope].failure_type) == ("INVALID", "CHAIN_HEAD_MISMATCH")


def test_walk_streams_across_chunks_and_closes_on_early_failure(app, monkeypatch):
    """The walk streams rows in chunks, so memory does not grow with the chain."""
    scope = _build_chain(CLASS_SHORT, 23)
    monkeypatch.setattr(verifier, "_CREATION_PROOF_STREAM_CHUNK", 5)
    clean = verifier.verify_chain(scope)
    assert (clean.state, clean.event_count) == ("VERIFIED", 23)
    _privileged_sql(
        "UPDATE audit_events SET payload_digest = :bad WHERE chain_scope = :s AND sequence_number = 7",
        bad="0" * 64, s=scope,
    )
    first = verifier.verify_chain(scope)
    assert (first.state, first.failure_type, first.first_bad_sequence) == ("INVALID", "BAD_HMAC", 7)
    # An early return closed its stream: the same session walks the chain again.
    assert verifier.verify_chain(scope).first_bad_sequence == 7
