"""What the database refuses for Jobs rows (DOM-JOB-001 §V, §XII.1; DOM-POL-001A §V.G)."""

from __future__ import annotations

import secrets
from uuid import uuid4

import pytest
import sqlalchemy as sa

from app.extensions import db
from app.feats.base import FEATContext
from app.models import JobContract, JobContractEvent, JobPosting, JobPostingRelease
from tests.helpers import temporal
from tests.helpers.classroom_initializer import initialize
from tests.helpers.jobs_domain import job_contract, job_event, job_posting, job_release, record_job_row
from tests.helpers.ledger import record_ledger_fixture


def _text(body="Done."):
    return {"body": body, "text_nonce": secrets.token_bytes(32)}


def _feat():
    return FEATContext("FEAT-TEST-SETUP", idempotency_key=f"jobs:{uuid4()}")


@pytest.fixture
def jobs(app):
    """One class holding a posting, a contract with one event, and a release decision."""
    room = initialize("chemistry_p1", app)
    student, teacher = room.students[0].seat.id, room.teacher_seat.id
    with _feat():
        posting = record_job_row(job_posting(room.class_id))
        contract = record_job_row(job_contract(posting, student))
        record_job_row(job_event(contract, 1, "SUBMITTED", student, **_text()))
        record_job_row(job_release(posting, teacher))
    db.session.commit()
    return room, posting, contract


def _refused(row, match, **kwargs):
    with pytest.raises(sa.exc.DBAPIError, match=match):
        with _feat():
            record_job_row(row, **kwargs)
        db.session.commit()
    db.session.rollback()


def _sql(statement, **params):
    db.session.execute(sa.text(statement), params)


# --- lineage and immutability ------------------------------------------------

@pytest.mark.parametrize("build", [
    lambda room, posting, contract: job_posting(room.class_id),
    lambda room, posting, contract: job_contract(posting, room.students[1].seat.id),
    lambda room, posting, contract: job_event(contract, 2, "RETURNED", room.teacher_seat.id, **_text()),
], ids=["posting", "contract", "event"])
def test_a_row_without_creation_lineage_cannot_commit(jobs, build):
    _refused(build(*jobs), "requires matching creation audit lineage", lineage=False)


def test_a_release_without_creation_lineage_cannot_commit(jobs):
    room, _, _ = jobs
    with _feat():
        other = record_job_row(job_posting(room.class_id))
    db.session.commit()
    _refused(job_release(other, room.teacher_seat.id), "requires matching creation audit lineage", lineage=False)


def test_lineage_borrowed_from_another_row_cannot_commit(jobs):
    room, _, _ = jobs
    with pytest.raises(sa.exc.DBAPIError, match="requires matching creation audit lineage"):
        with _feat():
            first = record_job_row(job_posting(room.class_id))
            second = record_job_row(job_posting(room.class_id), lineage=False)
            for field in ("lineage_event_id", "lineage_token", "lineage_version"):
                setattr(second, field, getattr(first, field))
        db.session.commit()
    db.session.rollback()


@pytest.mark.parametrize("statement", [
    "UPDATE job_postings SET payout_cents = 500",
    "UPDATE job_postings SET title = 'Changed'",
    "UPDATE job_postings SET payout_cents = 500, availability_state = 'RETIRED'",
    "UPDATE job_contracts SET deadline_at = :instant",
    "UPDATE job_contract_events SET body = 'x'::bytea",
    "UPDATE job_contract_events SET lineage_token = 'forged'",
    "UPDATE job_posting_releases SET released_at = :instant",
])
def test_recorded_rows_cannot_be_rewritten(jobs, statement):
    with pytest.raises(sa.exc.DBAPIError, match="append-only"):
        _sql(statement, **({"instant": temporal.now()} if ":instant" in statement else {}))
    db.session.rollback()


def test_a_posting_can_be_hidden_and_retired(jobs):
    _, posting, _ = jobs
    for state in ("HIDDEN", "RETIRED"):
        _sql("UPDATE job_postings SET availability_state = :s", s=state)
        db.session.commit()
        assert db.session.query(JobPosting.availability_state).scalar() == state


