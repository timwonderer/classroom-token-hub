"""DOM-JOB-001 §VII.1: which cycle an instant is in, and which version governs it."""

from datetime import date

import pytest

from app.services.jobs.cycles import posting_cycle, release_cutoff_at
from tests.helpers import temporal


@pytest.mark.parametrize("job_type, start, end", [
    ("SIDE_GIG", date(2026, 9, 16), date(2026, 9, 17)),
    ("SIDE_GIG", date(2026, 11, 1), date(2026, 11, 2)),        # a 25-hour day
    ("SIDE_GIG", date(2026, 3, 8), date(2026, 3, 9)),          # a 23-hour day
    ("PART_TIME", date(2026, 9, 14), date(2026, 9, 21)),       # Monday to Sunday
    ("PART_TIME", date(2026, 10, 26), date(2026, 11, 2)),      # clocks go back on the Sunday
    ("PART_TIME", date(2026, 12, 28), date(2027, 1, 4)),       # across the year end
    ("SPECIAL_PROJECT", date(2026, 9, 1), date(2026, 10, 1)),
    ("SPECIAL_PROJECT", date(2026, 11, 1), date(2026, 12, 1)),
    ("SPECIAL_PROJECT", date(2028, 2, 1), date(2028, 3, 1)),   # a leap February
    ("SPECIAL_PROJECT", date(2026, 12, 1), date(2027, 1, 1)),
])
def test_a_repeating_cycle_is_half_open_in_class_time(jobs, job_type, start, end):
    versions = [jobs.posting(job_type=job_type, created_at=jobs.at(date(2026, 1, 5)))]
    for at in (jobs.at(start), temporal.shifted(jobs.at(end), seconds=-1)):
        cycle = posting_cycle(jobs.context, versions, at)
        assert (cycle.cycle_start, cycle.deadline_at) == (start, jobs.at(end))
    assert posting_cycle(jobs.context, versions, jobs.at(end)).cycle_start == end


def _governing(jobs, versions, at):
    return posting_cycle(jobs.context, versions, at).posting.policy_uuid


def test_an_edit_governs_a_repeating_posting_from_the_next_cycle(jobs):
    first = jobs.posting(policy_uuid="v1", created_at=jobs.at(date(2026, 9, 9), 10))   # Wednesday
    second = jobs.posting(policy_uuid="v2", created_at=jobs.at(date(2026, 9, 10), 10))
    third = jobs.posting(policy_uuid="v3", created_at=jobs.at(date(2026, 9, 16), 10))  # the week after
    versions = [third, first, second]
    # No version is as old as the first cycle, so the first version governs all of it.
    assert _governing(jobs, versions, jobs.at(date(2026, 9, 13), 23, 59)) == "v1"
    assert _governing(jobs, versions, jobs.at(date(2026, 9, 14))) == "v2"
    assert _governing(jobs, versions, jobs.at(date(2026, 9, 20), 23, 59)) == "v2"
    assert _governing(jobs, versions, jobs.at(date(2026, 9, 21))) == "v3"


def test_a_version_recorded_as_the_cycle_starts_governs_it(jobs):
    monday = jobs.at(date(2026, 9, 14))
    first = jobs.posting(policy_uuid="v1", created_at=jobs.at(date(2026, 9, 9)))
    on_time = jobs.posting(policy_uuid="v2", created_at=monday)
    late = jobs.posting(policy_uuid="v2", created_at=temporal.shifted(monday, seconds=1))
    assert _governing(jobs, [first, on_time], jobs.at(date(2026, 9, 16))) == "v2"
    assert _governing(jobs, [first, late], jobs.at(date(2026, 9, 16))) == "v1"


def test_a_one_time_edit_governs_at_once_and_keeps_the_cycle(jobs):
    recorded, edited = jobs.at(date(2026, 9, 30), 23, 30), jobs.at(date(2026, 10, 12), 9)
    versions = [
        jobs.posting(policy_uuid="v2", is_repeating=False, created_at=edited,
                     deadline_at=jobs.at(date(2026, 11, 20), 23, 59)),
        jobs.posting(policy_uuid="v1", is_repeating=False, created_at=recorded,
                     deadline_at=jobs.at(date(2026, 10, 15), 23, 59)),
    ]
    before = posting_cycle(jobs.context, versions, temporal.shifted(edited, seconds=-1))
    after = posting_cycle(jobs.context, versions, edited)
    assert (before.posting.policy_uuid, before.deadline_at) == ("v1", jobs.at(date(2026, 10, 15), 23, 59))
    assert (after.posting.policy_uuid, after.deadline_at) == ("v2", jobs.at(date(2026, 11, 20), 23, 59))
    # 23:30 on September 30 in class is already October in UTC.
    assert before.cycle_start == after.cycle_start == date(2026, 9, 30)


def test_a_posting_has_no_cycle_before_it_is_recorded(jobs):
    recorded = jobs.at(date(2026, 9, 9), 10)
    versions = [jobs.posting(created_at=recorded)]
    assert posting_cycle(jobs.context, versions, temporal.shifted(recorded, seconds=-1)) is None
    assert posting_cycle(jobs.context, versions, recorded).cycle_start == date(2026, 9, 7)
    assert posting_cycle(jobs.context, [], recorded) is None


def test_the_release_cutoff_is_counted_in_calendar_days(jobs):
    def cutoff(posting, deadline_at):
        return release_cutoff_at(jobs.context, posting, deadline_at, jobs.at(date(2026, 1, 5)))

    project = jobs.posting(job_type="SPECIAL_PROJECT", release_cutoff_days=5)
    assert cutoff(project, jobs.at(date(2026, 3, 1))) == jobs.at(date(2026, 2, 24))
    assert cutoff(project, jobs.at(date(2026, 11, 3), 23, 59)) == jobs.at(date(2026, 10, 29), 23, 59)
    assert cutoff(jobs.posting(job_type="SIDE_GIG", release_cutoff_days=None), jobs.at(date(2026, 3, 1))) is None


def test_versions_of_two_families_have_no_common_cycle(jobs):
    at = jobs.at(date(2026, 9, 9))
    with pytest.raises(ValueError):
        posting_cycle(jobs.context, [
            jobs.posting(created_at=at), jobs.posting(created_at=at, posting_family_id="other")], at)
