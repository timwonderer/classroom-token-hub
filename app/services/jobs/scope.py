"""Checks that the rows a rule decides on belong to the established context (INV-JOB-001).

``context`` is the canonical context of the command or page, never a Jobs row:
its ``class_id`` scopes every rule and its ``seat_id`` the rules about one Seat.
A scheduled run has no actor and passes a context holding only ``class_id``.
"""

from __future__ import annotations

from app.services.context_resolver import ContextMismatch


def require_class(context, *rows) -> None:
    """Refuse any row of another class. None, for a row that may be absent, is skipped."""
    if any(row is not None and row.class_id != context.class_id for row in rows):
        raise ContextMismatch("A Jobs row belongs to another class.")


def require_own_contracts(context, contracts) -> None:
    require_class(context, *contracts)
    if any(contract.seat_id != context.seat_id for contract in contracts):
        raise ContextMismatch("A job contract belongs to another seat.")


def require_contract_rows(context, contract, events=(), release=None, posting=None) -> None:
    """Refuse rows of another class, contract, posting family or accepted version."""
    require_class(context, contract, release, posting, *events)
    if (
        any(event.contract_id != contract.id for event in events)
        or (release is not None and release.posting_family_id != contract.posting_family_id)
        or (posting is not None and posting.policy_uuid != contract.policy_uuid)
    ):
        raise ContextMismatch("A Jobs row belongs to another contract.")
