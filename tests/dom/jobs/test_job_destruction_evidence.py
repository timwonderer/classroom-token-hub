"""Destroying a Seat, class or teacher signs what it destroys (DOM-OPS-002 §2.6; DOM-JOB-001 §XIII)."""

from __future__ import annotations

import ast
import logging
from pathlib import Path
from uuid import uuid4

import pytest
import sqlalchemy as sa

from app.extensions import db
from app.feats import job_evidence as job_evidence_feat
from app.feats.base import FEATContext
from app.models import AuditEvent, ClassEconomy, JobContract, JobPosting, Seat
from app.services import audit_service, job_evidence, teacher_destruction
from app.services.context_resolver import CanonicalContext
from app.utils import student_deletion
from tests.dom.identity.helpers import admin_delete_class, valid_destruction_gate
from tests.dom.identity.test_teacher_destruction_races import _retention
from tests.dom.jobs.test_job_evidence import accept, act, before_command, command, history, nightly, tamper
from tests.helpers.canonical_classroom import login_teacher
from tests.helpers.classroom_initializer import initialize
from tests.helpers.destruction import manual_proof
from tests.helpers.jobs_domain import job_posting, record_job_row
from tests.helpers.canonical_session import request_principal
from tests.helpers.class_request import class_request
from tests.helpers.destruction import account_gate_phrase


def _bulk(client, seat_ids, phrase, **proof):
    response = client.post("/admin/students/bulk-delete", json={
        "student_ids": seat_ids, **valid_destruction_gate(phrase), **proof})
    assert response.status_code == 200, response.get_json()


def _phrase(room):
    return f"DELETE {room.economy.display_name}".upper()


def _keys():
    return dict(correlation_id=f"corr_{uuid4().hex}", idempotency_key=f"jobs-destroy:{uuid4()}")


def _signed_in(client):
    """Direct FEAT calls run in pytest-flask's request; give it the client's session."""
    from flask import session
    with client.session_transaction() as signed_in:
        session.update(signed_in)


def _context(room):
    return CanonicalContext(user_id=room.teacher_user_id, class_id=room.class_id, seat_id=room.teacher_seat_id,
                            actor_role="teacher")


def _deletions(class_id):
    return [(e.table_name, e.row_pk) for e in AuditEvent.query.filter_by(
        class_id=class_id, operation="DELETE").order_by(AuditEvent.sequence_number)]


# --- one Seat -----------------------------------------------------------------------

def _seat_by_roster(client, room, seat_id):
    _bulk(class_request(client, room.class_id), [seat_id], "DELETE STUDENTS")


def _seat_by_class_configuration(client, room, seat_id):
    from app.feats.class_configuration import execute_remove_student_seat
    assert execute_remove_student_seat(
        canonical_context=_context(room), class_id=room.class_id, seat_id=seat_id, force=True, **_keys()).success


def _seat_by_pending_removal(client, room, seat_id):
    from app.feats.identity_feat import remove_pending_student_seat
    with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"unclaim:{uuid4()}"):
        seat = db.session.get(Seat, seat_id)
        user = seat.user
        user.last_active_class_id = user.last_active_seat_id = None
        seat.user_id = seat.claimed_at = None
    db.session.commit()
    _signed_in(client)
    assert remove_pending_student_seat(canonical_context=_context(room), seat_id=seat_id,
                                       principal=request_principal(), **_keys()) == "REMOVED"
    db.session.commit()


@pytest.mark.parametrize("destroy", [_seat_by_roster, _seat_by_class_configuration, _seat_by_pending_removal],
                         ids=["roster", "class-configuration", "pending"])
@pytest.mark.parametrize("deposit_cents", [0, 200])
def test_destroying_a_seat_is_lawful_and_later_deletion_is_not(client, app, destroy, deposit_cents):
    room = initialize("chemistry_p1", app)
    login_teacher(client, room)
    student, other = (s.seat.id for s in room.students[:2])
    with command():
        posting = record_job_row(job_posting(room.class_id, deposit_cents=deposit_cents))
    doomed, kept = accept(posting, student).id, accept(posting, other).id
    act(db.session.get(JobContract, doomed), 1, "SUBMITTED", student, body="Mine")

    ledger_writes = []

    def observe_ledger_writes(_conn, _cursor, statement, _parameters, _context, _many):
        sql = statement.lstrip().lower()
        if sql.startswith(("delete from ledger_transaction", "update ledger_transaction")):
            ledger_writes.append(sql)

    sa.event.listen(db.engine, "before_cursor_execute", observe_ledger_writes)
    try:
        destroy(client, room, student)
    finally:
        sa.event.remove(db.engine, "before_cursor_execute", observe_ledger_writes)
    assert ledger_writes == []  # the database cascade owns Ledger destruction

    db.session.expire_all()
    assert db.session.get(Seat, student) is None and db.session.get(JobContract, doomed) is None
    assert _deletions(room.class_id) == [("job_contracts", str(doomed))]
    event = AuditEvent.query.filter_by(class_id=room.class_id, operation="DELETE").one()
    assert (event.seat_id, event.actor_id_hash, event.actor_type) == (None, None, None)
    assert nightly(room.class_id) == ("VERIFIED", None)
    assert before_command(room.class_id, kept) == ("COMPLETE", None)

    tamper("DELETE FROM job_contracts WHERE id = :id", id=kept)
    assert nightly(room.class_id) == ("INVALID", "UNEXPLAINED_DELETION")


