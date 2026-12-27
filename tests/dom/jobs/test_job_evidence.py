"""Jobs records are complete and unaltered, or the check says so (DOM-OPS-002 §6.2D, §6.3; DOM-JOB-001 §XII)."""

from __future__ import annotations

import hashlib
import secrets
from contextlib import contextmanager
from decimal import Decimal
from threading import Thread
from types import SimpleNamespace
from uuid import uuid4

import pytest
import sqlalchemy as sa
from cryptography.fernet import InvalidToken

from app.extensions import db
from app.feats.base import FEATContext, InvariantViolation
from app.feats.job_evidence import (
    check_contract_evidence, get_contract_effects, signed_seat_destruction, verify_scope_records,
)
from app.models import AuditEvent, JobContract, JobContractEvent, JobPosting, JobPostingRelease
from app.services import job_evidence, teacher_destruction
from app.services.audit_service import emit_audit_event
from app.services.job_evidence import ContractRecords
from app.services.ledger_command_service import create_reserved_effects
from app.utils import audit_verifier as verifier
from tests.helpers.classroom_initializer import initialize
from tests.helpers.jobs_domain import job_contract, job_event, job_posting, job_release, record_job_row

LINEAGE = {"lineage_event_id", "lineage_token", "lineage_version"}


# --- recording lawful history ---------------------------------------------------

@contextmanager
def command(correlation_id=None):
    """One Jobs command: its records and Ledger effects share the contract's correlation."""
    with FEATContext("FEAT-JOB-001", correlation_id=correlation_id, idempotency_key=f"job-test:{uuid4()}"):
        yield
    db.session.commit()


def post(contract, key, *effects):
    """Record Ledger effects of one command as ``(type, cents, extra)``."""
    seat = contract.seat_id
    rows, _ = create_reserved_effects(
        class_id=contract.class_id, feat_code="FEAT-JOB-001", idempotency_key=key,
        effects=[dict(seat_id=seat, class_id=contract.class_id, target_seat_id=seat, actor_seat_id=seat,
                      mechanism="self", amount=Decimal(cents) / 100, type=kind, description="Job",
                      **{"account_type": "checking", **extra}) for kind, cents, extra in effects])
    return rows


def accept(posting, seat_id, *, from_savings=False):
    contract = job_contract(posting, seat_id)
    with command(contract.correlation_id):
        record_job_row(contract)
        key, legs = f"job-deposit:{contract.id}", ()
        if from_savings:
            identity = f"{contract.class_id}:FEAT-JOB-001:{key}:funding"
            funding = {"correlation_id": "corr_funding_" + hashlib.sha256(identity.encode()).hexdigest()[:32]}
            legs = (("Withdrawal", -150, {**funding, "account_type": "savings"}), ("Deposit", 150, funding))
        if posting.deposit_cents:
            post(contract, key, *legs, ("job_deposit", -posting.deposit_cents, {}))
    return contract


def act(contract, number, kind, actor, *, body=None, amount=None, payout=None, returned=None):
    with command(contract.correlation_id):
        text = {"body": body, "text_nonce": secrets.token_bytes(32)} if body else {}
        event = record_job_row(job_event(contract, number, kind, actor, amount_cents=amount, **text))
        if payout:
            post(contract, f"job-payout:{contract.id}", ("job_payout", payout, {}))
        if returned:
            deposit = next(row for row in get_contract_effects(contract.class_id, [contract])
                           if row.type == "job_deposit")
            post(contract, f"job-return:{contract.id}:{deposit.id}",
                 ("job_deposit_return", returned, {"original_transaction_id": deposit.id}))
    return event


def history(room):
    """A completed contract, an open one in a released family, and an unused posting."""
    student, other, teacher = room.students[0].seat.id, room.students[1].seat.id, room.teacher_seat.id
    with command():
        posting = record_job_row(job_posting(room.class_id))
    with command():
        spare = record_job_row(job_posting(room.class_id, title="Gardener"))
    done = accept(posting, student, from_savings=True)
    act(done, 1, "SUBMITTED", student, body="First try")
    act(done, 2, "RETURNED", teacher, body="Again please")
    act(done, 3, "SUBMITTED", student, body="Second try")
    act(done, 4, "ACCEPTED", teacher, amount=900, payout=900, returned=200)
    still_open = accept(posting, other)
    release = job_release(posting, teacher)
    with command(release.correlation_id):
        record_job_row(release)
    return SimpleNamespace(room=room, class_id=room.class_id, posting=posting.policy_uuid, spare=spare.policy_uuid,
                           done=done.id, open=still_open.id, student=student, other=other, teacher=teacher)


