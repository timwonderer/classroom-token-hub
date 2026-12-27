"""Jobs evidence, composed across domains (DOM-JOB-001 §XII; DOM-OPS-002 §2.6, §6.2D, §6.3).

The FEAT layer reads each domain's rows, Operations compares them with the signed
chain, Ledger judges the accounts and Jobs the money (INV-ARC-021 §V.2, §V.6). Services never call this module.
"""

from __future__ import annotations

from collections import defaultdict
from contextlib import contextmanager

import sqlalchemy as sa

from app.extensions import db
from app.feats.base import InvariantViolation
from app.models import ClassEconomy, JobContract, JobContractEvent, JobPosting, JobPostingRelease, Transaction
from app.services.audit_service import emit_audit_event
from app.services.job_evidence import (
    ClassRecords, ContractRecords, JobEvidence, class_records_failure, verify_against_chain, verify_contract_evidence,
)
from app.services.jobs.contract_money import deposit_key, provenance_failure
from app.services.ledger_provenance_query_service import job_account_failure
from app.utils import audit_verifier


def get_contract_effects(class_id, contracts) -> list[Transaction]:
    """Every Ledger row the commands of these contracts recorded.

    A deposit's savings-to-checking legs carry their own correlation and share its
    command key, so the contract's correlation alone would miss them.
    """
    return db.session.query(Transaction).filter(Transaction.class_id == class_id, sa.or_(
        Transaction.correlation_id.in_([contract.correlation_id for contract in contracts]),
        Transaction.idempotency_key.in_([deposit_key(contract) for contract in contracts]),
    )).populate_existing().all()


def _money_failure(records: ContractRecords) -> str | None:
    return job_account_failure(records.effects) or provenance_failure(
        records.contract, records.events, records.posting, records.effects)


def check_contract_evidence(class_id, records: ContractRecords, **budget) -> JobEvidence:
    """Check one contract before a command changes or settles it (DOM-JOB-001 §XII.2).

    The command supplies rows it read after its locks.
    """
    evidence = verify_contract_evidence(class_id, records, **budget)
    if evidence.status != "COMPLETE":
        return evidence
    failure = _money_failure(records)
    return JobEvidence("INVALID", failure) if failure else evidence


def _class_records(class_id) -> ClassRecords:
    postings, contracts, events, releases = (
        db.session.query(model).filter_by(class_id=class_id).all()
        for model in (JobPosting, JobContract, JobContractEvent, JobPostingRelease))
    events_of, effects_of = defaultdict(list), defaultdict(list)
    for event in events:
        events_of[event.contract_id].append(event)
    contract_by = {key: contract.id for contract in contracts
                   for key in (contract.correlation_id, deposit_key(contract))}
    for effect in get_contract_effects(class_id, contracts):
        effects_of[contract_by.get(effect.correlation_id) or contract_by[effect.idempotency_key]].append(effect)
    posting_of = {posting.policy_uuid: posting for posting in postings}
    release_of = {release.posting_family_id: release for release in releases}
    return ClassRecords(
        class_exists=db.session.query(ClassEconomy.class_id).filter_by(class_id=class_id).scalar() is not None,
        contracts=[ContractRecords(
            contract, events_of[contract.id], posting_of.get(contract.policy_uuid),
            release_of.get(contract.posting_family_id), effects_of[contract.id]) for contract in contracts],
        postings=postings, events=events, releases=releases,
    )


def check_class_evidence(class_id, chain) -> JobEvidence:
    """Check every Jobs record of one class, after its complete chain walk (§6.3)."""
    def find_failure():
        records = _class_records(class_id)
        return class_records_failure(class_id, records) or next(
            filter(None, map(_money_failure, records.contracts)), None)

    return verify_against_chain(class_id, chain, find_failure)


def verify_scope_records(work_item):
    """The nightly check of one scope: its chain, then for a class its Jobs records."""
    return audit_verifier.verify_scope_execution(work_item, class_evidence=check_class_evidence)


@contextmanager
def signed_seat_destruction(class_id, seat_id):
    """Sign the destruction of each contract the Seat holds, around the Seat's deletion (§2.6).

    The evidence and the deletion share the FEAT's transaction. A contract that
    survives the deletion refuses the commit.
    """
    from app.utils.student_deletion import lock_seats_for_deletion

    lock_seats_for_deletion([seat_id], class_id=class_id)
    contract_ids = list(db.session.scalars(
        sa.select(JobContract.id).filter_by(seat_id=seat_id, class_id=class_id).order_by(JobContract.id)))
    for contract_id in contract_ids:
        emit_audit_event("job_contracts", contract_id, "DELETE", {}, class_id=class_id)
    yield
    if not contract_ids:
        return
    db.session.flush()
    if db.session.query(JobContract.id).filter(
            JobContract.class_id == class_id, JobContract.id.in_(contract_ids)).first():
        raise InvariantViolation("Destroyed job contracts still exist")