def test_a_seat_without_contracts_needs_no_evidence(client, app):
    room = initialize("chemistry_p1", app)
    login_teacher(client, room)
    seat_id = room.students[2].seat.id
    _bulk(class_request(client, room.class_id), [seat_id], "DELETE STUDENTS")
    db.session.expire_all()
    assert db.session.get(Seat, seat_id) is None
    assert _deletions(room.class_id) == []


def test_every_contract_of_the_seat_is_named(client, app):
    room = initialize("chemistry_p1", app)
    login_teacher(client, room)
    jobs = history(room)
    second = accept(db.session.get(JobPosting, jobs.spare), jobs.student).id
    _bulk(class_request(client, room.class_id), [jobs.student], "DELETE STUDENTS")
    assert _deletions(room.class_id) == [("job_contracts", str(jobs.done)), ("job_contracts", str(second))]
    assert nightly(room.class_id) == ("VERIFIED", None)


def test_a_seat_deleted_without_evidence_is_reported(jobs_room):
    room, jobs = jobs_room
    db.session.execute(sa.text("DELETE FROM seats WHERE id = :id"), {"id": jobs.student})
    db.session.commit()
    assert nightly(room.class_id) == ("INVALID", "UNEXPLAINED_DELETION")


@pytest.fixture
def jobs_room(app):
    room = initialize("chemistry_p1", app)
    return room, history(room)


# --- a class ----------------------------------------------------------------------------

@pytest.mark.parametrize("entry", ["class", "roster"])
def test_destroying_a_class_is_lawful(client, app, entry):
    survivor = initialize("ap_csp_p3", app)  # the same teacher, so the account survives
    room = initialize("chemistry_p1", app)
    kept, jobs = history(survivor), history(room)
    login_teacher(client, room)

    if entry == "class":
        assert admin_delete_class(class_request(client, jobs.class_id), **manual_proof(client, "class"),
                                  **valid_destruction_gate(_phrase(room))).status_code == 200
    else:
        ids = [s.seat_id for s in room.students]
        _bulk(class_request(client, room.class_id), ids, "DELETE CLASS", **manual_proof(class_request(client, room.class_id), "roster", ids))

    db.session.expire_all()
    assert db.session.get(ClassEconomy, room.class_id) is None
    for table in job_evidence.JOB_TABLES:
        assert db.session.execute(sa.text(f"SELECT count(*) FROM {table} WHERE class_id = :c"),
                                  {"c": room.class_id}).scalar() == 0
    assert _deletions(room.class_id) == [("classes", room.class_id)]
    assert nightly(room.class_id) == nightly(survivor.class_id) == ("VERIFIED", None)
    assert before_command(survivor.class_id, kept.done) == ("COMPLETE", None)

    tamper("DELETE FROM job_postings WHERE policy_uuid = :p", p=kept.spare)
    assert nightly(survivor.class_id) == ("INVALID", "UNEXPLAINED_DELETION")


def test_a_class_deleted_without_evidence_is_reported(jobs_room):
    room, _ = jobs_room
    tables = (*job_evidence.JOB_TABLES, "classes")
    tamper(*(f"DELETE FROM {table} WHERE class_id = :c" for table in tables), c=room.class_id)
    assert nightly(room.class_id) == ("INVALID", "UNEXPLAINED_DELETION")


# --- a teacher account ---------------------------------------------------------------------

@pytest.mark.parametrize("entry", ["account", "class", "roster", "retention"])
def test_destroying_a_teacher_leaves_evidence_and_nothing_else(client, app, caplog, entry):
    room = initialize("chemistry_p1", app)
    bystander = history(initialize("biology_block_a", app))
    jobs = history(room)
    secret = f"SECRET{uuid4().hex}"
    extra = accept(db.session.get(JobPosting, jobs.spare), jobs.student)
    nonce = act(extra, 1, "SUBMITTED", jobs.student, body=secret).text_nonce.hex()
    principals = [room.teacher_user_id, *(s.user_id for s in room.students)]
    login_teacher(client, room)

    with caplog.at_level(logging.DEBUG):
        if entry == "account":
            response = client.post("/admin/account-delete", data=dict(
                request_type="account", **valid_destruction_gate(account_gate_phrase(client)),
                **manual_proof(client, "account")))
            assert response.location.endswith("/admin/login")
        elif entry == "class":
            response = admin_delete_class(
                class_request(client, jobs.class_id), **valid_destruction_gate(_phrase(room)), **manual_proof(client, "class"))
            assert response.get_json()["account_deleted"]
        elif entry == "roster":
            ids = [s.seat_id for s in room.students]
            _bulk(class_request(client, room.class_id), ids, "DELETE TEACHER ACCOUNT", **manual_proof(class_request(client, jobs.class_id), "roster", ids))
        else:
            assert _retention(room)[1]()

    db.session.expire_all()
    assert db.session.get(ClassEconomy, room.class_id) is None
    assert _deletions(room.class_id) == [("classes", room.class_id)]
    assert nightly(room.class_id) == nightly(bystander.class_id) == ("VERIFIED", None)
    assert db.session.get(ClassEconomy, bystander.class_id) and db.session.get(JobContract, bystander.done)
    assert _deletions(bystander.class_id) == []

    # Neither the text, its digest secret nor a principal survives in any table or log.
    traces = [secret, nonce, *principals]
    for table in sa.inspect(db.engine).get_table_names():
        for trace in traces:
            assert not db.session.execute(sa.text(f'SELECT 1 FROM "{table}" t WHERE t::text LIKE :v LIMIT 1'),
                                          {"v": f"%{trace}%"}).first(), table
    assert not any(value in caplog.text for value in (secret, nonce))