@pytest.fixture
def jobs(app):
    return history(initialize("chemistry_p1", app))


# --- the two checks -----------------------------------------------------------------

def nightly(class_id):
    outcome = verify_scope_records(f"class:{class_id}")
    return outcome.state, outcome.failure_type


def before_command(class_id, contract_id, **budget):
    """What a command asks after its locks, from current rows."""
    db.session.expire_all()
    contract = db.session.get(JobContract, contract_id)
    evidence = check_contract_evidence(class_id, ContractRecords(
        contract=contract,
        events=JobContractEvent.query.filter_by(class_id=class_id, contract_id=contract_id).all(),
        posting=JobPosting.query.filter_by(class_id=class_id, policy_uuid=contract.policy_uuid).one_or_none(),
        release=JobPostingRelease.query.filter_by(
            class_id=class_id, posting_family_id=contract.posting_family_id).one_or_none(),
        effects=get_contract_effects(class_id, [contract])), **budget)
    return evidence.status, evidence.reason


def tamper(*statements, **params):
    """Write as a database user who bypasses every trigger and foreign key."""
    assert "test" in db.engine.url.database
    db.session.rollback()
    with db.engine.begin() as connection:
        connection.execute(sa.text("SET LOCAL session_replication_role = replica"))
        for statement in statements:
            assert connection.execute(sa.text(statement), params).rowcount, statement


def test_lawful_history_is_complete(app, jobs):
    other = history(initialize("ap_csp_p3", app))
    for world in (jobs, other):
        assert before_command(world.class_id, world.done) == ("COMPLETE", None)
        assert before_command(world.class_id, world.open) == ("COMPLETE", None)
        assert nightly(world.class_id) == ("VERIFIED", None)

    db.session.execute(sa.text("UPDATE job_postings SET availability_state = 'RETIRED'"))
    db.session.commit()
    assert nightly(jobs.class_id) == ("VERIFIED", None)