@pytest.mark.parametrize("table", ["job_contract_events", "job_contracts", "job_posting_releases", "job_postings"])
def test_rows_cannot_be_deleted_directly(jobs, table):
    with pytest.raises(sa.exc.DBAPIError, match="removed only with their seat or class"):
        _sql(f"DELETE FROM {table}")
    db.session.rollback()


def test_destroying_a_seat_takes_its_contracts_and_leaves_the_class_records(jobs):
    room, _, _ = jobs
    _sql("DELETE FROM seats WHERE id = :id", id=room.students[0].seat.id)
    db.session.commit()

    assert db.session.query(JobContract).count() == 0
    assert db.session.query(JobContractEvent).count() == 0
    assert db.session.query(JobPosting).count() == 1
    assert db.session.query(JobPostingRelease).count() == 1


def test_destroying_a_class_leaves_another_class_untouched(app, jobs):
    room, _, _ = jobs
    other = initialize("ap_csp_p3", app)
    with _feat():
        kept = record_job_row(job_posting(other.class_id))
        record_job_row(job_contract(kept, other.students[0].seat.id))
    db.session.commit()

    _sql("SET LOCAL cth.class_universe_destroying = 'on'")
    for table in ("job_contract_events", "job_contracts", "job_posting_releases", "job_postings"):
        _sql(f"DELETE FROM {table} WHERE class_id = :c", c=room.class_id)
    db.session.commit()

    for model in (JobPosting, JobContract):
        assert [c for (c,) in db.session.query(model.class_id)] == [other.class_id]


# --- class scope ---------------------------------------------------------------

def test_a_contract_needs_a_student_seat_of_its_class(app, jobs):
    room, posting, _ = jobs
    other = initialize("ap_csp_p3", app)
    _refused(job_contract(posting, other.students[0].seat.id), "student seat of the same class")
    _refused(job_contract(posting, room.teacher_seat.id), "student seat of the same class")


def test_an_event_and_a_release_need_actors_of_their_class(app, jobs):
    room, _, contract = jobs
    other = initialize("ap_csp_p3", app)
    _refused(job_event(contract, 2, "RELEASE_REQUESTED", other.students[0].seat.id), "actor of the same class")
    with _feat():
        unreleased = record_job_row(job_posting(room.class_id))
    db.session.commit()
    _refused(job_release(unreleased, other.teacher_seat.id), "a teacher of the same class")
    _refused(job_release(unreleased, room.students[0].seat.id), "a teacher of the same class")


def test_INV_ARC_021__the_database_leaves_the_posting_family_to_the_feat(jobs):
    room, _, _ = jobs
    with _feat():
        # A family no job_postings row has: resolving it is Policies' answer, asked for by the FEAT.
        record_job_row(job_release(job_posting(room.class_id), room.teacher_seat.id))
    db.session.commit()
    assert JobPostingRelease.query.filter_by(class_id=room.class_id).count() == 2


def test_an_event_carries_its_contracts_correlation(jobs):
    room, _, contract = jobs
    _refused(
        job_event(contract, 2, "RELEASE_REQUESTED", room.students[0].seat.id, correlation_id="another"),
        "its correlation")


# --- one of each -----------------------------------------------------------------

def test_a_seat_accepts_a_posting_once_per_cycle(jobs):
    _, posting, contract = jobs
    _refused(job_contract(posting, contract.seat_id), "uq_job_contracts_seat_family_cycle")


def test_a_contract_ends_once_and_is_refunded_once(jobs):
    room, _, contract = jobs
    teacher = room.teacher_seat.id
    with _feat():
        record_job_row(job_event(contract, 2, "REJECTED", teacher, **_text()))
        record_job_row(job_event(contract, 3, "DEPOSIT_REFUNDED", teacher, amount_cents=200))
    db.session.commit()

    _refused(job_event(contract, 4, "ACCEPTED", teacher, amount_cents=1000), "uq_job_contract_events_terminal")
    _refused(job_event(contract, 4, "DEPOSIT_REFUNDED", teacher, amount_cents=200), "uq_job_contract_events_refund")
    _refused(job_event(contract, 3, "RELEASE_REQUESTED", teacher), "uq_job_contract_events_number")


