"""Jobs completeness evidence (DOM-OPS-002 §6.2D).

§6.2 proves a row it is given, so it cannot see a row that was deleted. These
queries compare signed events with rows in both directions. Operations reads only
its own events: the FEAT supplies the rows and composes the money rule Jobs owns
(INV-ARC-021 §V.2). Nothing is written, and a reason never carries an identifier or text.
"""
from __future__ import annotations

import logging
from collections import defaultdict
from dataclasses import dataclass

import sqlalchemy as sa
from cryptography.fernet import InvalidToken
from sqlalchemy.exc import SQLAlchemyError

from app.extensions import db
from app.models import AuditEvent
from app.services.audit_service import audited_row_key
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


@dataclass(frozen=True)
class ContractRecords:
    """One contract's current rows, read by the FEAT: every event, the exact posting
    version (``None`` if it is missing), the family's release decision or ``None``,
    and every Ledger row its commands recorded."""
    contract: object
    events: list
    posting: object | None
    release: object | None
    effects: list


@dataclass(frozen=True)
class ClassRecords:
    """Every current Jobs row of one class, read by the FEAT."""
    class_exists: bool
    contracts: list[ContractRecords]
    postings: list
    events: list
    releases: list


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


def _key(row):
    return row.__tablename__, audited_row_key(row)


def _row_failure(class_id, signed, row):
    created = signed.created.get(_key(row), ())
    if len(created) != 1:
        return "DUPLICATE_CREATION" if created else "UNSIGNED_ROW"
    if verifier._row_creation_evidence(row.__tablename__, row, class_id, created[0]) is None:
        return "ROW_MISMATCH"
    return None


def _contract_failure(class_id, signed, records):
    """The one-contract conditions of §6.2D, given authenticated events."""
    contract, events, posting, release, effects = (
        records.contract, records.events, records.posting, records.release, records.effects)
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
    return None


def verify_contract_evidence(
    class_id, records, *, max_chain_events=verifier.CREATION_PROOF_MAX_CHAIN_EVENTS,
) -> JobEvidence:
    """Compare one contract's rows, read after the FEAT's locks, with the class chain walked in this call."""
    contract = records.contract
    with db.session.no_autoflush:
        named = {_key(row) for row in (contract, *records.events, *records.effects,
                                       *(r for r in (records.posting, records.release) if r is not None))}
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
        failure = _contract_failure(class_id, _SignedEvents(signed), records)
    return JobEvidence("INVALID", failure) if failure else JobEvidence("COMPLETE")


def class_records_failure(class_id, records) -> str | None:
    """The one-class conditions of §6.2D that Operations decides. Call inside ``verify_against_chain``."""
    scope = f"class:{class_id}"
    contract_correlations = verifier.scope_events(
        scope, AuditEvent.table_name == CONTRACTS, columns=("correlation_id",))
    signed = _SignedEvents(db.session.execute(verifier.scope_events(scope, sa.or_(
        AuditEvent.table_name.in_((*JOB_TABLES, CLASSES)),
        sa.and_(AuditEvent.table_name == LEDGER, AuditEvent.correlation_id.in_(contract_correlations)),
    ))))

    alone = (*records.postings, *records.releases, *records.events)
    live = {_key(row) for row in (*alone, *(item.contract for item in records.contracts))}
    if (CLASSES, class_id) in signed.destroyed:
        return "DESTROYED_ROW_EXISTS" if records.class_exists or live else None

    # A destroyed contract also explains its events, found by their shared correlation.
    explained = {key for owner in signed.destroyed if owner[0] == CONTRACTS
                 for creation in signed.created.get(owner, ())
                 for key in signed.by_correlation[creation.correlation_id] if key[0] in (CONTRACTS, EVENTS)}
    if any(key[0] in JOB_TABLES and key not in live and key not in explained for key in signed.created):
        return "UNEXPLAINED_DELETION"
    if live & (signed.destroyed | explained):
        return "DESTROYED_ROW_EXISTS"

    return next(filter(None, (
        *(_row_failure(class_id, signed, row) for row in alone),
        *(_contract_failure(class_id, signed, item) for item in records.contracts),
    )), None)


def verify_against_chain(class_id, chain, find_failure) -> JobEvidence:
    """Run one class's completeness check, after ``chain`` verified completely (§6.3).

    ``chain`` is the ``VERIFIED`` result of ``verify_chain`` in the same execution. ``find_failure``
    is the FEAT's composed check: it reads the rows and returns a reason or ``None``.
    """
    try:
        try:
            failure = find_failure()
        except InvalidToken:
            # Fernet authenticates: stored text that will not decrypt is not the text that was signed.
            failure = "TEXT_UNREADABLE"
        head = verifier._historical_head_snapshot(f"class:{class_id}")
    except SQLAlchemyError:
        logger.exception("Class Jobs evidence read failed")
        return JobEvidence("UNAVAILABLE", "AUDIT_INFRASTRUCTURE_UNAVAILABLE")
    if head != (chain.event_count, chain.event_count, chain.last_good_hash):
        return JobEvidence("UNAVAILABLE", "EVIDENCE_CHANGED_DURING_READ")
    return JobEvidence("INVALID", failure) if failure else JobEvidence("COMPLETE")