@pytest.mark.parametrize("statements,reason", [
    # An altered record.
    (["UPDATE job_contract_events SET body = (SELECT body FROM job_contract_events WHERE contract_id = :done AND"
      " event_number = 1) WHERE contract_id = :done AND event_number = 3"], "ROW_MISMATCH"),
    (["UPDATE job_contract_events SET text_nonce = decode(repeat('00', 32), 'hex')"
      " WHERE contract_id = :done AND event_number = 1"], "ROW_MISMATCH"),
    (["UPDATE job_contract_events SET amount_cents = 1000 WHERE contract_id = :done AND event_number = 4"],
     "ROW_MISMATCH"),
    (["UPDATE job_contract_events SET occurred_at = occurred_at + interval '1 minute'"
      " WHERE contract_id = :done AND event_number = 1"], "ROW_MISMATCH"),
    (["UPDATE job_contracts SET policy_uuid = :spare WHERE id = :done"], "ROW_MISMATCH"),
    (["UPDATE job_contracts SET seat_id = :other, cycle_start = cycle_start + 7 WHERE id = :done"], "ROW_MISMATCH"),
    (["UPDATE job_postings SET payout_cents = 5000 WHERE policy_uuid = :posting"], "ROW_MISMATCH"),
    (["UPDATE job_postings SET title = 'Changed' WHERE policy_uuid = :posting"], "ROW_MISMATCH"),
    (["UPDATE job_posting_releases SET released_at = released_at + interval '1 day' WHERE class_id = :c"],
     "ROW_MISMATCH"),
    # Inserted, deleted and reordered records.
    (["INSERT INTO job_contract_events (class_id, contract_id, event_number, event_type, actor_seat_id, occurred_at,"
      " correlation_id, idempotency_key, lineage_event_id, lineage_token, lineage_version)"
      " SELECT class_id, contract_id, 5, 'RELEASE_REQUESTED', actor_seat_id, occurred_at, correlation_id, 'forged',"
      " lineage_event_id, lineage_token, lineage_version FROM job_contract_events"
      " WHERE contract_id = :done AND event_number = 1"], "UNSIGNED_ROW"),
    (["DELETE FROM job_contract_events WHERE contract_id = :done AND event_number = 2"], None),
    (["DELETE FROM job_contract_events WHERE contract_id = :done AND event_number = 4"], None),
    (["UPDATE job_contract_events SET event_number = 9 WHERE contract_id = :done AND event_number = 1",
      "UPDATE job_contract_events SET event_number = 1 WHERE contract_id = :done AND event_number = 3",
      "UPDATE job_contract_events SET event_number = 3 WHERE contract_id = :done AND event_number = 9"],
     "ROW_MISMATCH"),
    (["DELETE FROM job_posting_releases WHERE class_id = :c"], "UNEXPLAINED_DELETION"),
    (["DELETE FROM job_postings WHERE policy_uuid = :posting"], "UNEXPLAINED_DELETION"),
    # Money.
    (["UPDATE ledger_transaction SET original_transaction_id = id WHERE class_id = :c AND type = 'job_deposit_return'"],
     "RETURN_MISMATCH"),
    (["UPDATE ledger_transaction SET seat_id = :other WHERE class_id = :c AND type = 'job_payout'"],
     "LEDGER_SCOPE_MISMATCH"),
    (["UPDATE ledger_transaction SET seat_id = :other WHERE class_id = :c AND type = 'Withdrawal'"],
     "LEDGER_SCOPE_MISMATCH"),
    (["UPDATE ledger_transaction SET seat_id = :other WHERE class_id = :c AND type = 'Deposit'"],
     "LEDGER_SCOPE_MISMATCH"),
    (["UPDATE ledger_transaction SET amount_cents = 5000 WHERE class_id = :c AND type = 'job_payout'"], "ROW_MISMATCH"),
    (["DELETE FROM ledger_transaction WHERE class_id = :c AND type = 'job_deposit_return'"], "RECORD_SET_MISMATCH"),
    (["DELETE FROM ledger_transaction WHERE class_id = :c AND type = 'Withdrawal'"], "RECORD_SET_MISMATCH"),
], ids=["text", "nonce", "amount", "time", "policy", "seat", "posting-terms", "posting-text", "release-time",
        "inserted-event", "deleted-middle-event", "deleted-final-event", "reordered-events", "deleted-release",
        "deleted-posting", "return-link", "ledger-seat", "savings-leg-seat", "checking-leg-seat",
        "ledger-amount", "deleted-return", "deleted-funding"])
def test_tampering_is_seen_by_the_command_and_the_nightly_check(app, jobs, statements, reason):
    other = history(initialize("ap_csp_p3", app))
    tamper(*statements, c=jobs.class_id, **{n: getattr(jobs, n) for n in ("done", "spare", "posting", "other")})

    command_result, nightly_result = before_command(jobs.class_id, jobs.done), nightly(jobs.class_id)
    assert command_result[0] == nightly_result[0] == "INVALID"
    # A missing event is named differently by the two checks: only the nightly one looks for its row.
    assert (command_result[1], nightly_result[1]) == (
        (reason, reason) if reason else ("RECORD_SET_MISMATCH", "UNEXPLAINED_DELETION"))
    assert nightly(other.class_id) == ("VERIFIED", None)
    assert before_command(other.class_id, other.done) == ("COMPLETE", None)


def test_unreadable_text_is_invalid_not_a_failed_check(jobs):
    tamper("UPDATE job_contract_events SET body = 'x'::bytea WHERE contract_id = :c AND event_number = 1", c=jobs.done)
    assert nightly(jobs.class_id) == ("INVALID", "TEXT_UNREADABLE")
    with pytest.raises(InvalidToken):
        before_command(jobs.class_id, jobs.done)


