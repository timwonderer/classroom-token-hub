"""Read-only PayrollEvent corroboration surface (PROD domain).

Income classification (SPEC-ITR-001 §10.2) and the teacher reversal permission
resolve a Ledger credit against the authoritative ``PayrollEvent`` that shares
its ``correlation_id`` (INV-ITR-016), never against the row's ``feat_code``.

This module is a pure read (INV-ARC-007) owned by PROD, which owns the
``PayrollEvent`` record (INV-ARC-009). It performs no classification itself.
"""

from __future__ import annotations

from typing import NamedTuple

from app.models import PayrollEvent


class PayrollIncomeFact(NamedTuple):
    """The provenance of one payroll-written credit that income classification reads."""

    event_type: str
    source: str | None
    insurance_claim_id: str | None


def get_payroll_income_facts(class_seat_pairs) -> dict[tuple[str, int, str], PayrollIncomeFact]:
    """Facts keyed by ``(class_id, seat_id, correlation_id)``, for all time."""
    if not class_seat_pairs:
        return {}
    rows = (
        PayrollEvent.query
        .with_entities(
            PayrollEvent.class_id, PayrollEvent.target_seat_id, PayrollEvent.correlation_id,
            PayrollEvent.payroll_event_type, PayrollEvent.summary_json,
        )
        .filter(
            PayrollEvent.class_id.in_({c for c, _ in class_seat_pairs}),
            PayrollEvent.target_seat_id.in_({s for _, s in class_seat_pairs}),
            PayrollEvent.payroll_event_type.in_(("payroll", "manual_credit")),
        )
        .all()
    )
    facts = {}
    for row in rows:
        summary = row.summary_json if isinstance(row.summary_json, dict) else {}
        facts[(str(row.class_id), row.target_seat_id, row.correlation_id)] = PayrollIncomeFact(
            row.payroll_event_type, summary.get("source"), summary.get("insurance_claim_id"))
    return facts


def teacher_manual_credit_event_id(
    *, class_id: str, seat_id: int, correlation_id: str, idempotency_key: str,
) -> int | None:
    """The payroll event proving a teacher entered this credit, else None.

    The payroll reversal permission of DOM-PROD-001 §XI.6: decided by the payroll
    event, never by the Ledger row alone. ``mechanism`` separates a teacher's own
    credit from a platform-computed one, which shares every other field.
    """
    events = PayrollEvent.query.filter_by(
        class_id=class_id, target_seat_id=seat_id, correlation_id=correlation_id,
        idempotency_key=idempotency_key, payroll_event_type="manual_credit",
    ).all()
    if len(events) != 1 or events[0].mechanism != "TEACHER":
        return None
    return events[0].id
