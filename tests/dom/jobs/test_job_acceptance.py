"""DOM-JOB-001 §VIII.1–§VIII.2: what each limit counts, and the gates in order."""

from datetime import date

import pytest

from app.services.jobs.acceptance import (
    EligibilityCounts,
    Gate,
    acceptance_gates,
    cooldown_end,
    count_contracts_held,
    count_quota_used,
    count_spots_used,
    eligibility_counts,
    first_blocking_gate,
    is_eligible,
    sum_allowance_used_cents,
)
from app.services.jobs.contract_state import ContractState
from app.services.jobs.cycles import PostingCycle
from tests.helpers import temporal

WEEK = date(2026, 9, 14)


def test_spots_count_every_acceptance_of_the_posting_in_the_cycle(jobs):
    contracts = [
        jobs.contract(cycle_start=WEEK, seat_id=1),
        jobs.contract(cycle_start=WEEK, seat_id=2, policy_uuid="v2"),  # an edit frees nothing
        jobs.contract(cycle_start=date(2026, 9, 7)),
        jobs.contract(cycle_start=WEEK, posting_family_id="other"),
    ]
    assert count_spots_used(contracts, "family", WEEK) == 2


def test_only_active_and_returned_contracts_are_held():
    held = {state for state in ContractState if count_contracts_held([state])}
    assert held == {ContractState.ACTIVE, ContractState.REVISION_REQUIRED}
    assert count_contracts_held([ContractState.ACTIVE, ContractState.ACTIVE, ContractState.SUBMITTED]) == 2


def test_allowance_and_quota_count_acceptances_in_the_half_open_period(jobs):
    start, end = period = jobs.at(date(2026, 10, 26)), jobs.at(date(2026, 11, 9))  # over a clock change
    postings = {"v1": jobs.posting(payout_cents=1000), "v2": jobs.posting(payout_cents=250),
                "x1": jobs.posting(payout_cents=70)}
    contracts = [
        jobs.contract(accepted_at=temporal.shifted(start, seconds=-1)),
        jobs.contract(accepted_at=start),
        jobs.contract(accepted_at=temporal.shifted(end, seconds=-1), policy_uuid="v2"),
        jobs.contract(accepted_at=start, posting_family_id="other", policy_uuid="x1"),
        jobs.contract(accepted_at=end),
    ]
    # The payout of the version each contract accepted, over every posting.
    assert sum_allowance_used_cents(contracts, postings, period) == 1000 + 250 + 70
    assert count_quota_used(contracts, "family", period) == 2


@pytest.mark.parametrize("job_type, accepted_cycle, cooldown, ends_on", [
    ("PART_TIME", date(2026, 9, 7), 2, date(2026, 9, 28)),        # week 1, two cycles: week 4
    ("PART_TIME", date(2026, 10, 26), 1, date(2026, 11, 9)),      # over a clock change
    ("SIDE_GIG", date(2026, 10, 31), 1, date(2026, 11, 2)),
    ("SPECIAL_PROJECT", date(2026, 11, 1), 2, date(2027, 2, 1)),  # over the year end
])
def test_cooldown_is_full_cycles_after_the_cycle_of_acceptance(jobs, job_type, accepted_cycle, cooldown, ends_on):
    posting = jobs.posting(job_type=job_type, cooldown_cycles=cooldown)
    assert cooldown_end([jobs.contract(cycle_start=accepted_cycle)], posting) == jobs.at(ends_on)


def test_cooldown_runs_from_the_latest_acceptance_of_this_posting_only(jobs):
    posting = jobs.posting(cooldown_cycles=1)
    contracts = [jobs.contract(cycle_start=WEEK), jobs.contract(cycle_start=date(2026, 9, 7)),
                 jobs.contract(cycle_start=date(2026, 9, 21), posting_family_id="other")]
    assert cooldown_end(contracts, posting) == jobs.at(date(2026, 9, 28))
    assert cooldown_end(contracts[2:], posting) is None
    assert cooldown_end(contracts, jobs.posting(cooldown_cycles=0)) is None


def _decided(jobs, contract_id, accepted_on, *types, family="family"):
    contract = jobs.contract(id=contract_id, accepted_at=jobs.at(accepted_on, 9), posting_family_id=family,
                             deadline_at=jobs.at(date(2026, 9, 21)))
    events = jobs.events(*[(t, jobs.at(date(2026, 9, 17), 9 + n)) for n, t in enumerate(types)])
    return contract, events


def test_eligibility_counts_rejections_and_adjudicated_requests_only(jobs):
    rows = [
        _decided(jobs, 1, WEEK, "SUBMITTED", "REJECTED"),
        _decided(jobs, 2, WEEK, "SUBMITTED", "REJECTED", "DEPOSIT_REFUNDED", family="other"),
        _decided(jobs, 3, WEEK, "RELEASE_REQUESTED", "RELEASE_ADJUDICATED"),
        _decided(jobs, 4, WEEK, "RELEASE_REQUESTED", "RELEASE_WITHDRAWN"),
        _decided(jobs, 5, WEEK, "RELEASE_REQUESTED"),                      # released by the deadline
        _decided(jobs, 6, WEEK, "RELEASE_REQUESTED", "TEACHER_RELEASED"),
        _decided(jobs, 7, WEEK),                                           # defaulted
        _decided(jobs, 8, WEEK, "SUBMITTED", "ACCEPTED"),
        # Decided inside the period, accepted before it: it restricts nothing here.
        _decided(jobs, 9, date(2026, 9, 11), "SUBMITTED", "REJECTED"),
    ]
    contracts, events = [c for c, _ in rows], {c.id: e for c, e in rows}
    period = jobs.at(WEEK), jobs.at(date(2026, 9, 28))

    decided = eligibility_counts(contracts, events, period, jobs.at(date(2026, 9, 25)))
    assert (decided.rejected, decided.qualifying_releases) == (2, 1)
    earlier = eligibility_counts(contracts, events, period, jobs.at(date(2026, 9, 16)))
    assert (earlier.rejected, earlier.qualifying_releases) == (0, 0)