# A signed command can still break the money rule. Its signatures are valid; its provenance is not.
@pytest.mark.parametrize("kind,key,cents,extra,reason", [
    ("job_deposit_return", "job-return:{c}:{d}", 201, {}, "RETURN_MISMATCH"),
    ("job_deposit_return", "job-return:{c}:0", 200, {}, "RETURN_MISMATCH"),
    ("job_deposit_return", "job-return:{c}:{d}", 200, {"account_type": "savings"}, "LEDGER_ACCOUNT_MISMATCH"),
    ("job_payout", "job-payout:{c}", 1000, {}, "PAYOUT_MISMATCH"),
    ("job_deposit", "job-deposit:{c}:again", -200, {}, "DEPOSIT_MISMATCH"),
], ids=["over-amount", "wrong-key", "wrong-account", "payout-without-acceptance", "second-deposit"])
def test_unlawful_money_is_refused(jobs, kind, key, cents, extra, reason):
    contract = db.session.get(JobContract, jobs.open)
    deposit = get_contract_effects(jobs.class_id, [contract])[0]
    if kind == "job_deposit_return":
        extra = {**extra, "original_transaction_id": deposit.id}
    with command(contract.correlation_id):
        post(contract, key.format(c=contract.id, d=deposit.id), (kind, cents, extra))
    assert before_command(jobs.class_id, jobs.open) == ("INVALID", reason)
    assert nightly(jobs.class_id) == ("INVALID", reason)


@pytest.mark.parametrize("savings", ["job_deposit", "job_payout", "job_deposit_return", "all three"])
def test_INV_LED_017__every_jobs_effect_is_against_checking(app, savings):
    """Lawful but for the account. A savings deposit and a savings return agree, and are still refused."""
    room = initialize("chemistry_p1", app)
    student, teacher = room.students[0].seat.id, room.teacher_seat.id

    def effect(kind, cents, **extra):
        account = "savings" if savings in (kind, "all three") else "checking"
        return kind, cents, {**extra, "account_type": account}

    with command():
        posting = record_job_row(job_posting(room.class_id))
    contract = job_contract(posting, student)
    with command(contract.correlation_id):
        record_job_row(contract)
        deposit, = post(contract, f"job-deposit:{contract.id}", effect("job_deposit", -posting.deposit_cents))
    act(contract, 1, "SUBMITTED", student, body="Done")
    with command(contract.correlation_id):
        record_job_row(job_event(contract, 2, "ACCEPTED", teacher, amount_cents=posting.payout_cents))
        post(contract, f"job-payout:{contract.id}", effect("job_payout", posting.payout_cents))
        post(contract, f"job-return:{contract.id}:{deposit.id}", effect(
            "job_deposit_return", posting.deposit_cents, original_transaction_id=deposit.id))
    assert before_command(room.class_id, contract.id) == ("INVALID", "LEDGER_ACCOUNT_MISMATCH")
    assert nightly(room.class_id) == ("INVALID", "LEDGER_ACCOUNT_MISMATCH")


def test_a_free_posting_has_no_deposit(app):
    room = initialize("chemistry_p1", app)
    with command():
        posting = record_job_row(job_posting(room.class_id, deposit_cents=0))
    contract = accept(posting, room.students[0].seat.id)
    assert before_command(room.class_id, contract.id) == ("COMPLETE", None)
    with command(contract.correlation_id):
        post(contract, f"job-deposit:{contract.id}", ("job_deposit", -200, {}))
    assert before_command(room.class_id, contract.id) == ("INVALID", "DEPOSIT_MISMATCH")


def test_records_of_another_contract_are_not_evidence(jobs):
    db.session.expire_all()
    done, still_open = (db.session.get(JobContract, key) for key in (jobs.done, jobs.open))
    spare = db.session.get(JobPosting, jobs.spare)
    release = JobPostingRelease.query.filter_by(class_id=jobs.class_id).one()
    effects = get_contract_effects(jobs.class_id, [still_open])
    given = dict(contract=still_open, events=[], posting=spare, release=release, effects=effects)
    assert check_contract_evidence(jobs.class_id, ContractRecords(**given)).reason == "RECORD_BINDING_MISMATCH"
    given["posting"] = db.session.get(JobPosting, jobs.posting)
    assert check_contract_evidence(jobs.class_id, ContractRecords(**given)).status == "COMPLETE"
    given["events"] = JobContractEvent.query.filter_by(contract_id=done.id, class_id=jobs.class_id).all()
    assert check_contract_evidence(jobs.class_id, ContractRecords(**given)).status == "INVALID"


def test_the_scheduled_job_checks_jobs_records(app, jobs, monkeypatch):
    """The chain alone still verifies, so only the composed check can report this deletion."""
    from app import scheduled_tasks
    tamper("DELETE FROM job_postings WHERE policy_uuid = :p", p=jobs.spare)
    assert verifier.verify_scope_execution(f"class:{jobs.class_id}").state == "VERIFIED"
    runs = []
    monkeypatch.setattr(verifier, "record_verification_run", lambda run: runs.append(run) or True)
    scheduled_tasks.run_audit_invariant_check_job()
    assert [run.invalid for run in runs] == [1]


