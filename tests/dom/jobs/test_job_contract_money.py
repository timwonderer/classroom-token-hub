"""DOM-JOB-001 §VI.4, §VI.6, §X.3 and FEAT-JOB-001 §VIII: what is owed, and by whom it is decided."""

from datetime import date
from types import SimpleNamespace

import pytest

from app.services.jobs.contract_money import (
    MoneyOwed,
    is_lawful_deposit,
    is_lawful_partial_return,
    is_lawful_payout,
    is_lawful_reduced_payout,
    money_owed,
    provenance_failure,
    settlement_return_cents,
)

POSTING = SimpleNamespace(payout_cents=1000, deposit_cents=500)


@pytest.mark.parametrize("payout, lawful", [
    (99, False), (100, True), (0, False), (-100, False), (100.0, False), (None, False), (True, False)])
def test_payout_limit(payout, lawful):
    assert is_lawful_payout(payout) is lawful


@pytest.mark.parametrize("deposit, lawful", [
    (0, True), (1, False), (99, False), (100, True), (1000, True), (1001, False), (-1, False), (500.0, False)])
def test_deposit_limits(deposit, lawful):
    assert is_lawful_deposit(deposit, 1000) is lawful


@pytest.mark.parametrize("amount, lawful", [(0, False), (99, False), (100, True), (499, True), (500, False)])
def test_partial_return_limits(amount, lawful):
    assert is_lawful_partial_return(amount, 500) is lawful


@pytest.mark.parametrize("amount, lawful", [(0, False), (99, False), (100, True), (999, True), (1000, False)])
def test_reduced_payout_limits(amount, lawful):
    assert is_lawful_reduced_payout(amount, 1000) is lawful


@pytest.mark.parametrize("action, amount, payout, deposit_return", [
    ("SUBMITTED", None, 0, 0),
    ("RETURNED", None, 0, 0),
    ("RELEASE_REQUESTED", None, 0, 0),
    ("RELEASE_WITHDRAWN", None, 0, 0),
    ("ACCEPTED", 1000, 1000, 500),
    ("ACCEPTED", 100, 100, 500),
    ("REJECTED", None, 0, 0),
    ("RELEASE_ADJUDICATED", 500, 0, 500),
    ("RELEASE_ADJUDICATED", 100, 0, 100),
    ("RELEASE_ADJUDICATED", 0, 0, 0),
    ("TEACHER_RELEASED", None, 0, 500),
    ("DEPOSIT_REFUNDED", None, 0, 500),
])
def test_each_transition_owes_what_the_table_gives(action, amount, payout, deposit_return):
    assert money_owed(action, POSTING, amount) == MoneyOwed(payout, deposit_return)


@pytest.mark.parametrize("action, amount", [
    ("ACCEPTED", None), ("ACCEPTED", 0), ("ACCEPTED", 99), ("ACCEPTED", 1001), ("ACCEPTED", 1000.0),
    ("RELEASE_ADJUDICATED", None), ("RELEASE_ADJUDICATED", 99), ("RELEASE_ADJUDICATED", 501),
    ("RELEASE_ADJUDICATED", -1),
    # A partial return exists only through adjudication.
    ("TEACHER_RELEASED", 100), ("DEPOSIT_REFUNDED", 100), ("REJECTED", 100),
])
def test_an_unlawful_amount_is_refused(action, amount):
    with pytest.raises(ValueError):
        money_owed(action, POSTING, amount)


# --- Settlement ---------------------------------------------------------------

DUE_ON, AFTER = date(2026, 9, 21), date(2026, 9, 22)
RETURNED = ("SUBMITTED", "RETURNED")


def _settles(jobs, types=(), *, on=AFTER, release_on=None, deposit=500):
    events = jobs.events(*[(t, jobs.at(date(2026, 9, 15), 9 + n)) for n, t in enumerate(types)])
    return settlement_return_cents(
        jobs.context, jobs.contract(deadline_at=jobs.at(DUE_ON)), jobs.posting(deposit_cents=deposit), events,
        jobs.release(jobs.at(release_on)) if release_on else None, jobs.at(on))


@pytest.mark.parametrize("types, on, release_on, owed", [
    (RETURNED, AFTER, None, 500),                               # LAPSED
    (RETURNED, DUE_ON, None, 500),                              # from the deadline instant
    (RETURNED, date(2026, 9, 20), None, 0),                     # still REVISION_REQUIRED
    (("RELEASE_REQUESTED",), AFTER, None, 500),                 # released by the deadline
    ((), date(2026, 9, 18), date(2026, 9, 17), 500),            # released with the family
    ((), date(2026, 9, 16), date(2026, 9, 17), 0),              # not released yet
    ((), AFTER, None, 0),                                       # DEFAULTED: forfeited
    (("SUBMITTED",), AFTER, None, 0),                           # held until review
    (("SUBMITTED", "REJECTED"), AFTER, None, 0),
    (("SUBMITTED", "ACCEPTED"), AFTER, None, 0),
    (("RELEASE_REQUESTED", "RELEASE_ADJUDICATED"), AFTER, None, 0),  # RELEASED, but the teacher decided
    (("TEACHER_RELEASED",), AFTER, None, 0),
])
def test_settlement_owes_only_what_time_or_a_family_release_decided(jobs, types, on, release_on, owed):
    assert _settles(jobs, types, on=on, release_on=release_on) == owed


def test_settlement_owes_nothing_without_a_deposit(jobs):
    assert _settles(jobs, RETURNED, deposit=0) == 0


# --- provenance ----------------------------------------------------------------

@pytest.mark.parametrize("changed", [None, "job_deposit", "job_payout", "job_deposit_return"])
def test_DOM_JOB_001_XII4__deposit_payout_and_return_carry_the_contract_correlation(changed):
    """The write guard refuses such a row, so the rule is proven on rows rather than through the Ledger.

    The savings-to-checking legs keep their own correlation in every case.
    """
    contract = SimpleNamespace(id=7, class_id="class", seat_id=3, correlation_id="corr_contract")
    posting = SimpleNamespace(deposit_cents=500)

    def row(kind, key, cents, correlation="corr_contract", **columns):
        return SimpleNamespace(**{
            "id": 1, "class_id": "class", "seat_id": 3, "target_seat_id": 3, "type": kind, "idempotency_key": key,
            "amount_cents": cents, "account_type": "checking", "original_transaction_id": None,
            "correlation_id": "corr_other" if kind == changed else correlation, **columns})

    effects = [
        row("Withdrawal", "job-deposit:7", -200, "corr_funding", account_type="savings"),
        row("Deposit", "job-deposit:7", 200, "corr_funding"),
        row("job_deposit", "job-deposit:7", -500, id=9),
        row("job_payout", "job-payout:7", 1000),
        row("job_deposit_return", "job-return:7:9", 500, original_transaction_id=9),
    ]
    accepted = SimpleNamespace(event_type="ACCEPTED", amount_cents=1000)
    assert provenance_failure(contract, [accepted], posting, effects) == (changed and "CORRELATION_MISMATCH")
