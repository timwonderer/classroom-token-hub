"""Policies-domain commands for the rent policy definition (DOM-POL-001).

``rent_settings`` is an append-only, immutable repository: ``policy_uuid`` *is* the
version (DOM-POL-001 §VI.0). A teacher "editing" rent does not update a row — it
inserts a new one and retires the prior one. Callers must go through
``supersede_rent_settings`` rather than assigning to a fetched row; the model's
``before_update`` guard rejects in-place payload edits outright.
"""

from __future__ import annotations

from app.extensions import db
from app.models import RentSettings
from app.services.class_configuration_query_service import (
    get_latest_rent_settings, get_pending_rent_settings, get_rent_settings,
)
from app.services.policy_reference_service import rent_preview_terms
from app.utils.canonical_temporal_resolver import SYSTEM_LEVEL_EVALUATION, canonical_temporal_resolver


def supersede_rent_settings(*, class_id: str, updates: dict, effective_at=None) -> RentSettings:
    """Record a new immutable rent policy version for ``class_id``.

    This is the ONLY lawful way to change a class's rent terms. Per DOM-POL-001
    §VI.1 every submission — first-time or resubmission — produces a new row with a
    new ``policy_uuid``, and the backend must not infer whether a change is
    "meaningful": a submission is a new contract.

    The new row inherits every payload field from the current policy and then
    applies ``updates``, so a partial submission (the rebalancer changes only
    ``rent_amount``) carries the rest of the contract forward instead of silently
    reverting it to column defaults. The prior row is marked ``RETIRED`` so exactly
    one ``IN_USE`` row remains selectable for new work; it stays readable forever so
    the assessments that froze its ``policy_uuid`` can still resolve their amounts.

    The new row governs from ``effective_at`` (default: now). Its other terms
    are those in force at that date, so a pending change is neither applied early
    nor copied forward. Each pending row dated later is recorded again with the
    same ``updates``, so it is not dropped and does not undo them at its date.
    A period already scheduled to be issued ignores rows recorded since.

    Returns the row recorded for ``effective_at``.
    """
    unknown = set(updates) - set(RentSettings._FROZEN_POLICY_FIELDS)
    if unknown:
        raise ValueError(
            "supersede_rent_settings only accepts immutable definition payload "
            f"fields; got unexpected {sorted(unknown)}"
        )

    now = canonical_temporal_resolver(
        SYSTEM_LEVEL_EVALUATION, primitive="current_time",
    ).canonical_now_utc
    effective_at = effective_at if effective_at is not None else now
    pending = get_pending_rent_settings(class_id, after=effective_at) if updates else []
    base = get_rent_settings(class_id, as_of=effective_at) or get_latest_rent_settings(class_id)

    def record(source, effective):
        carried = {}
        if source is not None:
            carried = {f: getattr(source, f) for f in RentSettings._FROZEN_POLICY_FIELDS}
        carried.update(updates)
        row = RentSettings(class_id=class_id, **carried)
        preview = rent_preview_terms(
            row.frequency_type, row.custom_frequency_value, row.custom_frequency_unit,
            row.bill_preview_enabled, row.bill_preview_days,
        )
        row.bill_preview_enabled = preview["bill_preview_enabled"]
        row.bill_preview_days = preview["bill_preview_days"]
        row.rent_configured_at = now
        row.rent_effective_at = effective
        row.availability_state = 'IN_USE'
        db.session.add(row)
        db.session.flush()
        return row

    successor = record(base, effective_at)
    recorded = [successor] + [record(row, row.rent_effective_at or row.rent_configured_at) for row in pending]

    # Availability is the mutable projection over the immutable row (DOM-POL-001
    # §VI.0): IN_USE is what is in force now or still pending.
    keep = {row.id for row in get_pending_rent_settings(class_id, after=now)}
    keep.add((get_rent_settings(class_id, as_of=now) or recorded[0]).id)
    RentSettings.query.filter(
        RentSettings.class_id == class_id,
        RentSettings.availability_state == 'IN_USE',
        RentSettings.id.notin_(keep),
    ).update({"availability_state": 'RETIRED'})
    return successor
