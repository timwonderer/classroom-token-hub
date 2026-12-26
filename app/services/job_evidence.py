"""Jobs completeness evidence and lawful destruction evidence (DOM-OPS-002 §2.6, §6.2D).

§6.2 proves a row it is given, so it cannot see a row that was deleted. These
queries compare signed events with rows in both directions. They read only, and
their reasons never carry an identifier or text.
"""
from __future__ import annotations

import logging
from collections import defaultdict
from dataclasses import dataclass

import sqlalchemy as sa
from cryptography.fernet import InvalidToken
from sqlalchemy.exc import SQLAlchemyError

from app.extensions import db
from app.feats.base import InvariantViolation
from app.models import (
    AuditEvent, ClassEconomy, JobContract, JobContractEvent, JobPosting, JobPostingRelease, Transaction,
)
from app.services.audit_service import audited_row_key, emit_audit_event
from app.utils import audit_verifier as verifier

logger = logging.getLogger(__name__)

POSTINGS, CONTRACTS, EVENTS, RELEASES, LEDGER, CLASSES = (
    "job_postings", "job_contracts", "job_contract_events", "job_posting_releases", "ledger_transaction", "classes")
JOB_TABLES = (POSTINGS, CONTRACTS, EVENTS, RELEASES)


@dataclass(frozen=True)
class JobEvidence:
    """``COMPLETE``, ``INVALID`` or ``UNAVAILABLE``. Only ``COMPLETE`` grants authority."""
    status: str
    reason: str | None = None


class _SignedEvents:
    """Authenticated chain events, indexed by the row each one names."""

    def __init__(self, events):
        self.created = defaultdict(list)
        self.destroyed = set()
        self.by_correlation = defaultdict(set)
        for event in events:
            key = (event.table_name, event.row_pk)
            if event.operation == "INSERT":
                self.created[key].append(event)
                self.by_correlation[event.correlation_id].add(key)
            elif event.operation == "DELETE":
                self.destroyed.add(key)


def _deposit_key(contract):
    return f"job-deposit:{contract.id}"


def get_contract_effects(class_id, contracts) -> list[Transaction]:
    """Every Ledger row the commands of these contracts recorded.

    A deposit's savings-to-checking legs carry their own correlation and share its
    command key, so the contract's correlation alone would miss them.
    """
    return db.session.query(Transaction).filter(Transaction.class_id == class_id, sa.or_(
        Transaction.correlation_id.in_([contract.correlation_id for contract in contracts]),
        Transaction.idempotency_key.in_([_deposit_key(contract) for contract in contracts]),
    )).populate_existing().all()


def _key(row):
    return row.__tablename__, audited_row_key(row)


def _row_failure(class_id, signed, row):
    created = signed.created.get(_key(row), ())
    if len(created) != 1:
        return "DUPLICATE_CREATION" if created else "UNSIGNED_ROW"
    if verifier._row_creation_evidence(row.__tablename__, row, class_id, created[0]) is None:
        return "ROW_MISMATCH"
    return None


def _money_failure(contract, events, posting, effects):
    """DOM-JOB-001 §XII.4, on Ledger rows whose own signatures already verified."""
    by_type = defaultdict(list)
    for effect in effects:
        by_type[effect.type].append(effect)
    deposits, payouts, returns = (by_type[name] for name in ("job_deposit", "job_payout", "job_deposit_return"))

    # Balances are read by seat_id, which the Ledger signature does not cover.
    if any((row.class_id, row.seat_id, row.target_seat_id) != (contract.class_id, contract.seat_id, contract.seat_id)
           for row in (*deposits, *payouts, *returns)):
        return "LEDGER_SCOPE_MISMATCH"
    if ([(row.idempotency_key, row.amount_cents) for row in deposits]
            != ([(_deposit_key(contract), -posting.deposit_cents)] if posting.deposit_cents else [])):
        return "DEPOSIT_MISMATCH"
    if ([(row.idempotency_key, row.amount_cents) for row in payouts]
            != [(f"job-payout:{contract.id}", e.amount_cents) for e in events if e.event_type == "ACCEPTED"]):
        return "PAYOUT_MISMATCH"
    if returns:
        if len(returns) != 1 or not deposits:
            return "RETURN_MISMATCH"
        deposit, returned = deposits[0], returns[0]
        if (returned.idempotency_key != f"job-return:{contract.id}:{deposit.id}"
                or returned.original_transaction_id != deposit.id
                or returned.account_type != deposit.account_type
                or not 0 < returned.amount_cents <= -deposit.amount_cents):
            return "RETURN_MISMATCH"
    return None


