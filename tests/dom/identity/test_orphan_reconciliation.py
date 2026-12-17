"""Isolated FEAT-IDEN-108 contract exercise, never a Passwordless integration."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from queue import Queue
from threading import Event
from uuid import uuid4

import pytest
from flask import current_app
from sqlalchemy import event

from app.extensions import db
from app.feats import orphan_reconciliation as sweep
from app.models import AuditEvent, User
from app.utils.user_ids import passkey_external_id
from tests.helpers.classroom_initializer import initialize


def _entry(uid):
    return sweep.Entry(passkey_external_id(uid), (uuid4().hex,), (uuid4().hex,), 1, 1)


class Simulator:
    lease = True
    lost = False

    def __init__(self, *rows):
        self.rows = list(rows)
        self.reads = self.removed = 0

    def exclusive(self, tenant):
        return self.lease and tenant == "isolated"

    def snapshot(self, deadline):
        assert not db.session().in_transaction()
        self.reads += 1
        return sweep.Snapshot("isolated", tuple(self.rows), len(self.rows), True, True)

    def remove_exact(self, row, deadline):
        assert not db.session().in_transaction()
        self.removed += 1
        self.rows.remove(row)
        if self.lost:
            raise TimeoutError
        return True


def _run(fake, calls=20, removals=2):
    app = current_app._get_current_object()

    def worker():
        with app.app_context():
            return sweep.exercise_orphan_sweep(
                fake, tenant="isolated", calls=calls, removals=removals, seconds=60,
            )
    with ThreadPoolExecutor(1) as pool:
        return pool.submit(worker).result(timeout=65)


@pytest.fixture
def protected(app):
    row = _entry(initialize("chemistry_p1", app).teacher_user.id)
    db.session.remove()
    return row


@pytest.mark.parametrize("early", [True, False])
def test_writer_commit_before_comparison_or_before_dispatch(app, protected, early):
    # An uncommitted teacher exists on a second connection. Release its
    # transaction before either the initial or the final writer comparison.
    ready, release = Queue(), Event()

    def provision():
        with app.app_context():
            def pause(session, context):
                for obj in session.new:
                    if isinstance(obj, User) and obj.user_role == "teacher":
                        ready.put(obj.id)
                        assert release.wait(30)
            event.listen(db.session(), "after_flush", pause)
            initialize("biology_block_a", app)

    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(provision)
        try:
            candidate = _entry(ready.get(timeout=30))

            class Concurrent(Simulator):
                def snapshot(self, deadline):
                    if self.reads == (0 if early else 1):
                        release.set()
                        future.result(timeout=30)
                    return super().snapshot(deadline)

            fake = Concurrent(protected, candidate)
            outcome = _run(fake)
        finally:
            release.set()
            future.result(timeout=30)
    assert outcome.status == "complete"
    assert outcome.eligible == outcome.deferred == int(not early)
    assert fake.removed == 0
    assert AuditEvent.query.filter_by(feat_id="FEAT-IDEN-108").count() == (1 if early else 3)


def test_budget_after_full_comparison_and_uncertain_result(protected):
    fake = Simulator(protected, *(_entry(uuid4()) for _ in range(7)))
    assert _run(fake, calls=3).attempted == 0
    result = _run(fake, calls=7)
    assert (result.status, result.calls, result.verified, result.deferred) == ("capacity", 7, 2, 5)
    fake.lost = True
    result = _run(fake)
    assert result.attempted == result.uncertain == 1 and not result.verified
    assert protected in fake.rows and fake.removed == 3
    fake.lost = False
    fake.rows.append(_entry(uuid4()))
    assert _run(fake).eligible == 5


def test_invalid_comparisons_and_isolation_stop_dispatch(protected, monkeypatch):
    target = _entry(uuid4())
    for rows in (
        (target,), (protected, target, target),
        (protected, replace(target, external="user_3")),
        (protected, replace(target, credentials=protected.credentials)),
        (protected, replace(target, aliases=protected.aliases)),
        (protected, replace(target, alias_count=2)),
    ):
        fake = Simulator(*rows)
        assert _run(fake).status == "invalid" and not fake.removed
    fake = Simulator(protected, target)
    for invalid in (dict(total=3), dict(complete=False), dict(stable=False), dict(tenant="other")):
        with monkeypatch.context() as patch:
            patch.setattr(fake, "snapshot", lambda d: replace(Simulator.snapshot(fake, d), **invalid))
            assert _run(fake).status == "invalid" and not fake.removed
    fake.lease = False
    assert _run(fake).status == "invalid" and not fake.removed
    fake.lease = True
    def unavailable(*args, **kwargs):
        raise RuntimeError
    monkeypatch.setattr(sweep, "emit_audit_event", unavailable)
    assert _run(fake).status == "invalid" and not fake.removed


def test_current_sysadmin_late_arrival_and_exclusion_loss(protected, monkeypatch):
    from app.feats.base import FEATContext
    from app.services.identity_service import create_system_principal
    with FEATContext("FEAT-IDEN-008", idempotency_key="orphan:sysadmin"):
        create_system_principal("protected_sysadmin")
    admin = _entry(User.query.filter_by(user_role="sysadmin").one().id)
    target = _entry(uuid4())
    fake = Simulator(admin, protected, target)
    assert _run(fake).verified == 1
    assert fake.rows == [admin, protected]
    # Same external ID with a late credential must be rediscovered from scratch.
    fake.rows.append(replace(target, credentials=(uuid4().hex,)))
    assert _run(fake).verified == 1
    assert fake.rows == [admin, protected]
    fake.rows.append(target)

    def lose_lease(deadline):
        snapshot = Simulator.snapshot(fake, deadline)
        fake.lease = False
        return snapshot

    monkeypatch.setattr(fake, "snapshot", lose_lease)
    assert _run(fake).attempted == 0
    assert target in fake.rows


def test_failing_attempt_and_uncertain_verification_stop_the_run(protected, monkeypatch):
    fake = Simulator(protected, _entry(uuid4()), _entry(uuid4()))
    emit = sweep.emit_audit_event

    def fail_attempt(table, pk, op, fields, **kwargs):
        if fields["outcome"] == "attempt":
            raise RuntimeError
        return emit(table, pk, op, fields, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(sweep, "emit_audit_event", fail_attempt)
        assert _run(fake).status == "invalid" and not fake.removed
    monkeypatch.setattr(fake, "remove_exact", lambda row, deadline: True)
    result = _run(fake)
    assert result.attempted == result.uncertain == 1 and result.verified == 0
    with monkeypatch.context() as patch:
        patch.setattr(sweep, "_writer_ids", lambda: set())
        assert _run(fake).status == "invalid" and not fake.removed