# --- the chain -------------------------------------------------------------------------

def test_a_break_anywhere_in_the_class_chain_stops_a_command(jobs):
    tamper("UPDATE audit_events SET payload_digest = repeat('0', 64) WHERE class_id = :c AND table_name = 'job_postings'"
           " AND row_pk = :p", c=jobs.class_id, p=jobs.spare)
    assert before_command(jobs.class_id, jobs.done) == ("INVALID", "ENVELOPE_HMAC_MISMATCH")
    assert nightly(jobs.class_id) == ("INVALID", "BAD_HMAC")


def test_a_chain_over_budget_stops_a_command(jobs):
    assert before_command(jobs.class_id, jobs.done, max_chain_events=3) == ("UNAVAILABLE", "EVIDENCE_LIMIT_EXCEEDED")


def _post_from_another_connection(app, class_id):
    """Commit a lawful posting while a check is between its reads."""
    failures = []

    def work():
        with app.app_context():
            try:
                with command():
                    record_job_row(job_posting(class_id))
            except Exception as error:  # reported by the caller: a thread cannot fail the test
                failures.append(error)
            finally:
                db.session.remove()

    thread = Thread(target=work)
    thread.start()
    thread.join()
    assert not failures


@pytest.mark.parametrize("changes,expected", [
    (1, ("VERIFIED", None)), (2, ("DEGRADED", "EVIDENCE_CHANGED_DURING_READ"))])
def test_a_lawful_change_during_the_nightly_check_is_never_invalid(app, jobs, monkeypatch, changes, expected):
    index, remaining = job_evidence._SignedEvents, [None] * changes

    def signed_then_changed(events):
        signed = index(events)
        if remaining:
            remaining.pop()
            _post_from_another_connection(app, jobs.class_id)
        return signed

    monkeypatch.setattr(job_evidence, "_SignedEvents", signed_then_changed)
    assert nightly(jobs.class_id) == expected
    assert not remaining


def test_a_whole_contract_deleted_with_its_audit_seat_rewritten_is_found_nightly(jobs):
    tamper(
        "DELETE FROM job_contract_events WHERE contract_id = :done",
        "DELETE FROM job_contracts WHERE id = :done",
        "DELETE FROM ledger_transaction WHERE seat_id = :seat",
        "UPDATE audit_events SET seat_id = :other WHERE table_name = 'job_contracts' AND row_pk = CAST(:done AS text)",
        done=jobs.done, seat=jobs.student, other=jobs.other)
    assert nightly(jobs.class_id) == ("INVALID", "UNEXPLAINED_DELETION")
    # The documented limit: a command on another contract cannot see it.
    assert before_command(jobs.class_id, jobs.open) == ("COMPLETE", None)


def test_removing_the_newest_records_and_rewriting_the_head_is_a_known_limit(jobs):
    """DOM-OPS-002 §6.2D Limits. If this starts to fail, detection improved: change the document."""
    tamper(
        "DELETE FROM job_posting_releases",
        "DELETE FROM audit_events WHERE class_id = :c AND table_name = 'job_posting_releases'",
        "UPDATE chain_heads SET latest_sequence = e.sequence_number, event_count = e.sequence_number,"
        " latest_hash = e.event_hash FROM (SELECT sequence_number, event_hash FROM audit_events"
        " WHERE class_id = :c ORDER BY sequence_number DESC LIMIT 1) e WHERE chain_scope = 'class:' || :c",
        c=jobs.class_id)
    assert nightly(jobs.class_id) == ("VERIFIED", None)


# --- destruction evidence must be true -------------------------------------------------------

@pytest.mark.parametrize("table", ["job_contracts", "classes"])
def test_evidence_for_a_surviving_row_is_reported(jobs, table):
    with command():
        emit_audit_event(table, jobs.done if table == "job_contracts" else jobs.class_id, "DELETE", {},
                         class_id=jobs.class_id)
    assert before_command(jobs.class_id, jobs.done) == ("INVALID", "DESTROYED_ROW_EXISTS")
    assert nightly(jobs.class_id) == ("INVALID", "DESTROYED_ROW_EXISTS")