def _contract_failure(class_id, signed, contract, events, posting, release, effects):
    """The one-contract conditions of §6.2D, given authenticated events."""
    if (CONTRACTS, str(contract.id)) in signed.destroyed or (CLASSES, class_id) in signed.destroyed:
        return "DESTROYED_ROW_EXISTS"
    family = contract.posting_family_id
    if posting is None or (release is None and (RELEASES, family) in signed.created):
        return "UNEXPLAINED_DELETION"
    own = (contract, *events, *effects)
    for row in (*own, posting, *((release,) if release is not None else ())):
        failure = _row_failure(class_id, signed, row)
        if failure:
            return failure
    if ((posting.policy_uuid, posting.posting_family_id) != (contract.policy_uuid, family)
            or (release is not None and release.posting_family_id != family)
            or any(event.contract_id != contract.id for event in events)):
        return "RECORD_BINDING_MISMATCH"
    recorded = {key for key in signed.by_correlation[contract.correlation_id] if key[0] in (CONTRACTS, EVENTS, LEDGER)}
    if recorded != {_key(row) for row in own}:
        return "RECORD_SET_MISMATCH"
    ordered = sorted(events, key=lambda event: event.event_number)
    positions = [signed.created[_key(event)][0].sequence_number for event in ordered]
    if [event.event_number for event in ordered] != list(range(1, len(ordered) + 1)) or positions != sorted(positions):
        return "EVENT_ORDER_MISMATCH"
    return _money_failure(contract, events, posting, effects)


def verify_contract_evidence(
    class_id, *, contract, events, posting, release, effects,
    max_chain_events=verifier.CREATION_PROOF_MAX_CHAIN_EVENTS,
) -> JobEvidence:
    """Check one contract before a command changes or settles it (DOM-JOB-001 §XII.2).

    The FEAT supplies current rows, read after its locks: every event of the
    contract, the exact posting version (``None`` if it is missing), the family's
    release decision or ``None``, and the rows of ``get_contract_effects``. The whole
    class chain is walked in this call.
    """
    with db.session.no_autoflush:
        named = {_key(row) for row in (contract, *events, *effects, *(r for r in (posting, release) if r is not None))}
        named |= {(RELEASES, contract.posting_family_id), (CLASSES, class_id)}
        try:
            signed, denied = verifier.authenticate_class_chain(
                class_id, max_chain_events,
                lambda item: item.correlation_id == contract.correlation_id or (item.table_name, item.row_pk) in named,
            )
        except SQLAlchemyError:
            logger.exception("Contract-evidence read failed for class scope")
            return JobEvidence("UNAVAILABLE", "AUDIT_INFRASTRUCTURE_UNAVAILABLE")
        if denied:
            return JobEvidence(*denied)
        failure = _contract_failure(class_id, _SignedEvents(signed), contract, events, posting, release, effects)
    return JobEvidence("INVALID", failure) if failure else JobEvidence("COMPLETE")


