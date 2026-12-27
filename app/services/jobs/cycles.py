"""Posting cycles, deadlines and the release cutoff (DOM-JOB-001 §VII.1, §VI.4)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from app.services.jobs.scope import require_class
from app.utils.canonical_temporal_resolver import CLASS_LEVEL_EVALUATION, canonical_temporal_resolver

CYCLE_PERIODS = {"SIDE_GIG": "day", "PART_TIME": "week", "SPECIAL_PROJECT": "month"}


@dataclass(frozen=True)
class PostingCycle:
    posting: Any  # the governing job_postings version
    cycle_start: date
    deadline_at: datetime


def posting_cycle(context, versions, at) -> PostingCycle | None:
    """The cycle containing ``at`` and the version governing it.

    ``versions`` are all versions of one posting family. None when the family
    has no version recorded at or before ``at``. A one-time cycle is returned
    after its deadline too; the deadline gate refuses the acceptance.
    """
    require_class(context, *versions)
    if len({version.posting_family_id for version in versions}) > 1:
        raise ValueError("The versions belong to more than one posting family.")
    recorded = [
        version
        for version in sorted(versions, key=lambda version: (version.created_at, version.policy_uuid))
        if not canonical_temporal_resolver(
            CLASS_LEVEL_EVALUATION, canonical_execution_context=context, reference_time_utc=at,
            primitive="later_than", candidate=version.created_at, reference=at,
        ).is_later
    ]
    if not recorded:
        return None
    first = recorded[0]

    if not first.is_repeating:
        governing = recorded[-1]
        cycle_start = canonical_temporal_resolver(
            CLASS_LEVEL_EVALUATION, canonical_execution_context=context, reference_time_utc=at,
            primitive="localize_timestamp", timestamp=first.created_at,
        ).evaluation_date
        return PostingCycle(governing, cycle_start, governing.deadline_at)

    period = canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION, canonical_execution_context=context, reference_time_utc=at,
        primitive="evaluation_period_boundaries",
        period=CYCLE_PERIODS[first.job_type],
    )
    governing = first
    for version in recorded:
        if not canonical_temporal_resolver(
            CLASS_LEVEL_EVALUATION, canonical_execution_context=context, reference_time_utc=at,
            primitive="later_than", candidate=version.created_at, reference=period.boundary_start_utc,
        ).is_later:
            governing = version
    cycle_start = canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION, canonical_execution_context=context, reference_time_utc=at,
        primitive="localize_timestamp", timestamp=period.boundary_start_utc,
    ).evaluation_date
    return PostingCycle(governing, cycle_start, period.boundary_end_utc)


def release_cutoff_at(context, posting, deadline_at, at) -> datetime | None:
    """When student release closes for a contract due at ``deadline_at``.

    None for a Side Gig, which offers no student release. The cutoff is whole
    calendar days before the deadline, at the deadline's class-local time.
    """
    require_class(context, posting)
    if posting.job_type == "SIDE_GIG":
        return None
    return canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION, canonical_execution_context=context, reference_time_utc=at,
        primitive="shift_calendar_days", timestamp=deadline_at, days=-posting.release_cutoff_days,
    ).shifted_timestamp_utc
