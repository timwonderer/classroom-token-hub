"""Jobs rows for tests, recorded with the audit lineage the database requires.

These write rows directly because the tests that use them validate the tables
themselves (SPEC-TEST-002) and no Jobs command exists yet. Once one does, a test
of anything above the tables sets up its rows through that command.
"""

from __future__ import annotations

from uuid import uuid4

from app.extensions import db
from app.models import JobContract, JobContractEvent, JobPosting, JobPostingRelease
from app.services.audit_service import emit_audit_event
from tests.helpers import temporal

LINEAGE = {"lineage_event_id", "lineage_token", "lineage_version"}


def record_job_row(row, *, lineage=True):
    """Insert one Jobs row and link its creation event. The caller owns the FEAT and commit."""
    db.session.add(row)
    db.session.flush()
    if lineage:
        key = row.__mapper__.primary_key[0].name
        fields = {c.name: getattr(row, c.name) for c in row.__table__.columns
                  if c.name not in LINEAGE | {"availability_state"}}
        event = emit_audit_event(row.__tablename__, getattr(row, key), "INSERT", fields, class_id=row.class_id)
        row.lineage_event_id = event.id
        row.lineage_token = event.hmac_signature
        row.lineage_version = event.signature_version
        db.session.flush()
    return row


def job_posting(class_id, **overrides):
    """A repeating weekly posting that satisfies every constraint."""
    values = dict(
        class_id=class_id, posting_family_id=str(uuid4()), title="Librarian", expectation="Shelve the books.",
        job_type="PART_TIME", is_repeating=True, deadline_at=None, spots=2, payout_cents=1000, deposit_cents=200,
        release_cutoff_days=2, cooldown_cycles=0, bypass_cwi_warnings=False, availability_state="IN_USE",
        created_at=temporal.now(),
    )
    return JobPosting(**values | overrides)


def job_contract(posting, seat_id, **overrides):
    now = temporal.now()
    correlation = f"job:{uuid4().hex}"
    values = dict(
        class_id=posting.class_id, seat_id=seat_id, posting_family_id=posting.posting_family_id,
        policy_uuid=posting.policy_uuid, cycle_start=temporal.class_date_of(now, posting.class_id),
        accepted_at=now, deadline_at=temporal.shifted(now, hours=48), no_release_acknowledged=False,
        correlation_id=correlation, idempotency_key=correlation,
    )
    return JobContract(**values | overrides)


def job_event(contract, number, event_type, actor_seat_id, **overrides):
    values = dict(
        class_id=contract.class_id, contract_id=contract.id, event_number=number, event_type=event_type,
        actor_seat_id=actor_seat_id, occurred_at=temporal.now(), correlation_id=contract.correlation_id,
        idempotency_key=f"job:{contract.id}:{event_type}:{number}",
    )
    return JobContractEvent(**values | overrides)


def job_release(posting, actor_seat_id, **overrides):
    values = dict(
        posting_family_id=posting.posting_family_id, class_id=posting.class_id, released_at=temporal.now(),
        actor_seat_id=actor_seat_id, correlation_id=f"job-release:{uuid4().hex}",
        idempotency_key=f"job-release:{posting.posting_family_id}",
    )
    return JobPostingRelease(**values | overrides)
