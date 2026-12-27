"""What a contract may cost and what each outcome owes, in integer cents.

DOM-JOB-001 §VI.4, §VI.6, §X.3, §XII.4; FEAT-JOB-001 §VIII.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from app.services.jobs.contract_state import TERMINAL_EVENT_STATES, ContractState, JobEvent, contract_state
from app.services.jobs.scope import require_contract_rows

MINIMUM_CENTS = 100


@dataclass(frozen=True)
class MoneyOwed:
    payout_cents: int = 0
    deposit_return_cents: int = 0


def _is_whole_cents(amount) -> bool:
    return isinstance(amount, int) and not isinstance(amount, bool)


def is_lawful_payout(payout_cents) -> bool:
    return _is_whole_cents(payout_cents) and payout_cents >= MINIMUM_CENTS


def is_lawful_deposit(deposit_cents, payout_cents) -> bool:
    return _is_whole_cents(deposit_cents) and (
        deposit_cents == 0 or MINIMUM_CENTS <= deposit_cents <= payout_cents
    )


def is_lawful_partial_return(return_cents, deposit_cents) -> bool:
    return _is_whole_cents(return_cents) and MINIMUM_CENTS <= return_cents < deposit_cents


def is_lawful_reduced_payout(amount_cents, payout_cents) -> bool:
    return _is_whole_cents(amount_cents) and MINIMUM_CENTS <= amount_cents < payout_cents


def money_owed(action, posting, amount_cents=None) -> MoneyOwed:
    """What a command recording ``action`` must post in its own transaction.

    ``amount_cents`` is the teacher's figure: the payout for ``ACCEPTED``, the
    deposit returned for ``RELEASE_ADJUDICATED``. No other action takes one.
    """
    if action == JobEvent.ACCEPTED:
        if not _is_whole_cents(amount_cents) or (
            amount_cents != posting.payout_cents
            and not is_lawful_reduced_payout(amount_cents, posting.payout_cents)
        ):
            raise ValueError("The payout must be the advertised payout or a lawful reduced payout.")
        return MoneyOwed(payout_cents=amount_cents, deposit_return_cents=posting.deposit_cents)
    if action == JobEvent.RELEASE_ADJUDICATED:
        if not _is_whole_cents(amount_cents) or (
            amount_cents not in (0, posting.deposit_cents)
            and not is_lawful_partial_return(amount_cents, posting.deposit_cents)
        ):
            raise ValueError("The deposit return must be none, all, or a lawful part of the deposit.")
        return MoneyOwed(deposit_return_cents=amount_cents)
    if amount_cents is not None:
        raise ValueError("This action takes no amount.")
    if action in (JobEvent.TEACHER_RELEASED, JobEvent.DEPOSIT_REFUNDED):
        return MoneyOwed(deposit_return_cents=posting.deposit_cents)
    return MoneyOwed()


def settlement_return_cents(context, contract, posting, events, release, at) -> int:
    """The deposit return the contract's own records make due by ``at``, or 0 (FEAT-JOB-001 §VIII).

    The FEAT also asks whether the Seat is claimed and whether the Ledger already holds the return.
    """
    require_contract_rows(context, contract, events, release, posting)
    if (
        # A teacher's command already decided the deposit, even when it returned nothing.
        any(event.event_type in TERMINAL_EVENT_STATES for event in events)
        or contract_state(context, contract, events, release, at)
        not in (ContractState.RELEASED, ContractState.LAPSED)
    ):
        return 0
    return posting.deposit_cents


def deposit_key(contract) -> str:
    return f"job-deposit:{contract.id}"


def provenance_failure(contract, events, posting, effects) -> str | None:
    """Why the contract's Ledger rows break §XII.4, or ``None``. Their own signatures must already verify."""
    by_type = defaultdict(list)
    for effect in effects:
        by_type[effect.type].append(effect)
    deposits, payouts, returns = (by_type[name] for name in ("job_deposit", "job_payout", "job_deposit_return"))

    # Balances are read by seat_id, which the Ledger signature does not cover.
    if any((row.class_id, row.seat_id, row.target_seat_id) != (contract.class_id, contract.seat_id, contract.seat_id)
           for row in effects):
        return "LEDGER_SCOPE_MISMATCH"
    # The savings-to-checking legs of a deposit lawfully carry their own.
    if any(row.correlation_id != contract.correlation_id for row in (*deposits, *payouts, *returns)):
        return "CORRELATION_MISMATCH"
    if ([(row.idempotency_key, row.amount_cents) for row in deposits]
            != ([(deposit_key(contract), -posting.deposit_cents)] if posting.deposit_cents else [])):
        return "DEPOSIT_MISMATCH"
    if ([(row.idempotency_key, row.amount_cents) for row in payouts]
            != [(f"job-payout:{contract.id}", e.amount_cents) for e in events if e.event_type == "ACCEPTED"]):
        return "PAYOUT_MISMATCH"
    if returns:
        if len(returns) != 1 or not deposits:
            return "RETURN_MISMATCH"
        deposit, returned = deposits[0], returns[0]
        if (returned.idempotency_key != f"job-return:{contract.id}:{deposit.id}"
                or returned.original_transaction_id != deposit.id
                or returned.account_type != deposit.account_type
                or not 0 < returned.amount_cents <= -deposit.amount_cents):
            return "RETURN_MISMATCH"
    return None