@pytest.mark.parametrize("rejection_limit, release_limit, eligible", [
    (None, None, True), (3, None, True), (2, None, False), (None, 2, True), (None, 1, False),
    (3, 2, True), (3, 1, False), (2, 2, False)])
def test_every_condition_set_must_hold(jobs, rejection_limit, release_limit, eligible):
    posting = jobs.posting(rejection_limit=rejection_limit, release_limit=release_limit)
    assert is_eligible(posting, EligibilityCounts(rejected=2, qualifying_releases=1)) is eligible


# --- Gates --------------------------------------------------------------------

DEADLINE_ON = date(2026, 9, 21)
PASSING = {
    "jobs_enabled": True, "allowance_chosen": True, "seat_claimed": True, "spots_used": 1,
    "accepted_this_cycle": False, "contracts_held": 2, "contract_limit": 3, "allowance_left_cents": 1000,
    "quota_used": 1, "cooldown_ends_at": None, "eligible": True, "no_release_acknowledged": False,
    "deposit_affordable": True,
}


def _blocked(jobs, at=None, posting=None, **facts):
    terms = {"spots": 2, "acceptance_quota": 2, **(posting or {})}
    cycle = PostingCycle(jobs.posting(**terms), WEEK, jobs.at(DEADLINE_ON))
    gates = acceptance_gates(cycle, at or jobs.at(date(2026, 9, 16)), **{**PASSING, **facts})
    assert [result.gate for result in gates] == list(Gate)
    return [result.gate for result in gates if not result.passes]


@pytest.mark.parametrize("facts, gate", [
    ({"jobs_enabled": False}, "JOBS_READY"),
    ({"allowance_chosen": False, "allowance_left_cents": None}, "JOBS_READY"),
    ({"seat_claimed": False}, "SEAT_CLAIMED"),
    ({"posting": {"availability_state": "HIDDEN"}}, "POSTING_OPEN"),
    ({"posting": {"availability_state": "RETIRED"}}, "POSTING_OPEN"),
    ({"spots_used": 2}, "SPOT_LEFT"),
    ({"spots_used": 5}, "SPOT_LEFT"),
    ({"accepted_this_cycle": True}, "NOT_ACCEPTED_THIS_CYCLE"),
    ({"contracts_held": 3}, "BELOW_CONTRACT_LIMIT"),
    ({"contracts_held": 3, "contract_limit": 1}, "BELOW_CONTRACT_LIMIT"),  # the maximum was lowered
    ({"allowance_left_cents": 999}, "WITHIN_ALLOWANCE"),
    ({"quota_used": 2}, "WITHIN_QUOTA"),
    ({"eligible": False}, "ELIGIBLE"),
    ({"deposit_affordable": False}, "DEPOSIT_AFFORDABLE"),
])
def test_each_fact_blocks_its_own_gate_only(jobs, facts, gate):
    assert _blocked(jobs, **facts) == [gate]


def test_nothing_blocks_at_the_limits_or_without_them(jobs):
    assert _blocked(jobs) == []
    assert _blocked(jobs, contracts_held=99, contract_limit=None, allowance_left_cents=None) == []
    assert _blocked(jobs, quota_used=99, posting={"acceptance_quota": None}) == []


def test_a_posting_closes_at_its_deadline(jobs):
    deadline = jobs.at(DEADLINE_ON)
    acknowledged = {"no_release_acknowledged": True}
    assert _blocked(jobs, temporal.shifted(deadline, seconds=-1), **acknowledged) == []
    assert _blocked(jobs, deadline, **acknowledged) == ["POSTING_OPEN"]


def test_the_cooldown_gate_opens_at_the_end_of_the_cooldown(jobs):
    ends_at = jobs.at(date(2026, 9, 17))
    assert _blocked(jobs, temporal.shifted(ends_at, seconds=-1), cooldown_ends_at=ends_at) == ["COOLDOWN_PASSED"]
    assert _blocked(jobs, ends_at, cooldown_ends_at=ends_at) == []


def test_a_closed_release_window_must_be_acknowledged(jobs):
    cutoff = jobs.at(date(2026, 9, 19))
    assert _blocked(jobs, temporal.shifted(cutoff, seconds=-1)) == []
    assert _blocked(jobs, cutoff) == ["CLOSED_RELEASE_ACKNOWLEDGED"]
    assert _blocked(jobs, cutoff, no_release_acknowledged=True) == []
    side_gig = {"job_type": "SIDE_GIG", "release_cutoff_days": None}
    assert _blocked(jobs, cutoff, posting=side_gig) == []


def test_the_first_blocking_gate_follows_the_listed_order(jobs):
    cycle = PostingCycle(jobs.posting(spots=1), WEEK, jobs.at(DEADLINE_ON))
    at = jobs.at(date(2026, 9, 16))
    gates = acceptance_gates(cycle, at, **{**PASSING, "deposit_affordable": False, "contracts_held": 3})
    assert first_blocking_gate(gates) == "SPOT_LEFT"
    assert first_blocking_gate(gates[-1:]) == "DEPOSIT_AFFORDABLE"
    assert first_blocking_gate(gates[:3]) is None