def test_a_command_cannot_commit_evidence_for_a_row_it_kept(jobs):
    with pytest.raises(InvariantViolation):
        with command(), signed_seat_destruction(jobs.class_id, jobs.student):
            pass  # the Seat is not deleted
    db.session.rollback()
    with pytest.raises(InvariantViolation):
        teacher_destruction._confirm_class_destroyed(jobs.class_id)


def test_seat_helper_cascades_owned_ledger_without_rewriting_it(jobs):
    from app.models import Seat, Transaction
    from app.services.classroom_setup import delete_seat_with_profile

    seat = db.session.get(Seat, jobs.student)
    owned = Transaction.query.filter_by(class_id=jobs.class_id, seat_id=seat.id).all()
    assert owned
    owned_ids = [row.id for row in owned]
    other_ids = [row.id for row in Transaction.query.filter_by(
        class_id=jobs.class_id, seat_id=jobs.other).all()]
    assert other_ids
    with command(), signed_seat_destruction(jobs.class_id, seat.id):
        delete_seat_with_profile(seat)
    db.session.expire_all()
    assert db.session.get(Seat, jobs.student) is None
    assert not Transaction.query.filter(Transaction.id.in_(owned_ids)).count()
    assert Transaction.query.filter(Transaction.id.in_(other_ids)).count() == len(other_ids)
    assert nightly(jobs.class_id) == ("VERIFIED", None)


def test_seat_deletion_refuses_to_cascade_another_seats_ledger(jobs):
    from app.models import Seat, Transaction
    from app.services.classroom_setup import delete_seat_with_profile

    other = Transaction.query.filter_by(class_id=jobs.class_id, seat_id=jobs.other).first()
    assert other is not None
    other_id = other.id
    # Simulate a corrupted participation reference without changing ownership.
    tamper("UPDATE ledger_transaction SET actor_seat_id = :seat WHERE id = :id",
           seat=jobs.student, id=other_id)
    with pytest.raises(ValueError, match="another Seat's Ledger history"):
        with command(), signed_seat_destruction(jobs.class_id, jobs.student):
            delete_seat_with_profile(db.session.get(Seat, jobs.student))
    db.session.rollback()
    assert db.session.get(Seat, jobs.student) is not None
    assert db.session.get(Transaction, other_id) is not None
    assert not AuditEvent.query.filter_by(
        chain_scope=f"class:{jobs.class_id}", operation="DELETE", table_name="job_contracts",
        row_pk=str(jobs.done)).count()


# --- what is signed --------------------------------------------------------------------------------

def unsigned_columns(table, registry):
    """Columns of a Jobs table that no signature covers and no rule exempts."""
    exempt = LINEAGE | ({"availability_state"} if table == "job_postings" else set())
    return {column.name for column in db.metadata.tables[table].columns} - exempt - set(registry[table])


def test_every_jobs_column_is_signed(app):
    for table in job_evidence.JOB_TABLES:
        assert unsigned_columns(table, verifier.PROTECTED_FIELDS_BY_TABLE) == set()


def test_the_column_check_detects_an_unsigned_column(app):
    registry = {**verifier.PROTECTED_FIELDS_BY_TABLE}
    registry["job_contract_events"] = [f for f in registry["job_contract_events"] if f != "text_nonce"]
    registry["job_postings"] = [f for f in registry["job_postings"] if f != "text_nonce"]
    assert unsigned_columns("job_contract_events", registry) == {"text_nonce"}
    assert unsigned_columns("job_postings", registry) == {"text_nonce"}


def test_rows_are_audited_under_their_table_key(jobs):
    release = JobPostingRelease.query.filter_by(class_id=jobs.class_id).one()
    for table, key in (("job_postings", jobs.posting), ("job_posting_releases", release.posting_family_id),
                       ("job_contracts", str(jobs.done))):
        assert AuditEvent.query.filter_by(
            class_id=jobs.class_id, table_name=table, row_pk=key, operation="INSERT").count() == 1
    proof = verifier.verified_creation_evidences(
        [("job_postings", db.session.get(JobPosting, jobs.posting)), ("job_posting_releases", release)], jobs.class_id)
    assert proof.chain_status == "COMPLETE" and [e.row_pk for e in proof.evidence] == [
        jobs.posting, release.posting_family_id]