def test_a_posting_family_is_released_once(jobs):
    room, posting, _ = jobs
    _refused(job_release(posting, room.teacher_seat.id), "job_posting_releases_pkey")


# --- terms and event contents ------------------------------------------------------

@pytest.mark.parametrize("changes,constraint", [
    ({"payout_cents": 99, "deposit_cents": 0}, "payout"),
    ({"deposit_cents": 99}, "deposit"),
    ({"deposit_cents": 1001}, "deposit"),
    ({"is_repeating": False}, "deadline"),
    ({"job_type": "SIDE_GIG"}, "release_cutoff"),
    ({"release_cutoff_days": None}, "release_cutoff"),
    ({"cooldown_cycles": -1}, "cooldown"),
    ({"spots": 0}, "limits"),
    ({"acceptance_quota": 0}, "limits"),
    ({"rejection_limit": 0}, "limits"),
    ({"job_type": "EMPLOYMENT"}, "type"),
    ({"text_nonce": b"short"}, "nonce"),
])
def test_unlawful_posting_terms_are_refused(jobs, changes, constraint):
    room, _, _ = jobs
    _refused(job_posting(room.class_id, **changes), f"ck_job_postings_{constraint}")


def test_posting_terms_are_accepted_at_their_limits(jobs):
    room, _, _ = jobs
    with _feat():
        record_job_row(job_posting(room.class_id, payout_cents=100, deposit_cents=100, release_cutoff_days=0))
        record_job_row(job_posting(room.class_id, deposit_cents=0, job_type="SIDE_GIG", release_cutoff_days=None))
        record_job_row(job_posting(
            room.class_id, is_repeating=False, deadline_at=temporal.shifted(temporal.now(), hours=1)))
    db.session.commit()


def test_a_one_time_posting_has_no_cooldown(jobs):
    room, _, _ = jobs
    _refused(job_posting(
        room.class_id, is_repeating=False, deadline_at=temporal.now(), cooldown_cycles=1), "ck_job_postings_cooldown")


@pytest.mark.parametrize("event_type,changes,constraint", [
    ("RETURNED", {}, "body"),
    ("REJECTED", {}, "body"),
    ("RELEASE_REQUESTED", _text(), "body"),
    ("ACCEPTED", {}, "amount"),
    ("ACCEPTED", {"amount_cents": 99}, "amount"),
    ("RETURNED", {"amount_cents": 100, **_text()}, "amount"),
    ("ACCEPTED", {"amount_cents": 100, "body": "No secret"}, "nonce"),
    ("ACCEPTED", {"amount_cents": 100, "text_nonce": secrets.token_bytes(32)}, "nonce"),
    ("DEFAULTED", {}, "type"),
])
def test_unlawful_event_contents_are_refused(jobs, event_type, changes, constraint):
    room, _, contract = jobs
    _refused(job_event(contract, 2, event_type, room.teacher_seat.id, **changes),
             f"ck_job_contract_events_{constraint}")


def test_event_text_is_encrypted_at_rest(jobs):
    stored = db.session.execute(sa.text("SELECT body FROM job_contract_events")).scalar()
    assert b"Done." not in bytes(stored)
    assert db.session.query(JobContractEvent.body).scalar() == "Done."


# --- Ledger ----------------------------------------------------------------------------

def test_a_deposit_is_returned_at_most_once(app):
    room = initialize("chemistry_p1", app)
    row = {"seat_id": room.students[0].seat.id, "class_id": room.class_id}
    with FEATContext("FEAT-LED-001", idempotency_key="jobs:return:first"):
        deposits = [record_ledger_fixture(**row, amount=-2, type="job_deposit") for _ in range(2)]
        for deposit in deposits:
            record_ledger_fixture(**row, amount=2, type="job_deposit_return", original_transaction_id=deposit.id)
    db.session.commit()
    first = deposits[0].id

    with pytest.raises(sa.exc.IntegrityError, match="uq_ledger_job_deposit_return_origin"):
        with FEATContext("FEAT-LED-001", idempotency_key="jobs:return:second"):
            record_ledger_fixture(**row, amount=1, type="job_deposit_return", original_transaction_id=first)
    db.session.rollback()