# --- all or nothing ---------------------------------------------------------------------------

def _fail(*args, **kwargs):
    raise RuntimeError("injected failure")


def _signed_total():
    return db.session.query(AuditEvent.id).count()


@pytest.mark.parametrize("module,name", [
    (job_evidence_feat, "emit_audit_event"),         # the evidence cannot be written
    (student_deletion, "delete_user_if_orphaned"),   # the deletion fails after it
], ids=["evidence", "deletion"])
def test_a_failed_seat_destruction_changes_nothing(jobs_room, monkeypatch, module, name):
    room, jobs = jobs_room
    before = _signed_total()
    monkeypatch.setattr(module, name, _fail)
    with pytest.raises(RuntimeError, match="injected"):
        with FEATContext("FEAT-IDEN-006", idempotency_key=f"jobs:{uuid4()}"):
            with job_evidence_feat.signed_seat_destruction(room.class_id, jobs.student):
                student_deletion.remove_student_from_teacher_scope(
                    jobs.student, room.teacher_user_id, room.class_id)
    monkeypatch.undo()
    db.session.rollback()
    assert _signed_total() == before
    assert before_command(room.class_id, jobs.done) == ("COMPLETE", None)
    assert nightly(room.class_id) == ("VERIFIED", None)


@pytest.mark.parametrize("module,name", [
    (audit_service, "emit_audit_event"),
    (teacher_destruction, "_delete_orphan_students"),
    (teacher_destruction, "_confirm_class_destroyed"),
])
def test_a_failed_class_destruction_changes_nothing(jobs_room, monkeypatch, module, name):
    room, jobs = jobs_room
    before = _signed_total()
    monkeypatch.setattr(module, name, _fail)
    with pytest.raises(RuntimeError, match="injected"):
        with FEATContext("FEAT-CLASS-006", idempotency_key=f"jobs:{uuid4()}"):
            teacher_destruction._destroy_class_scope_rows(class_id=room.class_id, canonical_context=_context(room))
    monkeypatch.undo()
    db.session.rollback()
    assert _signed_total() == before
    assert before_command(room.class_id, jobs.done) == ("COMPLETE", None)
    assert nightly(room.class_id) == ("VERIFIED", None)


# --- every deletion path, and the layering ----------------------------------------------------

SEAT_DELETIONS = {"delete_seat_with_profile", "remove_student_from_teacher_scope"}


def _name(call):
    return getattr(call.func, "id", getattr(call.func, "attr", None)) if isinstance(call, ast.Call) else None


def unsigned_seat_deletions(source):
    """Lines that delete a Seat outside ``with signed_seat_destruction(...)``."""
    tree = ast.parse(source)
    signed = {id(node) for block in ast.walk(tree) if isinstance(block, ast.With)
              and any(_name(item.context_expr) == "signed_seat_destruction" for item in block.items)
              for node in ast.walk(block)}
    return [node.lineno for node in ast.walk(tree) if _name(node) in SEAT_DELETIONS and id(node) not in signed]


def test_every_seat_deletion_is_signed():
    sources = {path: path.read_text() for path in (Path(__file__).parents[3] / "app").rglob("*.py")}
    assert not {str(path): lines for path, text in sources.items() if (lines := unsigned_seat_deletions(text))}
    assert sum(text.count("with signed_seat_destruction(") for text in sources.values()) == 3


def test_the_guard_sees_an_unsigned_seat_deletion():
    assert unsigned_seat_deletions("with other(a):\n    setup.delete_seat_with_profile(seat)") == [2]
    assert unsigned_seat_deletions("with signed_seat_destruction(c, s):\n    delete_seat_with_profile(seat)") == []


def foreign_models(source):
    """Models other than Operations' own that a module imports."""
    return {alias.name for node in ast.walk(ast.parse(source)) if isinstance(node, ast.ImportFrom)
            and node.module == "app.models" for alias in node.names} - {"AuditEvent", "ChainHead"}


def test_INV_ARC_021__operations_reads_no_other_domains_rows():
    assert foreign_models(Path(job_evidence.__file__).read_text()) == set()
    assert foreign_models("def f():\n    from app.models import AuditEvent, JobContract") == {"JobContract"}
