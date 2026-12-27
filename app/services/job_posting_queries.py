"""Policies reads of ``job_postings`` versions within one class (DOM-POL-001A §V.G)."""

from __future__ import annotations

from collections import defaultdict

from app.models import JobPosting


def posting_versions(class_id, posting_family_ids) -> dict[str, list[JobPosting]]:
    """Every version of each family. A family the class does not have is absent."""
    versions = defaultdict(list)
    # availability_state can change, so a row already in the session is read again.
    for row in JobPosting.query.filter(
        JobPosting.class_id == class_id, JobPosting.posting_family_id.in_(posting_family_ids),
    ).populate_existing():
        versions[row.posting_family_id].append(row)
    return dict(versions)


def postings_by_uuid(class_id, policy_uuids) -> dict[str, JobPosting]:
    rows = JobPosting.query.filter(JobPosting.class_id == class_id, JobPosting.policy_uuid.in_(policy_uuids))
    return {row.policy_uuid: row for row in rows}
