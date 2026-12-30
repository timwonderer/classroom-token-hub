"""#1886 / #1640 / #1832: hall-pass approval under deliberately forced seat contention.

Rent reconciliation (#1640) locks every seat in the class, ascending, and then
the class row (INV-LED-015). While the hall-pass log carried an approver
foreign key, approval had to lock the approving teacher's seat as well (#1832),
because the insert's implicit ``FOR KEY SHARE`` on that seat could otherwise
complete a circular wait against reconciliation.

DOM-PROD-001 v1.17 removes the approver reference from the log: approval
authority is the scoped request context, checked at execution, and the
requesting seat is the row's only seat reference. These tests force the two
contention shapes with real Postgres locks held by a second transaction (not a
mock, and not a race that may or may not happen):

1. A transaction holds the TEACHER's seat ``FOR UPDATE`` (reconciliation's
   class-wide lock set includes it). Approval must complete without waiting on
   it. Persisting the approver again, or locking the approver seat again, makes
   approval block on the held seat and these tests fail.
2. A transaction holds the REQUESTING seat ``FOR UPDATE``. Approval must block
   on exactly that seat, and must not yet hold the class row, so a holder that
   next takes the class (as reconciliation does) cannot deadlock.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Event
from time import monotonic

import pytest
from sqlalchemy import text

from app.extensions import db
from app.feats.base import FEATContext
from app.models import Seat
from app.services.context_resolver import CanonicalContext
from tests.helpers.classroom_initializer import initialize

# Rent and hall pass settings are prerequisites here: start from the preset classroom database.
pytestmark = pytest.mark.preset_classroom


def _teacher_ctx(classroom) -> CanonicalContext:
    return CanonicalContext(
        user_id=classroom.teacher_user.id,
        class_id=classroom.class_id,
        seat_id=classroom.teacher_seat.id,
        actor_role="teacher",
    )


def _student_ctx(classroom, student) -> CanonicalContext:
    return CanonicalContext(
        user_id=student.user.id,
        class_id=classroom.class_id,
        seat_id=student.seat.id,
        actor_role="student",
    )


def _grant(classroom, seat_id, tag, count=1):
    from app.services.entitlement_service import grant_hall_passes

    with FEATContext("FEAT-BYPASS-LEGACY", correlation_id=f"bypass:hp-lock:{tag}"):
        grant_hall_passes(db.session.get(Seat, seat_id), count, correlation_id=f"hp-lock:{tag}")
    db.session.commit()


def _direct_approval(classroom, student, tag):
    from app.feats.prod import record_hall_pass_log

    _grant(classroom, student.seat.id, tag)
    ctx = _teacher_ctx(classroom)

    def approve():
        record_hall_pass_log(
            ctx=ctx, requested_by_seat_id=student.seat.id, destination="Bathroom",
            reason="teacher_approved", idempotency_key=f"hp-lock-log:{tag}",
        )
    return approve


def _request_approval(classroom, student, tag):
    from app.feats.hall_pass_request_feat import (
        approve_hall_pass_request,
        submit_hall_pass_request,
    )
    from tests.helpers import temporal

    _grant(classroom, student.seat.id, tag)
    request = submit_hall_pass_request(
        ctx=_student_ctx(classroom, student), destination="Bathroom",
        requested_at_utc=temporal.now(), idempotency_key=f"hp-lock-req:{tag}",
    )
    db.session.commit()
    ctx, request_id = _teacher_ctx(classroom), request.request_id

    def approve():
        approve_hall_pass_request(
            ctx=ctx, request_id=request_id, idempotency_key=f"hp-lock-approve:{tag}",
        )
    return approve


def _run_against_held_seat(app, *, held_seat_id, class_id, approve, expect_block):
    held, release, attempted = Event(), Event(), Event()
    pids: dict[str, int] = {}

    def holder_scope():
        with app.app_context():
            try:
                with db.engine.connect() as conn, conn.begin():
                    pids["holder"] = conn.execute(text("SELECT pg_backend_pid()")).scalar_one()
                    conn.execute(
                        text("SELECT id FROM seats WHERE id=:id AND class_id=:c FOR UPDATE"),
                        {"id": held_seat_id, "c": class_id},
                    )
                    held.set()
                    assert release.wait(15)
                return "released"
            finally:
                db.session.remove()

    def approval_scope():
        with app.app_context():
            try:
                attempted.set()
                approve()
                db.session.commit()
                return "approved"
            finally:
                db.session.remove()

    with ThreadPoolExecutor(max_workers=2) as pool:
        holder = pool.submit(holder_scope)
        try:
            assert held.wait(10)
            approval = pool.submit(approval_scope)
            assert attempted.wait(10)
            if expect_block:
                # The FEAT may begin its transaction on a different pooled
                # connection, so find the backend the holder blocks rather
                # than trusting a pid read before approve() ran.
                deadline = monotonic() + 5
                # pg_stat_activity is snapshotted per transaction, so each
                # poll reads it on a fresh connection.
                while True:
                    with db.engine.connect() as probe:
                        waiting = probe.execute(
                            text(
                                "SELECT count(*) FROM pg_stat_activity "
                                "WHERE :h = ANY(pg_blocking_pids(pid))"
                            ),
                            {"h": pids["holder"]},
                        ).scalar_one()
                    if waiting:
                        break
                    assert not approval.done(), "approval finished without waiting on its own seat"
                    assert monotonic() < deadline, "approval never blocked on the requesting seat"
                    Event().wait(.01)
                # Blocked on the seat, approval must not already hold the class row.
                with db.engine.begin() as conn:
                    conn.execute(
                        text("SELECT class_id FROM classes WHERE class_id=:c FOR UPDATE NOWAIT"),
                        {"c": class_id},
                    ).one()
            else:
                # The teacher's seat is held for the whole wait: approval must
                # finish anyway, because nothing it does touches that seat.
                assert approval.result(timeout=10) == "approved", (
                    "approval waited on the approver's seat; an approver reference "
                    "or approver lock is back (DOM-PROD-001 v1.17)"
                )
        finally:
            release.set()
        assert holder.result(timeout=15) == "released"
        assert approval.result(timeout=15) == "approved"


@pytest.mark.parametrize("path", ["direct", "request"])
def test_DOM_PROD_001_v1_17__approval_never_waits_on_the_held_teacher_seat(app, path):
    classroom = initialize("chemistry_p1", app)
    with app.app_context():
        student = classroom.students[0]
        build = _direct_approval if path == "direct" else _request_approval
        approve = build(classroom, student, f"teacher-held-{path}")
        teacher_seat_id, class_id = classroom.teacher_seat.id, classroom.class_id
    _run_against_held_seat(
        app, held_seat_id=teacher_seat_id, class_id=class_id, approve=approve, expect_block=False,
    )


@pytest.mark.parametrize("path", ["direct", "request"])
def test_INV_LED_015__approval_blocks_on_the_requesting_seat_before_the_class(app, path):
    classroom = initialize("chemistry_p1", app)
    with app.app_context():
        student = classroom.students[0]
        build = _direct_approval if path == "direct" else _request_approval
        approve = build(classroom, student, f"student-held-{path}")
        student_seat_id, class_id = student.seat.id, classroom.class_id
    _run_against_held_seat(
        app, held_seat_id=student_seat_id, class_id=class_id, approve=approve, expect_block=True,
    )
