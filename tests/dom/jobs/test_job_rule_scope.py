"""The Jobs rules decide inside the established context and at the instant given.

INV-JOB-001, INV-CORE-000 §III.1 and FEAT-JOB-001 §VI.2: rows of another class,
Seat or contract are refused, and no rule reads the clock.
"""

from datetime import date
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app.services.context_resolver import ContextMismatch
from app.services.jobs.acceptance import (
    acceptance_rules,
    cooldown_end,
    count_contracts_held,
    count_quota_used,
    count_spots_used,
    eligibility_counts,
    sum_allowance_used_cents,
)
from app.services.jobs.contract_actions import open_transitions
from app.services.jobs.contract_money import settlement_return_cents
from app.services.jobs.contract_state import ContractState, contract_state
from app.services.jobs.cycles import posting_cycle, release_cutoff_at
from app.utils.canonical_temporal_resolver import SYSTEM_LEVEL_EVALUATION, canonical_temporal_resolver

WEEK = date(2026, 9, 14)


@pytest.fixture
def rows(jobs):
    """One contract with everything a rule may read about it, all lawful."""
    at, period = jobs.at(date(2026, 9, 17)), (jobs.at(WEEK), jobs.at(date(2026, 9, 28)))
    return SimpleNamespace(
        context=jobs.context, at=at, period=period, cycle_start=WEEK,
        contract=jobs.contract(cycle_start=WEEK, accepted_at=jobs.at(WEEK, 9), deadline_at=jobs.at(date(2026, 9, 21))),
        posting=jobs.posting(created_at=jobs.at(date(2026, 9, 1)), cooldown_cycles=1),
        events=jobs.events(("SUBMITTED", jobs.at(date(2026, 9, 15), 9))),
        release=jobs.release(jobs.at(date(2026, 9, 16))),
    )


def _acceptance_rules(r):
    cycle = SimpleNamespace(posting=r.posting, cycle_start=r.cycle_start, deadline_at=r.contract.deadline_at)
    return acceptance_rules(
        r.context, cycle, r.at, spots_used=0, accepted_this_cycle=False, contracts_held=0, contract_limit=None,
        allowance_left_cents=None, quota_used=0, cooldown_ends_at=r.at, eligible=True, no_release_acknowledged=False)


# Each rule, and which of the rows it decides on.
RULES = {
    "state": (lambda r: contract_state(r.context, r.contract, r.events, r.release, r.at),
              {"contract", "events", "release"}),
    "transitions": (lambda r: open_transitions(r.context, r.contract, r.posting, r.events, r.release, r.at),
                    {"contract", "events", "release", "posting"}),
    "settlement": (lambda r: settlement_return_cents(r.context, r.contract, r.posting, r.events, r.release, r.at),
                   {"contract", "events", "release", "posting"}),
    "cycle": (lambda r: posting_cycle(r.context, [r.posting], r.at), {"posting"}),
    "cutoff": (lambda r: release_cutoff_at(r.context, r.posting, r.contract.deadline_at, r.at), {"posting"}),
    "spots": (lambda r: count_spots_used(r.context, [r.contract], "family", WEEK), {"contract"}),
    "held": (lambda r: count_contracts_held(r.context, [r.contract], {1: ContractState.ACTIVE}), {"contract"}),
    "allowance": (lambda r: sum_allowance_used_cents(r.context, [r.contract], {"v1": r.posting}, r.period, r.at),
                  {"contract", "posting"}),
    "quota": (lambda r: count_quota_used(r.context, [r.contract], "family", r.period, r.at), {"contract"}),
    "cooldown": (lambda r: cooldown_end(r.context, [r.contract], r.posting, r.at), {"contract", "posting"}),
    "eligibility": (lambda r: eligibility_counts(r.context, [r.contract], {1: r.events}, r.period, r.at),
                    {"contract", "events"}),
    "acceptance": (_acceptance_rules, {"posting"}),
}


def _changed(rows, name, **columns):
    row = getattr(rows, name)
    for target in row if isinstance(row, list) else [row]:
        vars(target).update(columns)
    return rows


@pytest.mark.parametrize("rule, row", [(rule, row) for rule, (_, read) in RULES.items() for row in sorted(read)])
def test_INV_JOB_001__a_rule_refuses_a_row_of_another_class(rows, rule, row):
    evaluate = RULES[rule][0]
    evaluate(rows)  # lawful until the row changes class
    with pytest.raises(ContextMismatch):
        evaluate(_changed(rows, row, class_id="another-class"))


@pytest.mark.parametrize("rule", ["held", "allowance", "quota", "cooldown", "eligibility"])
def test_a_rule_about_one_seat_refuses_a_contract_of_another(rows, rule):
    with pytest.raises(ContextMismatch):
        RULES[rule][0](_changed(rows, "contract", seat_id=rows.context.seat_id + 1))


def test_spots_count_every_seat(rows):
    assert RULES["spots"][0](_changed(rows, "contract", seat_id=rows.context.seat_id + 1)) == 1


OTHERS = {"events": {"contract_id": 2}, "release": {"posting_family_id": "other"}, "posting": {"policy_uuid": "v2"}}


# INV-JOB-006: the posting is the exact version accepted, not a later one of the same class and family.
@pytest.mark.parametrize("rule, row", [
    *[(rule, row) for rule in ("transitions", "settlement") for row in OTHERS],
    ("allowance", "posting"), ("eligibility", "events")])
def test_INV_JOB_006__a_contract_is_judged_by_its_own_rows_only(rows, rule, row):
    RULES[rule][0](rows)  # lawful until the row is swapped
    with pytest.raises(ContextMismatch):
        RULES[rule][0](_changed(rows, row, **OTHERS[row]))


@pytest.mark.parametrize("rule", RULES)
@pytest.mark.parametrize("variant", [
    {}, {"job_type": "SPECIAL_PROJECT"}, {"job_type": "SIDE_GIG", "release_cutoff_days": None},
    {"is_repeating": False},
], ids=["weekly", "monthly", "daily", "one-time"])
def test_FEAT_JOB_001__no_rule_reads_the_clock(rows, rule, variant):
    _changed(rows, "posting", **variant)
    with patch("app.utils.canonical_temporal_resolver.utc_now", side_effect=AssertionError("read the clock")):
        # The guard itself works: a call without a reference instant is caught.
        with pytest.raises(AssertionError, match="read the clock"):
            canonical_temporal_resolver(
                SYSTEM_LEVEL_EVALUATION, primitive="later_than", candidate=rows.at, reference=rows.at)
        RULES[rule][0](rows)
        rows.events = []  # the branches submitted work does not reach
        RULES[rule][0](rows)
        rows.release = None
        RULES[rule][0](rows)
