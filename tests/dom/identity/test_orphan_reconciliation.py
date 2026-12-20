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


@pytest.mark.parametrize("calls,verified", [(3, 0), (7, 2)])
def test_call_budget_reserves_verification_capacity(protected, calls, verified):
    fake = Simulator(protected, *(_entry(uuid4()) for _ in range(7)))
    result = _run(fake, calls=calls, removals=7)
    assert result.status == "capacity" and result.calls == 1 + 3 * verified
    assert fake.removed == result.verified == verified and result.deferred == 7 - verified


def test_removal_limit_is_independent_of_candidate_count(protected):
    fake = Simulator(protected, *(_entry(uuid4()) for _ in range(7)))
    result = _run(fake, removals=1)
    assert result.verified == 1 and result.deferred == 6


def test_lost_response_stops_dispatch(protected):
    fake = Simulator(protected, _entry(uuid4()), _entry(uuid4()))
    fake.lost = True
    result = _run(fake)
    assert result.attempted == result.uncertain == fake.removed == 1 and not result.verified
    assert protected in fake.rows


@pytest.mark.parametrize("case", [
    "no_overlap", "duplicate", "malformed", "credentials", "aliases", "count", "spelling",
])
def test_invalid_provider_rows_stop_dispatch(protected, case):
    target = _entry(uuid4())
    rows = {
        "no_overlap": (target,),
        "duplicate": (protected, target, target),
        "malformed": (protected, replace(target, external="user_3")),
        "credentials": (protected, replace(target, credentials=protected.credentials)),
        "aliases": (protected, replace(target, aliases=protected.aliases)),
        "count": (protected, replace(target, alias_count=2)),
        "spelling": (replace(protected, credentials=("ab+/cd==",)),
                     replace(target, credentials=("ab-_cd",))),
    }
    fake = Simulator(*rows[case])
    assert _run(fake).status == "invalid" and not fake.removed


@pytest.mark.parametrize("invalid", [dict(total=3), dict(complete=False), dict(stable=False), dict(tenant="other")])
def test_invalid_snapshot_stops_dispatch(protected, monkeypatch, invalid):
    fake = Simulator(protected, _entry(uuid4()))
    monkeypatch.setattr(fake, "snapshot", lambda d: replace(Simulator.snapshot(fake, d), **invalid))
    assert _run(fake).status == "invalid" and not fake.removed


@pytest.mark.parametrize("stage", ["initial", "inventory", "dispatch"])
def test_exclusion_loss_stops_dispatch(protected, stage):
    class LosingLease(Simulator):
        def snapshot(self, deadline):
            snapshot = super().snapshot(deadline)
            if stage == "inventory":
                self.lease = False
            return snapshot

        def remove_exact(self, row, deadline):
            super().remove_exact(row, deadline)
            self.lease = False
            return True

    fake = LosingLease(protected, _entry(uuid4()), _entry(uuid4()))
    fake.lease = stage != "initial"
    result = _run(fake)
    assert result.verified == 0
    assert result.attempted == fake.removed == result.uncertain == int(stage == "dispatch")
    assert result.status == ("uncertain" if stage == "dispatch" else "invalid")


@pytest.mark.parametrize("stage", ["before_read", "during_read"])
def test_elapsed_budget_stops_dispatch(protected, monkeypatch, stage):
    fake = Simulator(protected, _entry(uuid4()))
    ticks = iter([0] if stage == "before_read" else [0, 0, 0])
    monkeypatch.setattr(sweep, "monotonic", lambda: next(ticks, 61))
    assert _run(fake).status == "capacity" and not fake.removed
    assert fake.reads == int(stage == "during_read")


@pytest.mark.parametrize("failure", ["authorized", "attempt"])
def test_mandatory_audit_failure_stops_dispatch(protected, monkeypatch, failure):
    fake = Simulator(protected, _entry(uuid4()))
    emit = sweep.emit_audit_event

    def fail(table, pk, op, fields, **kwargs):
        if fields["outcome"] == failure:
            raise RuntimeError
        return emit(table, pk, op, fields, **kwargs)

    monkeypatch.setattr(sweep, "emit_audit_event", fail)
    assert _run(fake).status == "invalid" and not fake.removed
    assert fake.reads == (0 if failure == "authorized" else 2)


def test_current_sysadmin_is_protected(protected):
    from app.feats.base import FEATContext
    from app.services.identity_service import create_system_principal
    with FEATContext("FEAT-IDEN-008", idempotency_key="orphan:sysadmin"):
        create_system_principal("protected_sysadmin")
    admin = _entry(User.query.filter_by(user_role="sysadmin").one().id)
    fake = Simulator(admin, protected, _entry(uuid4()))
    assert _run(fake).verified == 1
    assert fake.rows == [admin, protected]


def test_late_credential_is_rediscovered_after_uncertain_removal(protected):
    target = _entry(uuid4())
    fake = Simulator(protected, target)
    fake.lost = True
    assert _run(fake).uncertain == 1
    fake.lost = False
    fake.rows.append(replace(target, credentials=(uuid4().hex,)))
    assert _run(fake).verified == 1
    assert fake.rows == [protected]


def test_unverified_removal_stops_run(protected, monkeypatch):
    fake = Simulator(protected, _entry(uuid4()), _entry(uuid4()))
    monkeypatch.setattr(fake, "remove_exact", lambda row, deadline: True)
    result = _run(fake)
    assert result.attempted == result.uncertain == 1 and result.verified == 0


def test_empty_writer_stops_dispatch(protected, monkeypatch):
    fake = Simulator(protected, _entry(uuid4()))
    monkeypatch.setattr(sweep, "_writer_ids", lambda: set())
    assert _run(fake).status == "invalid" and not fake.removed
