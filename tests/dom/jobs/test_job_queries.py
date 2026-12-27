"""The Jobs reads, at their boundaries and against a second class (DOM-JOB-001 §VI–§X)."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
from datetime import date
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from sqlalchemy import event as sa_event

from app.extensions import db
from app.feats import job_contract_reads
from app.feats.base import FEATContext
from app.feats.job_contract_reads import (
    AllowancePosition,
    AllowanceStatus,
    Gate,
    acceptance_checks,
    allowance_position,
    allowed_actions,
    contracts_due_return,
    governing_cycles,
    teacher_contract_history,
)
from app.models import Seat
from app.services.class_configuration_query_service import get_class_feature
from app.services.context_resolver import ContextForbidden
from app.services.jobs.contract_history import student_contract_history
from app.services.jobs.contract_state import ContractState, JobEvent
from app.services.jobs.queries import contract_states, contracts_by_ids, events_by_contract, spots_used
from tests.dom.jobs.conftest import OPENED
from tests.helpers import temporal

# The same teacher's other class, and another teacher's.
OTHER_CLASSES = pytest.mark.parametrize("other_key", ["ap_csp_p3", "biology_block_a"])


@pytest.fixture
def jobs_on(monkeypatch):
    """Turn Jobs on for the classes named.

    The database refuses a ``jobs`` feature row until plan step 10, so the
    feature read answers for it here; every other feature is still read.
    """
    enabled = set()
    monkeypatch.setattr(job_contract_reads, "get_class_feature", lambda class_id, feature, at: (
        class_id in enabled or None if feature == "jobs" else get_class_feature(class_id, feature, at)))
    return enabled.add


def _states(context, contract_ids, at):
    contracts = contracts_by_ids(context.class_id, contract_ids, at)
    return contract_states(context, contracts, events_by_contract(context.class_id, contracts), at)


def _scheduled(room):
    """A scheduled run has a class and no actor."""
    return SimpleNamespace(class_id=room.class_id)


# --- cycles and spots ----------------------------------------------------------

def test_an_edit_governs_from_the_start_of_the_next_cycle(open_room):
    room = open_room()
    first = room.posting()
    family = first.posting_family_id
    edit = room.posting(room.at(6, 12), posting_family_id=family, payout_cents=5000)

    def cycle(at):
        return governing_cycles(room.context(), [family], at).get(family)

    assert cycle(temporal.shifted(OPENED, seconds=-1)) is None
    before, after = cycle(temporal.shifted(room.at(11), seconds=-1)), cycle(room.at(11))
    assert (before.posting, before.cycle_start, before.deadline_at) == (first, date(2027, 1, 4), room.at(11))
    assert (after.posting, after.cycle_start, after.deadline_at) == (edit, date(2027, 1, 11), room.at(18))


@OTHER_CLASSES
def test_cycles_and_spots_belong_to_one_class(open_room, other_key):
    room, other = open_room(), open_room(other_key)
    posting = room.posting()
    room.contract(posting, room.seats[0], room.at(5))
    cycles = governing_cycles(room.context(), [posting.posting_family_id], room.at(5))
    assert governing_cycles(other.context(), [posting.posting_family_id], room.at(5)) == {}
    assert spots_used(room.context(), cycles, room.at(5)) == {posting.posting_family_id: 1}
    assert spots_used(other.context(), cycles, room.at(5)) == {posting.posting_family_id: 0}


def test_a_posting_hidden_since_it_was_loaded_reads_as_hidden(open_room):
    room = open_room()
    posting = room.posting()
    # All in one context: leaving it commits, and a commit would reload the posting.
    with FEATContext("FEAT-TEST-SETUP", idempotency_key="jobs:hide"):
        assert posting.availability_state == "IN_USE"  # now loaded in this session
        db.session.execute(db.text("UPDATE job_postings SET availability_state = 'HIDDEN'"))
        assert posting.__dict__["availability_state"] == "IN_USE"  # and stale
        cycle = governing_cycles(room.context(), [posting.posting_family_id], OPENED)[posting.posting_family_id]
        assert cycle.posting.availability_state == "HIDDEN"


def test_spots_count_unclaimed_seats_and_only_the_current_cycle(open_room):
    room = open_room()
    posting, unused = room.posting(), room.posting()
    room.contract(posting, room.seats[0], room.at(5))
    room.contract(posting, room.seats[0], room.at(12))
    room.contract(posting, room.seats[1], room.at(12))
    room.unclaim(room.seats[1])
    families = [posting.posting_family_id, unused.posting_family_id]

    assert spots_used(room.context(), governing_cycles(room.context(), families, room.at(5)), room.at(5)) == dict(zip(families, [1, 0]))
    assert spots_used(room.context(), governing_cycles(room.context(), families, room.at(12)), room.at(12)) == dict(zip(families, [2, 0]))


# --- states and actions --------------------------------------------------------

def _five_contracts(room):
    """Accepted January 5 and due January 11, by what happened to each."""
    contracts = {}
    for name in ("untouched", "submitted", "returned", "asked", "released"):
        posting = room.posting()
        contracts[name] = room.contract(posting, room.seats[0], room.at(5))
    room.event(contracts["submitted"], 1, "SUBMITTED", room.at(6), text="Done.")
    room.event(contracts["returned"], 1, "SUBMITTED", room.at(6), text="Done.")
    room.event(contracts["returned"], 2, "RETURNED", room.at(7), text="Again.")
    room.event(contracts["asked"], 1, "RELEASE_REQUESTED", room.at(6))
    room.release(posting, room.at(6))
    return contracts


@OTHER_CLASSES
def test_states_change_at_the_deadline_and_stay_in_their_class(open_room, other_key):
    room, other = open_room(), open_room(other_key)
    contracts = _five_contracts(room)
    ids = [c.id for c in contracts.values()]

    def states(of, at):
        found = _states(of.context(), ids, at)
        return {name: found[c.id].value for name, c in contracts.items() if c.id in found}

    assert states(room, temporal.shifted(room.at(11), seconds=-1)) == {
        "untouched": "ACTIVE", "submitted": "SUBMITTED", "returned": "REVISION_REQUIRED",
        "asked": "RELEASE_REQUESTED", "released": "RELEASED",
    }
    assert states(room, room.at(11)) == {
        "untouched": "DEFAULTED", "submitted": "SUBMITTED", "returned": "LAPSED",
        "asked": "RELEASED", "released": "RELEASED",
    }
    assert states(other, room.at(11)) == {}


@OTHER_CLASSES
def test_actions_follow_state_role_and_claim_and_stay_in_their_class(open_room, other_key):
    room, other = open_room(), open_room(other_key)
    contracts = _five_contracts(room)
    ids = [c.id for c in contracts.values()]
    untouched, submitted, released = (contracts[n].id for n in ("untouched", "submitted", "released"))

    student = allowed_actions(room.context(room.seats[0]), ids, room.at(8))
    # The default cutoff is two days: January 9 at 00:00.
    assert student[untouched] == {JobEvent.SUBMITTED, JobEvent.RELEASE_REQUESTED}
    assert student[submitted] == student[released] == frozenset()
    assert allowed_actions(room.context(room.seats[0]), [untouched], room.at(9)) == {
        untouched: {JobEvent.SUBMITTED}}

    def teacher(at):
        return allowed_actions(room.context(), ids, at)
    assert teacher(room.at(8))[submitted] == {
        JobEvent.ACCEPTED, JobEvent.REJECTED, JobEvent.RETURNED, JobEvent.TEACHER_RELEASED}
    assert teacher(room.at(11))[submitted] == {
        JobEvent.ACCEPTED, JobEvent.REJECTED, JobEvent.TEACHER_RELEASED}
    assert teacher(room.at(11))[untouched] == {JobEvent.DEPOSIT_REFUNDED}

    # Another student holds none of these; another class, the same teacher's included, has none.
    assert allowed_actions(room.context(room.seats[1]), ids, room.at(8)) == {}
    assert allowed_actions(other.context(), ids, room.at(8)) == {}
    room.unclaim(room.seats[0])
    # DOM-JOB-001 §X.4: absent, so not even their number shows. Their spots stay used (§VIII.2).
    assert teacher(room.at(8)) == {}


@pytest.mark.parametrize("changed", [{"actor_role": "sysadmin"}, {"user_id": None}], ids=["role", "not the owner"])
def test_only_a_student_or_the_owning_teacher_acts(open_room, changed):
    room = open_room()
    contract = room.contract(room.posting(), room.seats[0], room.at(5))
    with pytest.raises(ContextForbidden):
        allowed_actions(replace(room.context(), **changed), [contract.id], room.at(6))


# --- settlement ----------------------------------------------------------------

def test_a_return_falls_due_at_the_deadline_or_the_release_decision(open_room):
    room = open_room()
    contracts = _five_contracts(room)

    def due(at):
        ids = contracts_due_return(_scheduled(room), at)
        return [name for name, c in contracts.items() if c.id in ids]

    assert due(temporal.shifted(room.at(6), seconds=-1)) == []
    assert due(temporal.shifted(room.at(11), seconds=-1)) == ["released"]
    assert due(room.at(11)) == ["returned", "asked", "released"]


def test_a_return_is_not_due_twice_nor_after_a_teacher_decided_nor_without_a_deposit(open_room):
    room = open_room()
    paid, decided, free = room.posting(), room.posting(), room.posting(deposit_cents=0)
    returned, kept, nothing, owed = (
        room.contract(posting, room.seats[n], room.at(5))
        for posting, n in ((paid, 0), (decided, 0), (free, 0), (paid, 1))
    )
    for contract in (returned, kept, nothing, owed):
        room.event(contract, 1, "RELEASE_REQUESTED", room.at(6))
    room.event(kept, 2, "RELEASE_ADJUDICATED", room.at(7), amount_cents=0)
    assert contracts_due_return(_scheduled(room), room.at(11)) == [returned.id, owed.id]

    # Another contract's return, and this contract's payout, are not this contract's return.
    room.money(room.seats[0], "2.00", type="job_deposit_return", correlation_id=returned.correlation_id)
    room.money(room.seats[1], "10.00", type="job_payout", correlation_id=owed.correlation_id)
    assert contracts_due_return(_scheduled(room), room.at(11)) == [owed.id]


@OTHER_CLASSES
def test_an_unclaimed_seats_return_waits_and_no_class_sees_anothers(open_room, other_key):
    room, other = open_room(), open_room(other_key)
    contract = room.contract(room.posting(), room.seats[0], room.at(5))
    room.event(contract, 1, "RELEASE_REQUESTED", room.at(6))
    assert contracts_due_return(_scheduled(other), room.at(11)) == []
    user_id = db.session.get(Seat, room.seats[0]).user_id
    room.unclaim(room.seats[0])
    assert contracts_due_return(_scheduled(room), room.at(11)) == []
    room._save(lambda: db.session.execute(db.text(
        "UPDATE seats SET user_id = :user, claimed_at = :at WHERE id = :seat"),
        {"user": user_id, "at": room.at(12), "seat": room.seats[0]}))
    assert contracts_due_return(_scheduled(room), room.at(12)) == [contract.id]


# --- allowance -----------------------------------------------------------------

def _limits(room, *instants):
    return [allowance_position(room.context(room.seats[0]), at).limit_cents for at in instants]


def test_the_allowance_is_cwi_times_percent_times_calendar_weeks(open_room):
    room = open_room()
    room.engine(OPENED, jobs_allowance_rate=1)
    position = allowance_position(room.context(room.seats[0]), room.at(5))
    assert position == AllowancePosition(AllowanceStatus.LIMITED, (OPENED, room.at(11)), 0, 30000)
    # Four days to the first payday, then whole weeks, one of them with a clock change.
    assert _limits(room, room.at(11), room.at(15), room.at(14, month=3)) == [17143, 30000, 30000]


def test_the_first_choice_applies_at_once_and_later_changes_wait_for_the_next_period(open_room):
    room = open_room()
    room.engine(room.at(6, 10), jobs_allowance_rate=1)                                   # first choice
    room.engine(room.at(7), jobs_allowance_rate=2)                                       # another allowance
    room.engine(room.at(8), jobs_allowance_rate=2, expected_weekly_hours=20)             # another CWI

    just_before = allowance_position(room.context(room.seats[0]), temporal.shifted(room.at(6, 10), seconds=-1))
    assert (just_before.status, just_before.limit_cents) == (AllowanceStatus.NOT_CHOSEN, None)
    # $300 over seven days, then $600 at 200% over the four days to the first payday.
    assert _limits(room, room.at(6, 10), room.at(8), temporal.shifted(room.at(11), seconds=-1)) == [30000] * 3
    assert _limits(room, room.at(11)) == [68571]


def test_a_choice_recorded_for_later_is_not_a_choice_yet(open_room):
    room = open_room()
    room.engine(room.at(20), jobs_allowance_mode="NO_LIMIT")
    status = [allowance_position(room.context(room.seats[0]), at).status for at in (room.at(19), room.at(20))]
    assert status == [AllowanceStatus.NOT_CHOSEN, AllowanceStatus.NO_LIMIT]


def test_the_answers_without_a_limit_stay_apart(open_room):
    room = open_room()
    room.contract(room.posting(), room.seats[0], room.at(5))
    period = (OPENED, room.at(11))
    not_chosen = allowance_position(room.context(room.seats[0]), room.at(5))
    assert (not_chosen, not_chosen.left_cents) == (AllowancePosition(AllowanceStatus.NOT_CHOSEN, period, 1000), 0)

    room.engine(OPENED, jobs_allowance_mode="NO_LIMIT", expected_weekly_hours=None)  # needs no CWI
    no_limit = allowance_position(room.context(room.seats[0]), room.at(5))
    assert (no_limit, no_limit.left_cents) == (AllowancePosition(AllowanceStatus.NO_LIMIT, period, 1000), None)

    room.engine(OPENED, jobs_allowance_rate=1, expected_weekly_hours=None)
    no_cwi = allowance_position(room.context(room.seats[0]), room.at(5))
    assert (no_cwi, no_cwi.left_cents) == (AllowancePosition(AllowanceStatus.NO_CWI, period, 1000), 0)


@pytest.mark.parametrize("choice", [{"jobs_allowance_rate": 1}, {"jobs_allowance_mode": "NO_LIMIT"}])
def test_without_a_payroll_setting_there_is_no_period(open_room, choice):
    room = open_room(payroll=False)
    assert allowance_position(room.context(room.seats[0]), room.at(5)).status == AllowanceStatus.NOT_CHOSEN
    room.engine(OPENED, **choice)
    position = allowance_position(room.context(room.seats[0]), room.at(5))
    assert (position, position.left_cents) == (AllowancePosition(AllowanceStatus.NO_PERIOD, None, 0), 0)


@OTHER_CLASSES
def test_only_this_seats_acceptances_in_this_period_use_its_allowance(open_room, other_key):
    room, other = open_room(), open_room(other_key)
    for class_room in (room, other):
        class_room.engine(OPENED, jobs_allowance_rate=1)
    posting, edited = room.posting(payout_cents=1000), room.posting(payout_cents=700)
    rejected = room.contract(posting, room.seats[0], OPENED)
    room.event(rejected, 1, "SUBMITTED", room.at(5), text="Done.")
    room.event(rejected, 2, "REJECTED", room.at(6), text="No.")
    room.contract(edited, room.seats[0], room.at(10))
    room.contract(posting, room.seats[0], room.at(11))
    room.contract(posting, room.seats[1], room.at(5))

    def used(context, at):
        return allowance_position(context, at).used_cents

    assert used(room.context(room.seats[0]), room.at(10)) == 1700  # a rejection gives nothing back
    assert used(room.context(room.seats[0]), room.at(11)) == 1000
    assert used(room.context(room.seats[1]), room.at(5)) == 1000
    with pytest.raises(ContextForbidden):
        used(replace(room.context(room.seats[0]), class_id=other.class_id), room.at(5))


# --- acceptance ----------------------------------------------------------------

@pytest.fixture
def ready(open_room, jobs_on):
    """A class where the first Seat, holding $20.00 in checking, passes every gate."""
    room = open_room()
    room.engine(OPENED, jobs_allowance_mode="NO_LIMIT")
    room.money(room.seats[0], "20.00")
    jobs_on(room.class_id)
    return room


def _check(room, posting, at=None, *, context=None, acknowledged=False):
    family = posting.posting_family_id
    return acceptance_checks(
        context or room.context(room.seats[0]), [family], at or room.at(12), no_release_acknowledged=acknowledged,
    )[family]


def test_every_gate_is_answered_in_order_and_passes(ready):
    check = _check(ready, ready.posting())
    assert list(check.gates.items()) == [(gate, True) for gate in Gate]
    assert check.blocked_by is None
    assert (check.cycle.cycle_start, check.cycle.deadline_at) == (date(2027, 1, 11), ready.at(18))


def test_the_first_failing_gate_blocks(ready):
    ready.engine(OPENED)  # no allowance chosen
    check = _check(ready, ready.posting(availability_state="HIDDEN"))
    failing = [gate for gate, passes in check.gates.items() if not passes]
    assert failing == [Gate.JOBS_READY, Gate.POSTING_OPEN, Gate.WITHIN_ALLOWANCE]
    assert check.blocked_by == Gate.JOBS_READY


def test_no_class_passes_the_first_gate_until_jobs_can_be_enabled(open_room):
    """The real feature read: a ``jobs`` row cannot exist before plan step 10."""
    room = open_room()
    room.engine(OPENED, jobs_allowance_mode="NO_LIMIT")
    room.money(room.seats[0], "20.00")
    check = _check(room, room.posting())
    assert [gate for gate, passes in check.gates.items() if not passes] == [Gate.JOBS_READY]


def test_jobs_on_in_one_class_does_not_open_another(ready, open_room):
    other = open_room("ap_csp_p3")
    other.engine(OPENED, jobs_allowance_mode="NO_LIMIT")
    other.money(other.seats[0], "20.00")
    assert _check(other, other.posting()).blocked_by == Gate.JOBS_READY


@OTHER_CLASSES
def test_a_seat_or_posting_of_another_class_cannot_accept(ready, open_room, other_key):
    other = open_room(other_key)
    posting = ready.posting()
    assert acceptance_checks(
        ready.context(ready.seats[0]), [other.posting().posting_family_id], ready.at(12),
        no_release_acknowledged=False) == {}
    with pytest.raises(ContextForbidden):
        _check(ready, posting, context=replace(other.context(other.seats[0]), class_id=ready.class_id))


def test_a_one_time_posting_closes_at_its_deadline(ready):
    posting = ready.posting(is_repeating=False, deadline_at=ready.at(13, 9))
    assert _check(ready, posting, temporal.shifted(ready.at(13, 9), seconds=-1), acknowledged=True).blocked_by is None
    assert _check(ready, posting, ready.at(13, 9), acknowledged=True).blocked_by == Gate.POSTING_OPEN


def test_the_last_spot_and_a_second_acceptance_are_refused(ready):
    posting = ready.posting(spots=2)
    ready.contract(posting, ready.seats[1], ready.at(12))
    assert _check(ready, posting).blocked_by is None
    ready.contract(posting, ready.seats[0], ready.at(12))
    check = _check(ready, posting)
    assert [gate for gate, passes in check.gates.items() if not passes] == [Gate.SPOT_LEFT, Gate.NOT_ACCEPTED_THIS_CYCLE]
    assert _check(ready, posting, ready.at(18)).blocked_by is None


def test_the_contract_limit_in_force_now_counts_active_and_returned_work_only(ready):
    ready.engine(ready.at(12, 8), jobs_allowance_mode="NO_LIMIT", jobs_contract_limit=1)
    submitted = ready.contract(ready.posting(), ready.seats[0], ready.at(11))
    ready.event(submitted, 1, "SUBMITTED", ready.at(11, 9), text="Done.")
    wanted = ready.posting()
    assert _check(ready, wanted, ready.at(12, 8)).blocked_by is None
    ready.event(submitted, 2, "RETURNED", ready.at(12, 9), text="Again.")
    assert _check(ready, wanted, temporal.shifted(ready.at(12, 8), seconds=-1)).blocked_by is None
    assert _check(ready, wanted, ready.at(12, 9)).blocked_by == Gate.BELOW_CONTRACT_LIMIT


def test_the_payout_must_fit_what_is_left_of_the_allowance(ready):
    ready.engine(OPENED, jobs_allowance_rate=1)  # $300.00 for the week of January 15
    ready.contract(ready.posting(payout_cents=29000), ready.seats[0], ready.at(15))
    assert _check(ready, ready.posting(payout_cents=1000), ready.at(15)).blocked_by is None
    assert _check(ready, ready.posting(payout_cents=1001), ready.at(15)).blocked_by == Gate.WITHIN_ALLOWANCE


def test_quota_and_cooldown_hold_across_an_edit(ready):
    capped = ready.posting(acceptance_quota=1, spots=5)
    rested = ready.posting(cooldown_cycles=1, spots=5)
    for posting in (capped, rested):
        ready.contract(posting, ready.seats[0], ready.at(17))  # Sunday: the week of the 11th, the period of the 15th
        ready.posting(ready.at(17, 9), posting_family_id=posting.posting_family_id, spots=5, payout_cents=2000,
                      acceptance_quota=posting.acceptance_quota, cooldown_cycles=posting.cooldown_cycles)
    assert _check(ready, capped, ready.at(18)).blocked_by == Gate.WITHIN_QUOTA
    assert _check(ready, capped, ready.at(22), acknowledged=True).blocked_by is None
    assert _check(ready, rested, ready.at(18)).blocked_by == Gate.COOLDOWN_PASSED
    assert _check(ready, rested, ready.at(25)).blocked_by is None


def test_SPEC_ECON_003__the_recorded_cooldown_governs_not_the_recommended_one(ready):
    ready.engine(OPENED, jobs_allowance_rate=5)
    # At CWI $300 the recommended payout is $150: guidance would give $290 a cooldown and $10 none.
    generous = ready.posting(payout_cents=29000, cooldown_cycles=0, spots=5)
    modest = ready.posting(payout_cents=1000, cooldown_cycles=1, spots=5)
    for posting in (generous, modest):
        ready.contract(posting, ready.seats[0], ready.at(17))
    assert _check(ready, generous, ready.at(18)).blocked_by is None
    assert _check(ready, modest, ready.at(18)).blocked_by == Gate.COOLDOWN_PASSED


def test_rejections_in_this_period_end_eligibility_until_the_next(ready):
    rejected = ready.contract(ready.posting(), ready.seats[0], ready.at(15))
    ready.event(rejected, 1, "SUBMITTED", ready.at(16), text="Done.")
    ready.event(rejected, 2, "REJECTED", ready.at(19), text="No.")
    strict = ready.posting(rejection_limit=1)
    assert _check(ready, strict, temporal.shifted(ready.at(19), seconds=-1)).blocked_by is None
    assert _check(ready, strict, ready.at(19)).blocked_by == Gate.ELIGIBLE
    assert _check(ready, strict, ready.at(22)).blocked_by is None


def test_a_closed_release_window_needs_acknowledgment(ready):
    posting = ready.posting()  # due January 18; release closes two days earlier
    assert _check(ready, posting, temporal.shifted(ready.at(16), seconds=-1)).blocked_by is None
    assert _check(ready, posting, ready.at(16)).blocked_by == Gate.CLOSED_RELEASE_ACKNOWLEDGED
    assert _check(ready, posting, ready.at(16), acknowledged=True).blocked_by is None


@pytest.mark.parametrize("protection, savings, deposit, affordable", [
    (False, "50.00", 2000, True),
    (False, "50.00", 2001, False),
    (True, "5.00", 2500, True),    # savings covers the whole shortfall
    (True, "4.99", 2500, False),   # never a part of it
])
def test_the_ledger_decides_whether_a_deposit_is_affordable(ready, protection, savings, deposit, affordable):
    ready.engine(OPENED, jobs_allowance_mode="NO_LIMIT", overdraft_protection_enabled=protection)
    ready.money(ready.seats[0], savings, account_type="savings")
    check = _check(ready, ready.posting(payout_cents=5000, deposit_cents=deposit))
    assert check.blocked_by == (None if affordable else Gate.DEPOSIT_AFFORDABLE)


def test_a_posting_without_a_deposit_is_affordable_below_zero(ready):
    ready.money(ready.seats[0], "-30.00")
    assert _check(ready, ready.posting(deposit_cents=0)).blocked_by is None
    assert _check(ready, ready.posting(deposit_cents=100)).blocked_by == Gate.DEPOSIT_AFFORDABLE


def test_each_deposit_is_judged_as_if_accepted_alone(ready):
    """The first Seat holds $20.00: either $15.00 deposit fits, though not both."""
    postings = [ready.posting(payout_cents=5000, deposit_cents=cents) for cents in (0, 1500, 1500, 2000, 2001)]
    checks = acceptance_checks(
        ready.context(ready.seats[0]), [p.posting_family_id for p in postings], ready.at(12),
        no_release_acknowledged=False)
    assert [checks[p.posting_family_id].gates[Gate.DEPOSIT_AFFORDABLE] for p in postings] == [
        True, True, True, True, False]


def test_an_acceptance_counts_from_its_own_instant(ready):
    """One spot, a contract limit of one, and the same cycle: a later acceptance blocks nothing earlier."""
    ready.engine(OPENED, jobs_allowance_mode="NO_LIMIT", jobs_contract_limit=1)
    posting = ready.posting(spots=1)
    contract = ready.contract(posting, ready.seats[0], ready.at(13))
    before = temporal.shifted(ready.at(13), seconds=-1)
    limited = (Gate.SPOT_LEFT, Gate.NOT_ACCEPTED_THIS_CYCLE, Gate.BELOW_CONTRACT_LIMIT)
    assert [_check(ready, posting, before).gates[gate] for gate in limited] == [True] * 3
    assert [_check(ready, posting, ready.at(13)).gates[gate] for gate in limited] == [False] * 3

    student = ready.context(ready.seats[0])
    assert student_contract_history(student, before) == allowed_actions(student, [contract.id], before) == {}
    assert contract.id in student_contract_history(student, ready.at(13))
    assert allowed_actions(student, [contract.id], ready.at(13))[contract.id]


@pytest.mark.parametrize("who", ["a past claimant", "the unclaimed Seat's", "nobody", "the teacher"])
def test_DOM_JOB_001_XI4__only_the_current_claimant_reads_anything_of_the_seat(ready, who):
    posting = ready.posting()
    contract = ready.contract(posting, ready.seats[0], ready.at(5))
    family, holder = posting.posting_family_id, ready.context(ready.seats[0])
    context = {
        "a past claimant": replace(holder, user_id=ready.context(ready.seats[1]).user_id),
        "the unclaimed Seat's": holder,
        "nobody": replace(holder, user_id=None),
        "the teacher": replace(ready.context(), seat_id=holder.seat_id),
    }[who]
    if who == "the unclaimed Seat's":
        ready.unclaim(ready.seats[0])
    if who != "the teacher":  # the teacher's own answers are tested apart
        assert student_contract_history(context, ready.at(6)) == {}
        assert allowed_actions(context, [contract.id], ready.at(6)) == {}

    for read in (
        lambda: allowance_position(context, ready.at(12)),
        lambda: acceptance_checks(
            context, [family], ready.at(12), no_release_acknowledged=False),
    ):
        with _statements() as seen, pytest.raises(ContextForbidden):
            read()
        # Refused before anything of the Seat, its contracts or its money is read.
        assert not [s for s in seen if "job_" in s or "ledger_" in s]


# --- purity and cost -----------------------------------------------------------

@contextmanager
def _statements():
    seen = []

    def record(conn, cursor, statement, *_):
        seen.append(statement)

    sa_event.listen(db.engine, "before_cursor_execute", record)
    try:
        yield seen
    finally:
        sa_event.remove(db.engine, "before_cursor_execute", record)


READS = {
    "cycles": lambda r, families, ids: governing_cycles(r.context(), families, r.at(12)),
    "spots": lambda r, families, ids: spots_used(r.context(), governing_cycles(r.context(), families, r.at(12)), r.at(12)),
    "states": lambda r, families, ids: _states(r.context(), ids, r.at(12)),
    "actions": lambda r, families, ids: allowed_actions(r.context(), ids, r.at(12)),
    "due": lambda r, families, ids: contracts_due_return(_scheduled(r), r.at(12)),
    "allowance": lambda r, families, ids: allowance_position(r.context(r.seats[0]), r.at(12)),
    "acceptance": lambda r, families, ids: acceptance_checks(
        r.context(r.seats[0]), families, r.at(12), no_release_acknowledged=False),
    "student history": lambda r, families, ids: student_contract_history(r.context(r.seats[0]), r.at(12)),
    "teacher history": lambda r, families, ids: teacher_contract_history(r.context(), ids[0], r.at(12)),
}


@pytest.mark.parametrize("read", READS)
def test_INV_ARC_007__a_read_only_selects_and_costs_the_same_for_a_longer_list(ready, read):
    ready.engine(OPENED, jobs_allowance_rate=1)
    families, ids = [], []

    def add():
        posting = ready.posting(deposit_cents=100 * (len(families) + 1))  # a different deposit each time
        contract = ready.contract(posting, ready.seats[0], ready.at(5))
        ready.event(contract, 1, "SUBMITTED", ready.at(6), text="Done.")
        ready.event(contract, 2, "RETURNED", ready.at(7), text="Again.")
        families.append(posting.posting_family_id)
        ids.append(contract.id)

    def run():
        db.session.expire_all()
        with _statements() as seen:
            READS[read](ready, families, ids)
        assert seen and all(statement.lstrip().startswith("SELECT") for statement in seen)
        assert not (db.session.new or db.session.dirty or db.session.deleted)
        return len(seen)

    add()
    alone = run()
    add()
    add()
    assert run() == alone


@pytest.mark.parametrize("read", READS)
def test_FEAT_JOB_001__no_read_consults_the_clock(ready, read):
    """The caller's instant decides everything, down to what other domains are asked."""
    ready.engine(OPENED, jobs_allowance_rate=1)
    posting = ready.posting(deposit_cents=500)
    contract = ready.contract(posting, ready.seats[0], ready.at(5))
    ready.event(contract, 1, "SUBMITTED", ready.at(6), text="Done.")
    room = SimpleNamespace(
        class_id=ready.class_id, seats=ready.seats, at=lambda day, _at=ready.at(12): _at, context=ready.context)
    with patch("app.utils.canonical_temporal_resolver.utc_now", side_effect=AssertionError("read the clock")):
        READS[read](room, [posting.posting_family_id], [contract.id])
