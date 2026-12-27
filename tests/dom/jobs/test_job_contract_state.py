"""DOM-JOB-001 §VI.3: a contract's state is the first rule that matches at an instant."""

from datetime import date

import pytest

from app.services.jobs.contract_state import contract_state
from tests.helpers import temporal

ACCEPTED_ON, DEADLINE_ON = date(2026, 9, 14), date(2026, 9, 21)


@pytest.fixture
def contract(jobs):
    return jobs.contract(accepted_at=jobs.at(ACCEPTED_ON, 9), deadline_at=jobs.at(DEADLINE_ON))


def _events(jobs, *types):
    """One event a day from the day after acceptance, at noon."""
    first = jobs.at(date(2026, 9, 15), 12)
    return jobs.events(*[
        (t, temporal.calendar_days_later(first, n, class_id=jobs.class_id)) for n, t in enumerate(types)
    ])


# events, state just before the deadline, state at the deadline
HISTORIES = {
    "nothing done": ((), "ACTIVE", "DEFAULTED"),
    "submitted": (("SUBMITTED",), "SUBMITTED", "SUBMITTED"),
    "returned": (("SUBMITTED", "RETURNED"), "REVISION_REQUIRED", "LAPSED"),
    "resubmitted": (("SUBMITTED", "RETURNED", "SUBMITTED"), "SUBMITTED", "SUBMITTED"),
    "release requested": (("RELEASE_REQUESTED",), "RELEASE_REQUESTED", "RELEASED"),
    "request withdrawn": (("RELEASE_REQUESTED", "RELEASE_WITHDRAWN"), "ACTIVE", "DEFAULTED"),
    "requested again": (
        ("RELEASE_REQUESTED", "RELEASE_WITHDRAWN", "RELEASE_REQUESTED"), "RELEASE_REQUESTED", "RELEASED"),
    "submitted after withdrawing": (
        ("RELEASE_REQUESTED", "RELEASE_WITHDRAWN", "SUBMITTED"), "SUBMITTED", "SUBMITTED"),
    "accepted": (("SUBMITTED", "ACCEPTED"), "COMPLETED", "COMPLETED"),
    "rejected": (("SUBMITTED", "REJECTED"), "REJECTED", "REJECTED"),
    "rejected and refunded": (("SUBMITTED", "REJECTED", "DEPOSIT_REFUNDED"), "REJECTED", "REJECTED"),
    "adjudicated": (("RELEASE_REQUESTED", "RELEASE_ADJUDICATED"), "RELEASED", "RELEASED"),
    "teacher released": (("TEACHER_RELEASED",), "RELEASED", "RELEASED"),
    "teacher released returned work": (("SUBMITTED", "RETURNED", "TEACHER_RELEASED"), "RELEASED", "RELEASED"),
}


@pytest.mark.parametrize("name", HISTORIES)
def test_state_on_each_side_of_the_deadline(jobs, contract, name):
    types, before, from_deadline = HISTORIES[name]
    events = _events(jobs, *types)[::-1]  # callers need not order the rows
    last_moment = temporal.shifted(contract.deadline_at, seconds=-1)
    assert contract_state(jobs.context, contract, events, None, last_moment) == before
    assert contract_state(jobs.context, contract, events, None, contract.deadline_at) == from_deadline


def test_a_default_stays_a_default_after_its_refund(jobs, contract):
    events = jobs.events(("DEPOSIT_REFUNDED", jobs.at(date(2026, 9, 25), 9)))
    assert contract_state(jobs.context, contract, events, None, jobs.at(date(2026, 9, 30))) == "DEFAULTED"


def test_an_event_counts_from_its_own_instant(jobs, contract):
    submitted_at = jobs.at(date(2026, 9, 16), 10)
    events = jobs.events(("SUBMITTED", submitted_at), ("ACCEPTED", jobs.at(date(2026, 9, 23), 10)))
    assert contract_state(jobs.context, contract, events, None, temporal.shifted(submitted_at, seconds=-1)) == "ACTIVE"
    assert contract_state(jobs.context, contract, events, None, submitted_at) == "SUBMITTED"
    assert contract_state(jobs.context, contract, events, None, contract.deadline_at) == "SUBMITTED"


def test_the_deadline_is_a_class_local_instant_across_daylight_saving(jobs):
    contract = jobs.contract(deadline_at=jobs.at(date(2026, 11, 2)))  # clocks go back on November 1
    assert contract_state(jobs.context, contract, [], None, jobs.at(date(2026, 11, 1), 23, 59, 59)) == "ACTIVE"
    assert contract_state(jobs.context, contract, [], None, jobs.at(date(2026, 11, 2))) == "DEFAULTED"


# --- The posting family's release decision (§VI.3 rule 2, §IX) ---------------

RELEASE_ON = date(2026, 9, 18)


@pytest.mark.parametrize("types, during, after_deadline", [
    ((), "RELEASED", "RELEASED"),
    (("RELEASE_REQUESTED",), "RELEASED", "RELEASED"),
    (("SUBMITTED",), "SUBMITTED", "SUBMITTED"),
    (("SUBMITTED", "RETURNED"), "REVISION_REQUIRED", "LAPSED"),
    (("SUBMITTED", "ACCEPTED"), "COMPLETED", "COMPLETED"),
    (("SUBMITTED", "REJECTED"), "REJECTED", "REJECTED"),
])
def test_a_family_release_closes_only_unsubmitted_work(jobs, contract, types, during, after_deadline):
    events, release = _events(jobs, *types), jobs.release(jobs.at(RELEASE_ON))
    assert contract_state(jobs.context, contract, events, release, jobs.at(date(2026, 9, 19))) == during
    assert contract_state(jobs.context, contract, events, release, contract.deadline_at) == after_deadline


def test_a_family_release_takes_effect_at_its_instant(jobs, contract):
    release = jobs.release(jobs.at(RELEASE_ON))
    assert contract_state(jobs.context, contract, [], release, temporal.shifted(release.released_at, seconds=-1)) == "ACTIVE"
    assert contract_state(jobs.context, contract, [], release, release.released_at) == "RELEASED"


def test_a_family_release_at_the_deadline_is_too_late(jobs, contract):
    at = jobs.at(date(2026, 9, 30))
    just_before = jobs.release(temporal.shifted(contract.deadline_at, seconds=-1))
    assert contract_state(jobs.context, contract, [], just_before, at) == "RELEASED"
    assert contract_state(jobs.context, contract, [], jobs.release(contract.deadline_at), at) == "DEFAULTED"


def test_work_returned_before_a_family_release_can_be_resubmitted_and_accepted(jobs, contract):
    events, release = _events(jobs, "SUBMITTED", "RETURNED"), jobs.release(jobs.at(RELEASE_ON))
    events += jobs.events(("", None), ("", None), ("SUBMITTED", jobs.at(date(2026, 9, 19))),
                          ("ACCEPTED", jobs.at(date(2026, 9, 22))))[2:]
    assert contract_state(jobs.context, contract, events, release, jobs.at(date(2026, 9, 20))) == "SUBMITTED"
    assert contract_state(jobs.context, contract, events, release, jobs.at(date(2026, 9, 23))) == "COMPLETED"
