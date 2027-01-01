"""The one classification of ledger events as income (SPEC-ITR-001 §10.2).

Every figure that reports income maps from :func:`classify`. Only authoritative
provenance is read: the closed ``Transaction.type`` vocabulary, reversal and
recovery linkage, and the PayrollEvent sharing the row's ``correlation_id``.
Never a description.
"""

from __future__ import annotations

from decimal import Decimal

from app.extensions import db
from app.models import Transaction, TransactionStatus
from app.services.payroll.read_service import get_payroll_income_facts

PAYROLL = "payroll"
JOBS = "jobs"
WAGE_CORRECTION = "wage_correction"
PASSIVE = "passive"
TEACHER_INJECTED = "teacher_injected"
COMPENSATION = "compensation"
NOT_INCOME = "not_income"
UNCLASSIFIED = "unclassified"

LABOR_CLASSES = frozenset({PAYROLL, JOBS, WAGE_CORRECTION})
INCOME_CLASSES = LABOR_CLASSES | {PASSIVE, TEACHER_INJECTED}


def classify(*, type, amount_cents, payroll_fact=None, origin_class=None) -> str:
    """Class of one ledger row. ``origin_class`` is the class of the row it reverses."""
    kind = (type or "").lower()
    if kind == "insurance_reimbursement":  # linked to the loss it covers, not a reversal of it
        return COMPENSATION
    if kind in ("withdrawal", "deposit", "job_deposit_return"):
        return NOT_INCOME
    if origin_class is not None:
        return origin_class
    if kind == "job_payout":
        return JOBS
    if kind == "interest":
        return PASSIVE
    if amount_cents <= 0:
        return NOT_INCOME
    if payroll_fact is not None and kind in ("", "payroll", "manual_payment"):
        if payroll_fact.event_type == "payroll":
            return PAYROLL
        if payroll_fact.insurance_claim_id:
            return COMPENSATION
        if payroll_fact.source == "payroll_correction":
            return WAGE_CORRECTION
        return TEACHER_INJECTED
    return UNCLASSIFIED


def _origin_id(row) -> int | None:
    """The row this one reverses or recovers, if the Ledger links one."""
    if row.original_transaction_id is not None:
        return row.original_transaction_id
    if row.compensation_origin_locator:  # "ledger-credit:v1:<transaction id>"
        return int(row.compensation_origin_locator.rsplit(":", 1)[1])
    return None


def income_cents_by_seat(class_seat_pairs, *, include=None) -> dict[tuple[str, int], dict[str, int]]:
    """Posted income in cents per ``(class_id, seat_id)``, keyed by income class.

    ``include(timestamp)`` selects the window; pending rows are unrealized. A
    reversal nets only when its original is counted by the same window: a
    reversal of earlier income is ignored, so no class can go negative.
    Only :data:`INCOME_CLASSES` are ever returned.
    """
    pairs = {(str(class_id), int(seat_id)) for class_id, seat_id in class_seat_pairs}
    totals = {pair: dict.fromkeys(INCOME_CLASSES, 0) for pair in pairs}
    if not pairs:
        return totals
    # shortcut: classifies every row of the scoped seats in Python; move to a
    # SQL CASE if roster histories make this read slow.
    rows = db.session.query(
        Transaction.id, Transaction.class_id, Transaction.seat_id, Transaction.type,
        Transaction.amount_cents, Transaction.timestamp, Transaction.correlation_id,
        Transaction.original_transaction_id, Transaction.compensation_origin_locator,
        Transaction.posting_state.label("state"),
    ).filter(
        Transaction.class_id.in_({c for c, _ in pairs}),
        Transaction.seat_id.in_({s for _, s in pairs}),
    ).all()
    facts = get_payroll_income_facts(pairs)
    by_id = {row.id: row for row in rows}

    def class_of(row):
        origin = by_id.get(_origin_id(row))
        return classify(
            type=row.type,
            amount_cents=row.amount_cents,
            payroll_fact=facts.get((str(row.class_id), row.seat_id, row.correlation_id)),
            origin_class=class_of(origin) if origin is not None else None,
        )

    def counted(row):
        return row.state == TransactionStatus.POSTED.value and (include is None or include(row.timestamp))

    for row in rows:
        pair = (str(row.class_id), row.seat_id)
        if pair not in totals or not counted(row):
            continue
        origin = by_id.get(_origin_id(row))
        if row.amount_cents < 0 and origin is not None and not counted(origin):
            continue
        kind = class_of(row)
        if kind in INCOME_CLASSES:
            totals[pair][kind] += row.amount_cents
    return totals


def class_income_cents(class_id: str, *, include=None) -> dict[str, int]:
    """:func:`income_cents_by_seat` summed over every seat of one class."""
    seat_ids = db.session.query(Transaction.seat_id).filter(
        Transaction.class_id == class_id, Transaction.seat_id.isnot(None),
    ).distinct()
    total = dict.fromkeys(INCOME_CLASSES, 0)
    for by_class in income_cents_by_seat(
        [(class_id, seat_id) for seat_id, in seat_ids], include=include
    ).values():
        for kind, cents in by_class.items():
            total[kind] += cents
    return total


def labor_income_by_seat(class_seat_pairs, *, include=None) -> dict[tuple[str, int], Decimal]:
    """Posted labor-derived income, net of reversals, per ``(class_id, seat_id)``."""
    return {
        pair: Decimal(sum(by_class[kind] for kind in LABOR_CLASSES)).scaleb(-2)
        for pair, by_class in income_cents_by_seat(class_seat_pairs, include=include).items()
    }
