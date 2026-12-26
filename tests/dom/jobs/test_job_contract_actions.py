"""DOM-JOB-001 §VI.2, §VI.4, §VI.5, §X.4: every lawful transition, and nothing else."""

from datetime import date
from types import SimpleNamespace

import pytest

from app.services.jobs.contract_actions import lawful_actions, text_required
from tests.helpers import temporal

DEADLINE_ON = date(2026, 9, 21)
MIDWEEK, LATE = date(2026, 9, 17), date(2026, 9, 25)


@pytest.fixture
def contract(jobs):
    return jobs.contract(deadline_at=jobs.at(DEADLINE_ON))


def _allowed(jobs, contract, types, on, role, *, posting=None, claimed=True, release=None):
    events = jobs.events(*[(t, jobs.at(date(2026, 9, 14), 10 + n)) for n, t in enumerate(types)])
    return lawful_actions(contract, posting or jobs.posting(), events, release,
                          jobs.at(on), actor_role=role, seat_claimed=claimed)


RETURNED = ("SUBMITTED", "RETURNED")
REJECTED = ("SUBMITTED", "REJECTED")

# events, day, the student's actions, the teacher's actions: whatever is absent is refused
ACTIONS = {
    "ACTIVE": ((), MIDWEEK, {"SUBMITTED", "RELEASE_REQUESTED"}, {"TEACHER_RELEASED"}),
    "SUBMITTED": (("SUBMITTED",), MIDWEEK, set(), {"ACCEPTED", "REJECTED", "RETURNED", "TEACHER_RELEASED"}),
    "SUBMITTED after the deadline": (("SUBMITTED",), LATE, set(), {"ACCEPTED", "REJECTED", "TEACHER_RELEASED"}),
    "REVISION_REQUIRED": (RETURNED, MIDWEEK, {"SUBMITTED"}, {"TEACHER_RELEASED"}),
    "RELEASE_REQUESTED": (("RELEASE_REQUESTED",), MIDWEEK, {"RELEASE_WITHDRAWN"},
                          {"RELEASE_ADJUDICATED", "TEACHER_RELEASED"}),
    "DEFAULTED": ((), LATE, set(), {"DEPOSIT_REFUNDED"}),
    "REJECTED": (REJECTED, MIDWEEK, set(), {"DEPOSIT_REFUNDED"}),
    "refunded after rejection": ((*REJECTED, "DEPOSIT_REFUNDED"), MIDWEEK, set(), set()),
    "LAPSED": (RETURNED, LATE, set(), set()),
    "RELEASED by the deadline": (("RELEASE_REQUESTED",), LATE, set(), set()),
    "RELEASED by adjudication": (("RELEASE_REQUESTED", "RELEASE_ADJUDICATED"), MIDWEEK, set(), set()),
    "COMPLETED": (("SUBMITTED", "ACCEPTED"), MIDWEEK, set(), set()),
}


@pytest.mark.parametrize("name", ACTIONS)
def test_each_state_allows_exactly_its_transitions(jobs, contract, name):
    types, on, student, teacher = ACTIONS[name]
    assert _allowed(jobs, contract, types, on, "student") == student
    assert _allowed(jobs, contract, types, on, "teacher") == teacher
    assert _allowed(jobs, contract, types, on, "sysadmin") == set()
    # §X.4: nobody acts on a contract while its Seat is unclaimed.
    assert _allowed(jobs, contract, types, on, "student", claimed=False) == set()
    assert _allowed(jobs, contract, types, on, "teacher", claimed=False) == set()


def test_a_default_is_refunded_once(jobs, contract):
    events = jobs.events(("DEPOSIT_REFUNDED", jobs.at(LATE, 9)))

    def allowed(at):
        return lawful_actions(contract, jobs.posting(), events, None, at, actor_role="teacher", seat_claimed=True)

    assert allowed(temporal.shifted(jobs.at(LATE, 9), seconds=-1)) == {"DEPOSIT_REFUNDED"}
    assert allowed(jobs.at(LATE, 9)) == set()
    assert allowed(jobs.at(LATE, 10)) == set()


def test_there_is_no_refund_without_a_deposit(jobs, contract):
    assert _allowed(jobs, contract, (), LATE, "teacher", posting=jobs.posting(deposit_cents=0)) == set()