def _class_failure(class_id, scope):
    columns = [getattr(AuditEvent, name) for name in verifier._CHAIN_WALK_COLUMNS]
    in_scope = AuditEvent.chain_scope == scope
    contract_correlations = sa.select(AuditEvent.correlation_id).where(in_scope, AuditEvent.table_name == CONTRACTS)
    signed = _SignedEvents(db.session.execute(sa.select(*columns).where(in_scope, sa.or_(
        AuditEvent.table_name.in_((*JOB_TABLES, CLASSES)),
        sa.and_(AuditEvent.table_name == LEDGER, AuditEvent.correlation_id.in_(contract_correlations)),
    ))))

    postings, contracts, events, releases = (
        db.session.query(model).filter_by(class_id=class_id).all()
        for model in (JobPosting, JobContract, JobContractEvent, JobPostingRelease))
    live = {_key(row) for row in (*postings, *contracts, *events, *releases)}
    class_exists = db.session.query(ClassEconomy.class_id).filter_by(class_id=class_id).scalar() is not None
    if (CLASSES, class_id) in signed.destroyed:
        return "DESTROYED_ROW_EXISTS" if class_exists or live else None

    # A destroyed contract also explains its events, found by their shared correlation.
    explained = {key for owner in signed.destroyed if owner[0] == CONTRACTS
                 for creation in signed.created.get(owner, ())
                 for key in signed.by_correlation[creation.correlation_id] if key[0] in (CONTRACTS, EVENTS)}
    if any(key[0] in JOB_TABLES and key not in live and key not in explained for key in signed.created):
        return "UNEXPLAINED_DELETION"
    if live & (signed.destroyed | explained):
        return "DESTROYED_ROW_EXISTS"

    for row in (*postings, *releases, *events):
        failure = _row_failure(class_id, signed, row)
        if failure:
            return failure
    events_of, effects_of = defaultdict(list), defaultdict(list)
    for event in events:
        events_of[event.contract_id].append(event)
    contract_by = {key: contract.id for contract in contracts
                   for key in (contract.correlation_id, _deposit_key(contract))}
    for effect in get_contract_effects(class_id, contracts):
        effects_of[contract_by.get(effect.correlation_id) or contract_by[effect.idempotency_key]].append(effect)
    posting_of = {posting.policy_uuid: posting for posting in postings}
    release_of = {release.posting_family_id: release for release in releases}
    for contract in contracts:
        failure = _contract_failure(
            class_id, signed, contract, events_of[contract.id], posting_of.get(contract.policy_uuid),
            release_of.get(contract.posting_family_id), effects_of[contract.id])
        if failure:
            return failure
    return None


def verify_class_job_evidence(class_id, chain) -> JobEvidence:
    """Check every Jobs record of one class, after ``chain`` verified completely (§6.3).

    ``chain`` is the ``VERIFIED`` result of ``verify_chain`` in the same execution.
    """
    scope = f"class:{class_id}"
    try:
        try:
            failure = _class_failure(class_id, scope)
        except InvalidToken:
            # Fernet authenticates: stored text that will not decrypt is not the text that was signed.
            failure = "TEXT_UNREADABLE"
        head = verifier._historical_head_snapshot(scope)
    except SQLAlchemyError:
        logger.exception("Class Jobs evidence read failed")
        return JobEvidence("UNAVAILABLE", "AUDIT_INFRASTRUCTURE_UNAVAILABLE")
    if head != (chain.event_count, chain.event_count, chain.last_good_hash):
        return JobEvidence("UNAVAILABLE", "EVIDENCE_CHANGED_DURING_READ")
    return JobEvidence("INVALID", failure) if failure else JobEvidence("COMPLETE")


# --- Lawful destruction (§2.6). The caller holds the Seat or class lock and owns the FEAT. ---

def record_seat_destruction(seat) -> list[int]:
    """Sign the destruction of each contract the Seat holds. Call before deleting anything."""
    contract_ids = list(db.session.scalars(
        sa.select(JobContract.id).filter_by(seat_id=seat.id, class_id=seat.class_id).order_by(JobContract.id)))
    for contract_id in contract_ids:
        emit_audit_event(CONTRACTS, contract_id, "DELETE", {}, class_id=seat.class_id)
    return contract_ids


def confirm_seat_destruction(contract_ids) -> None:
    """Refuse to commit evidence for a contract that still exists. Call after deleting the Seat."""
    if not contract_ids:
        return
    db.session.flush()
    if db.session.query(JobContract.id).filter(JobContract.id.in_(contract_ids)).first():
        raise InvariantViolation("Destroyed job contracts still exist")


def record_class_destruction(class_id) -> None:
    """Sign the destruction of a class and all its Jobs records. Call before deleting anything."""
    emit_audit_event(CLASSES, class_id, "DELETE", {}, class_id=class_id)


def confirm_class_destruction(class_id) -> None:
    """Refuse to commit evidence for a class that still exists. Call after deleting it."""
    if db.session.query(ClassEconomy.class_id).filter_by(class_id=class_id).first():
        raise InvariantViolation("Destroyed class still exists")