def test_a_family_release_ends_every_action_on_an_active_contract(jobs, contract):
    release = jobs.release(jobs.at(date(2026, 9, 16)))
    assert _allowed(jobs, contract, (), MIDWEEK, "student", release=release) == set()
    assert _allowed(jobs, contract, (), MIDWEEK, "teacher", release=release) == set()
    assert _allowed(jobs, contract, RETURNED, MIDWEEK, "student", release=release) == {"SUBMITTED"}


def test_returning_work_closes_at_the_deadline(jobs, contract):
    events = jobs.events(("SUBMITTED", jobs.at(MIDWEEK)))

    def allowed(at):
        return lawful_actions(contract, jobs.posting(), events, None, at,
                              actor_role="teacher", seat_claimed=True)

    assert "RETURNED" in allowed(temporal.shifted(contract.deadline_at, seconds=-1))
    assert "RETURNED" not in allowed(contract.deadline_at)


def test_a_side_gig_offers_no_student_release(jobs, contract):
    side_gig = jobs.posting(job_type="SIDE_GIG", release_cutoff_days=None)
    assert _allowed(jobs, contract, (), MIDWEEK, "student", posting=side_gig) == {"SUBMITTED"}
    assert _allowed(jobs, contract, (), MIDWEEK, "teacher", posting=side_gig) == {"TEACHER_RELEASED"}


@pytest.mark.parametrize("deadline_on, hour, cutoff_days, cutoff_on", [
    (date(2026, 9, 21), 0, 2, date(2026, 9, 19)),
    (date(2026, 9, 21), 0, 0, date(2026, 9, 21)),   # zero days: the deadline itself
    (date(2026, 11, 2), 15, 3, date(2026, 10, 30)),  # 73 hours: the clocks go back between them
    (date(2026, 3, 10), 15, 3, date(2026, 3, 7)),    # 71 hours: they go forward
])
def test_a_release_request_closes_at_the_cutoff(jobs, deadline_on, hour, cutoff_days, cutoff_on):
    contract = jobs.contract(deadline_at=jobs.at(deadline_on, hour))
    posting, cutoff = jobs.posting(release_cutoff_days=cutoff_days), jobs.at(cutoff_on, hour)

    def allowed(at):
        return lawful_actions(contract, posting, (), None, at, actor_role="student", seat_claimed=True)

    assert "RELEASE_REQUESTED" in allowed(temporal.shifted(cutoff, seconds=-1))
    assert "RELEASE_REQUESTED" not in allowed(cutoff)


def test_a_request_made_before_the_cutoff_stays_open_until_the_deadline(jobs, contract):
    after_cutoff = date(2026, 9, 20)
    assert _allowed(jobs, contract, ("RELEASE_REQUESTED",), after_cutoff, "teacher") == {
        "RELEASE_ADJUDICATED", "TEACHER_RELEASED"}
    assert _allowed(jobs, contract, ("RELEASE_REQUESTED",), after_cutoff, "student") == {"RELEASE_WITHDRAWN"}
    # Withdrawing then gives the contract back, not another request.
    assert _allowed(jobs, contract, ("RELEASE_REQUESTED", "RELEASE_WITHDRAWN"), after_cutoff, "student") == {
        "SUBMITTED"}


@pytest.mark.parametrize("action, state, amount, required", [
    ("SUBMITTED", "ACTIVE", None, True),
    ("RETURNED", "SUBMITTED", None, True),
    ("REJECTED", "SUBMITTED", None, True),
    ("ACCEPTED", "SUBMITTED", 1000, False),
    ("ACCEPTED", "SUBMITTED", 999, True),
    ("RELEASE_REQUESTED", "ACTIVE", None, False),
    ("RELEASE_WITHDRAWN", "RELEASE_REQUESTED", None, False),
    ("RELEASE_ADJUDICATED", "RELEASE_REQUESTED", 500, False),
    ("RELEASE_ADJUDICATED", "RELEASE_REQUESTED", 499, True),
    ("RELEASE_ADJUDICATED", "RELEASE_REQUESTED", 0, True),
    ("TEACHER_RELEASED", "SUBMITTED", None, True),
    ("TEACHER_RELEASED", "REVISION_REQUIRED", None, True),
    ("TEACHER_RELEASED", "ACTIVE", None, False),
    ("TEACHER_RELEASED", "RELEASE_REQUESTED", None, False),
    ("DEPOSIT_REFUNDED", "DEFAULTED", None, False),
])
def test_which_actions_need_text(action, state, amount, required):
    posting = SimpleNamespace(payout_cents=1000, deposit_cents=500)
    assert text_required(action, state, posting, amount) is required
