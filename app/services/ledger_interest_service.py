"""Ledger-owned savings-interest command."""

import re
from bisect import insort
from datetime import date
from decimal import Decimal
from functools import lru_cache
from types import SimpleNamespace
from typing import NamedTuple

from app.extensions import db
from app.models import Seat, Transaction, TransactionStatus
from app.services.class_configuration_query_service import (
    economic_engine_timeline,
    get_current_economic_engine,
)
from app.services.economic_engine import (
    ProjectedSavingsDay,
    SavingsAccrualDay,
    accrue_daily_interest,
    credit_savings_interest,
    project_savings_balances,
)
from app.services.ledger_balance_query_service import (
    classify_posting_state,
    get_posted_balance,
    posting_scope_of,
    resolve_reconciliation_cursors,
)
from app.services.ledger_correction_service import REVERSAL_TRANSACTION_TYPE
from app.services.ledger_posting_service import create_pending_transaction_idempotent
from app.utils.canonical_temporal_resolver import (
    CLASS_LEVEL_EVALUATION,
    SYSTEM_LEVEL_EVALUATION,
    canonical_temporal_resolver,
)


# Payout cadence -> the SPEC-TIME-001 §11 calendar period that bounds one payout
# window. Weeks are Monday-start and months are calendar months, both in the
# class timezone; the resolver owns that arithmetic (SPEC-ECON-001 §2.3, §11).
_WINDOW_PERIOD = {"weekly": "week", "monthly": "month"}

# Compound frequency -> the calendar period whose start is a compounding boundary
# inside a payout window (SPEC-ECON-001 §6.2). Daily compounding needs no marker.
_COMPOUNDING_PERIOD = {"weekly": "week", "monthly": "month"}

# Window-keyed payout starts with the first class-local week that held real
# ledger money (the week of Monday 2026-09-28). No window ending on or before
# this date is ever paid by the job; paying earlier windows would be back-pay,
# which is an owner decision rather than something the scheduler infers.
WINDOW_KEYED_PAYOUT_START = date(2026, 9, 28)

# Before payouts were keyed by window they were keyed by calendar month
# (``...:{YYYY-MM}``) and paid one payout period whenever the first hourly tick
# of the month saw a positive balance. Such a row is treated as having paid the
# configured-cadence window it was posted in, so no window is paid twice. In
# production that is the week of 2026-09-28 (operator ruling 2026-09-30).
_LEGACY_MONTH_SUFFIX = re.compile(r"^\d{4}-\d{2}$")
_WINDOW_SUFFIX = re.compile(r"^(weekly):(\d{4}-\d{2}-\d{2})$|^(monthly):(\d{4})-(\d{2})$")


class PayoutWindow(NamedTuple):
    """One class-local payout window, half-open ``[start_utc, end_utc)``."""

    cadence: str
    key: str
    start_utc: object
    end_utc: object


def resolve_savings_policy(class_id):
    """The savings terms the Economic Engine actually configured for a class.

    Projections must read this rather than re-deriving it: SPEC-ECON-001 §10
    requires a forecast to use the same rules as execution, and §11 prohibits a
    hidden default APY. ``annual_rate`` is therefore ``None`` — not a stand-in
    figure — when the engine has set no rate, so a caller cannot accidentally
    advertise or pay interest a teacher never configured.
    """
    return _savings_terms(get_current_economic_engine(class_id))


def _savings_terms(engine):
    """The savings terms one Economic Engine version states (``None``: none)."""
    return SimpleNamespace(
        engine=engine,
        annual_rate=(
            Decimal(str(engine.interest_rate))
            if engine and engine.interest_rate is not None
            else None
        ),
        calculation_type=(
            engine.interest_calculation_type if engine and engine.interest_calculation_type else "simple"
        ),
        compound_frequency=(
            engine.compound_frequency if engine and engine.compound_frequency else "never"
        ),
        payout_frequency=(
            engine.interest_payout_frequency if engine and engine.interest_payout_frequency else "monthly"
        ),
    )


def payout_window_containing(class_id, payout_frequency, instant_utc):
    """The class-local payout window of ``payout_frequency`` containing an instant."""
    cadence = (payout_frequency or "monthly").strip().lower()
    if cadence not in _WINDOW_PERIOD:
        raise ValueError(f"Unsupported payout_frequency: {payout_frequency!r}")
    bounds = canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION,
        canonical_execution_context=SimpleNamespace(class_id=class_id),
        primitive="evaluation_period_boundaries",
        period=_WINDOW_PERIOD[cadence],
        reference_time_utc=instant_utc,
    ).result
    local_start = canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION,
        canonical_execution_context=SimpleNamespace(class_id=class_id),
        primitive="localize_timestamp",
        timestamp=bounds["boundary_start_utc"],
    ).evaluation_date
    key = (
        f"weekly:{local_start.isoformat()}"
        if cadence == "weekly"
        else f"monthly:{local_start:%Y-%m}"
    )
    return PayoutWindow(cadence, key, bounds["boundary_start_utc"], bounds["boundary_end_utc"])


@lru_cache(maxsize=4096)
def _window_day_plan(class_id, compounding_period, start_utc, end_utc):
    """``(day_end_utc, capitalizes)`` for each class-local day of a window.

    Class timezones are immutable once set, so a window's days never change and
    are cached. Every boundary comes from the canonical resolver: a day is
    ``[00:00, 24:00)`` in class time (23 or 25 hours across DST), and a
    compounding boundary is a class-local week or month start.
    """
    plan = []
    day_start = start_utc
    while canonical_temporal_resolver(
        SYSTEM_LEVEL_EVALUATION, primitive="earlier_than", candidate=day_start, reference=end_utc
    ).is_earlier:
        day_end = canonical_temporal_resolver(
            CLASS_LEVEL_EVALUATION,
            canonical_execution_context=SimpleNamespace(class_id=class_id),
            primitive="evaluation_day_boundaries",
            reference_time_utc=day_start,
        ).boundary_end_utc
        capitalizes = False
        if compounding_period is not None:
            capitalizes = canonical_temporal_resolver(
                SYSTEM_LEVEL_EVALUATION,
                primitive="same_instant",
                candidate=canonical_temporal_resolver(
                    CLASS_LEVEL_EVALUATION,
                    canonical_execution_context=SimpleNamespace(class_id=class_id),
                    primitive="evaluation_period_boundaries",
                    period=compounding_period,
                    reference_time_utc=day_start,
                ).boundary_start_utc,
                reference=day_start,
            ).is_same
        plan.append((day_end, capitalizes))
        day_start = day_end
    return tuple(plan)


def _compounding_period(policy):
    if _is_simple(policy):
        return None
    return _COMPOUNDING_PERIOD.get((policy.compound_frequency or "never").strip().lower())


def _cadence_spans(timeline, now_utc):
    """``(payout cadence, superseded at)`` for each stretch in force so far.

    Oldest first; the open stretch ends at ``None``. A version dated for later
    is not in force and starts no stretch.
    """
    spans = []
    for version in timeline.versions:
        starts = version.effective_at
        if canonical_temporal_resolver(
            SYSTEM_LEVEL_EVALUATION, primitive="later_than", candidate=starts, reference=now_utc
        ).is_later:
            break
        cadence = _savings_terms(timeline.at(starts)).payout_frequency.strip().lower()
        if spans and spans[-1][0] == cadence:
            continue
        if spans:
            spans[-1][1] = starts
        spans.append([cadence, None])
    return spans


def _rate_timeline(class_id, timeline, annual_rate_override=None):
    """The annual rate in force at any instant (SPEC-ECON-001 §9.2, §12).

    Each accrual day takes the rate of the Economic Engine version in force at
    its end, as the one resolver answers it (``economic_engine_timeline``, the
    in-memory form of ``economic_engine_effective_at``, DOM-CLASS-003 §VII). A
    version saved mid-window and dated for later earns nothing before its date.
    An explicit override (the deterministic-replay path) applies to every day.
    """
    if annual_rate_override is not None:
        return (lambda _instant: annual_rate_override), annual_rate_override > 0

    def _rate(engine):
        if engine is None or engine.interest_rate is None:
            return None
        return Decimal(str(engine.interest_rate))

    def rate_at(instant_utc):
        return _rate(timeline.at(instant_utc))

    return rate_at, any(
        rate is not None and rate > 0 for rate in map(_rate, timeline.versions)
    )


def savings_interest_idempotency_key(class_id, seat_id, window):
    """One payout per seat per window (SPEC-ECON-001 §8.2)."""
    return f"savings-interest:{class_id}:{seat_id}:{window.key}"


def _paid_window(class_id, payout_frequency, transaction, prefix):
    """The window an existing interest row paid, or ``None`` if unrecognised."""
    suffix = (transaction.idempotency_key or "")[len(prefix):]
    match = _WINDOW_SUFFIX.match(suffix)
    if match and match.group(1):
        local_start = date.fromisoformat(match.group(2))
        return payout_window_containing(
            class_id, "weekly", canonical_temporal_resolver(
                CLASS_LEVEL_EVALUATION,
                canonical_execution_context=SimpleNamespace(class_id=class_id),
                primitive="anchored_recurrence_boundary",
                anchor_date=local_start,
                cadence="week",
                index=0,
            ).boundary_start_utc
        )
    if match:
        local_start = date(int(match.group(4)), int(match.group(5)), 1)
        return payout_window_containing(
            class_id, "monthly", canonical_temporal_resolver(
                CLASS_LEVEL_EVALUATION,
                canonical_execution_context=SimpleNamespace(class_id=class_id),
                primitive="anchored_recurrence_boundary",
                anchor_date=local_start,
                cadence="week",
                index=0,
            ).boundary_start_utc
        )
    if _LEGACY_MONTH_SUFFIX.match(suffix):
        return payout_window_containing(class_id, payout_frequency, transaction.timestamp)
    return None


class _SavingsLedger(NamedTuple):
    """A seat's savings ledger as the daily balance method reads it."""

    history: list        # ``(effective_utc, amount_cents, is_interest_credit)``, ascending
    paid_keys: set       # interest keys already credited
    paid_through: object  # end of the latest window already credited, or None


def _savings_ledger(seat_id, class_id, timeline):
    """Reconstruct a seat's savings balances and credited windows from the ledger.

    An ordinary savings effect participates from its posting time: only posted
    balances earn (SPEC-ECON-001 §9.2), and voided effects never do (§9.3). A
    savings-interest credit participates from the close of the window it pays,
    whether or not it has settled yet. Compounding across windows therefore
    does not depend on when the job ran or when settlement posted a credit, and
    a replay reconstructs the same balances (§9.2, §12, §14.1).

    Each history entry is tagged with whether it is an interest credit, so a
    caller can derive a principal-only series (every credited interest dollar
    excluded) for simple interest's earning base, per §4.1 —
    ``_end_of_day_balances(..., principal_only=True)``.

    A window is credited once. ``paid_through`` is the end of the latest window
    already credited, under any cadence or key format; no day ending at or
    before it accrues again, so a cadence change never pays a day twice (§8.2).
    """
    prefix = f"savings-interest:{class_id}:{seat_id}:"
    rows = (
        Transaction.query
        .filter(
            Transaction.seat_id == seat_id,
            Transaction.class_id == class_id,
            Transaction.account_type == "savings",
        )
        .all()
    )
    # Every row shares one account scope, so its cursor is read once, not per row.
    cursors = resolve_reconciliation_cursors(posting_scope_of(row) for row in rows)
    # A REVERSAL's own ``type`` never carries its original's (FEAT-LED-002
    # §III.2.1), so whether it undoes an interest credit must be read off what
    # it reverses, not off itself. Collected before the main pass: a reversal
    # row can precede its original in query order, which carries no ORDER BY.
    interest_credit_ids = {
        row.id for row in rows
        if row.type == "Interest" and (row.idempotency_key or "").startswith(prefix)
    }
    history = []
    paid_keys = set()
    paid_through = None
    for row in rows:
        window = None
        if row.id in interest_credit_ids:
            # A legacy month key paid the cadence in force when it was posted.
            cadence = _savings_terms(timeline.at(row.timestamp)).payout_frequency
            window = _paid_window(class_id, cadence, row, prefix)
        if window is not None:
            paid_keys.add(row.idempotency_key)
            if paid_through is None or canonical_temporal_resolver(
                SYSTEM_LEVEL_EVALUATION,
                primitive="later_than",
                candidate=window.end_utc,
                reference=paid_through,
            ).is_later:
                paid_through = window.end_utc
            history.append((window.end_utc, row.amount_cents, True, row.posting_sequence))
        elif row.posted_at is not None and classify_posting_state(
            row.posting_sequence, cursors.get(posting_scope_of(row))
        ) == TransactionStatus.POSTED:
            # A reversal of an interest credit must cancel that credit in the
            # principal-only series, not reduce it: the credit it reverses was
            # itself excluded from principal, so letting the reversal's negative
            # amount count would subtract interest that was never principal
            # (SPEC-ECON-001 §4.1). A reversal of an ordinary deposit carries no
            # such original and reduces principal normally.
            reverses_interest = (
                row.type == REVERSAL_TRANSACTION_TYPE
                and row.original_transaction_id in interest_credit_ids
            )
            history.append((row.posted_at, row.amount_cents, reverses_interest, row.posting_sequence))
    # Two rows can share a timestamp -- settle_balances assigns every row it
    # settles in one pass the same posted_at -- and the principal-only walk
    # (_end_of_day_balances) is order-dependent on ties since the interest-pool
    # floor logic does not commute (a withdrawal processed before vs. after a
    # same-instant deposit can draw a different amount from the pool). The
    # query above carries no ORDER BY, so Postgres' row order for a tie is
    # undefined; posting_sequence is assigned deterministically at creation
    # and is the real event order, so it breaks every such tie (Codex review
    # on PR #1833).
    history.sort(key=lambda entry: (entry[0], entry[3]))
    history = [entry[:3] for entry in history]
    return _SavingsLedger(history, paid_keys, paid_through)


def _end_of_day_balances(history, day_ends, *, principal_only=False):
    """Balance at each (ascending) day end: effects in effect before it.

    ``principal_only`` excludes every history entry tagged as an interest
    credit, giving the lifetime principal-only series simple interest's earning
    base must use (SPEC-ECON-001 §4.1): previously credited interest never
    participates in a later window's accrual.

    A later withdrawal or an interest-credit reversal can still draw on money
    that was credited as interest (the posted balance does not separate the
    two), and once it does, that interest is gone from the account — it
    cannot keep excluding itself from principal forever, or an
    emptied-then-refunded account would carry a phantom negative principal
    offset into new deposits. ``interest_pool`` tracks how much
    credited-but-not-yet-withdrawn interest the posted balance currently still
    contains, and the two ways money leaves it are deliberately not symmetric:

    - A reversal of an interest credit (``is_interest`` true, negative amount)
      is attributed to that credit first: it eagerly cancels against the pool
      (so it nets to zero against the credit it reverses, matching ordinary,
      non-draining operation), and only any excess beyond what the pool still
      holds -- interest already spent by an intervening withdrawal -- comes
      out of principal.
    - An ordinary withdrawal (``is_interest`` false, negative amount) is
      attributed to principal first, exactly as before this fix, so a partial
      withdrawal that principal alone can cover still reduces the
      principal-only series at full face value. The pool is drawn down only
      as a floor: when the withdrawal's face value would carry ``cents``
      below zero, the shortfall -- the part principal cannot cover -- is
      absorbed from the pool instead of leaving ``cents`` negative.
    """
    balances = []
    cents = 0
    interest_pool = 0
    index = 0
    for day_end in day_ends:
        while index < len(history) and canonical_temporal_resolver(
            SYSTEM_LEVEL_EVALUATION,
            primitive="earlier_than",
            candidate=history[index][0],
            reference=day_end,
        ).is_earlier:
            _, amount, is_interest = history[index]
            if principal_only:
                if is_interest:
                    if amount >= 0:
                        interest_pool += amount
                    else:
                        draw = min(-amount, interest_pool)
                        interest_pool -= draw
                        cents -= (-amount - draw)
                else:
                    cents += amount
                    if cents < 0:
                        shortfall = -cents
                        draw = min(shortfall, interest_pool)
                        interest_pool -= draw
                        cents += draw
            else:
                cents += amount
            index += 1
        balances.append(Decimal(cents) / 100)
    return balances


def _accrual_floor(class_id, ledger, claimed_at):
    """The instant before which no day accrues for this seat.

    Nothing accrues before the window-keyed start, before the seat's first
    savings effect, before the seat was claimed, or on a day already credited.
    """
    floors = [canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION,
        canonical_execution_context=SimpleNamespace(class_id=class_id),
        primitive="anchored_recurrence_boundary",
        anchor_date=WINDOW_KEYED_PAYOUT_START,
        cadence="week",
        index=0,
    ).boundary_start_utc]
    if ledger.history:
        floors.append(ledger.history[0][0])
    if claimed_at is not None:
        floors.append(claimed_at)
    if ledger.paid_through is not None:
        floors.append(ledger.paid_through)
    return max(floors)


def _is_simple(policy):
    return (policy.calculation_type or "simple").strip().lower() == "simple"


def _window_days(class_id, timeline, window, history, rate_at, accrue_after):
    """One window's days: balance, rate, method and compounding marker per day.

    Each day takes the calculation method of the Economic Engine version in
    force at its end, as it takes the rate (SPEC-ECON-001 §9.2), so a later
    change never reprices an earlier day and a late run pays what a timely one
    would have.

    A day ending at or before ``accrue_after`` keeps its place, so compounding
    boundaries stay where they are, but accrues nothing.

    For a simple-interest day the balance is the principal-only series — every
    previously credited interest dollar excluded — so its earning base never
    includes interest credited by an earlier window (§4.1). A compound day keeps
    the full posted balance, interest included (§6.2).
    """
    plan = _window_day_plan(class_id, None, window.start_utc, window.end_utc)
    day_ends = [day_end for day_end, _ in plan]
    posted = _end_of_day_balances(history, day_ends)
    principal = _end_of_day_balances(history, day_ends, principal_only=True)
    days = []
    for index, day_end in enumerate(day_ends):
        terms = _savings_terms(timeline.at(day_end))
        period = _compounding_period(terms)
        accrues = canonical_temporal_resolver(
            SYSTEM_LEVEL_EVALUATION,
            primitive="later_than",
            candidate=day_end,
            reference=accrue_after,
        ).is_later
        days.append(SimpleNamespace(
            day_end=day_end,
            balance=principal[index] if _is_simple(terms) else posted[index],
            rate=rate_at(day_end) if accrues else None,
            calculation_type=terms.calculation_type,
            compound_frequency=terms.compound_frequency,
            capitalizes=period is not None and _window_day_plan(
                class_id, period, window.start_utc, window.end_utc
            )[index][1],
        ))
    return days


def _window_interest(class_id, timeline, window, history, rate_at, accrue_after):
    """Interest credited for one closed window by the daily balance method."""
    days = _window_days(class_id, timeline, window, history, rate_at, accrue_after)
    return credit_savings_interest(accrue_daily_interest(
        days=[
            SavingsAccrualDay(
                end_of_day_balance=day.balance,
                annual_rate=day.rate,
                capitalizes=day.capitalizes,
                calculation_type=day.calculation_type,
                compound_frequency=day.compound_frequency,
            )
            for day in days
        ],
    ))


def apply_savings_interest(seat, *, annual_rate=None, reference_time_utc=None):
    """Credit every closed, unpaid payout window for one seat, oldest first.

    SPEC-ECON-001 §14.1: resolve the class-local boundary, determine which payout
    windows have closed since the last settled one, and credit each exactly once.
    The window is the ``interest_payout_frequency`` in force when it closed — a
    Monday-start class-local week or a class-local calendar month. Interest
    accrues daily on each class-local day's end-of-day balance and is rounded
    once, when the window is credited (§9.2, §5.3). Returns the transactions
    created by this call.
    """
    if not seat:
        return []

    class_id = seat.class_id
    timeline = economic_engine_timeline(class_id)
    # Each day accrues at the rate in force that day, so a window can owe
    # interest after the rate is switched off; only a class that has never had
    # a positive rate (or a non-positive override) has nothing to do (§11).
    rate_at, ever_positive = _rate_timeline(class_id, timeline, annual_rate)
    if not ever_positive:
        return []

    now_utc = canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION,
        canonical_execution_context=SimpleNamespace(class_id=class_id),
        primitive="current_time",
        reference_time_utc=reference_time_utc,
    ).canonical_now_utc

    ledger = _savings_ledger(seat.id, class_id, timeline)
    if not ledger.history:
        return []
    history = list(ledger.history)
    accrue_after = _accrual_floor(class_id, ledger, seat.claimed_at)

    created = []
    # Walk the cadences as they were in force: a window is paid under the cadence
    # still in force when it closed; what a change left unpaid falls to the next.
    for cadence, superseded_at in _cadence_spans(timeline, now_utc):
        window = payout_window_containing(class_id, cadence, accrue_after)
        while not canonical_temporal_resolver(
            SYSTEM_LEVEL_EVALUATION,
            primitive="later_than",
            candidate=window.end_utc,
            reference=now_utc,
        ).is_later and (
            superseded_at is None
            or canonical_temporal_resolver(
                SYSTEM_LEVEL_EVALUATION,
                primitive="earlier_than",
                candidate=window.end_utc,
                reference=superseded_at,
            ).is_earlier
        ):
            key = savings_interest_idempotency_key(class_id, seat.id, window)
            if key not in ledger.paid_keys:
                interest = _window_interest(
                    class_id, timeline, window, history, rate_at, accrue_after
                )
                if interest > Decimal("0.00"):
                    transaction, was_created = create_pending_transaction_idempotent(
                        idempotency_key=key,
                        seat_id=seat.id,
                        class_id=class_id,
                        target_seat_id=seat.id,
                        actor_seat_id=seat.id,
                        mechanism="system",
                        amount=interest,
                        account_type="savings",
                        type="Interest",
                        description=f"{cadence.capitalize()} Savings Interest",
                    )
                    if was_created:
                        created.append(transaction)
                    # The credit joins the balance from its window's close, as the
                    # ledger will reconstruct it on the next run (§9.2), and no
                    # day it covered accrues again (§8.2).
                    insort(history, (window.end_utc, transaction.amount_cents, True))
                    accrue_after = window.end_utc
            window = payout_window_containing(class_id, cadence, window.end_utc)
    return created


def forecast_savings(seat_id, class_id, *, months=12, reference_time_utc=None):
    """Read-only savings forecast on the payout job's own terms (SPEC-ECON-001 §10).

    Walks the class-local payout calendar forward from the open window. Days of
    the open window that have already ended use their reconstructed end-of-day
    balance; every later day assumes the balance is left alone. Each window is
    credited exactly as ``apply_savings_interest`` will credit it, so with no
    further activity the forecast is what posts.

    Returns ``policy``, ``next_credit`` (what the open window will credit) and
    ``series`` (``months + 1`` balances: now, then one per class-local month
    from today).
    """
    policy = resolve_savings_policy(class_id)
    timeline = economic_engine_timeline(class_id)
    rate_at, ever_positive = _rate_timeline(class_id, timeline)
    # A rate dated for later is part of the forecast from its effective date, so
    # a class with no rate in force yet can still have interest to project.
    if not ever_positive:
        posted_now = get_posted_balance(seat_id, class_id, "savings")
        return SimpleNamespace(
            policy=policy, next_credit=Decimal("0.00"), series=[posted_now] * (months + 1)
        )

    cadence = (policy.payout_frequency or "monthly").strip().lower()
    now_utc = canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION,
        canonical_execution_context=SimpleNamespace(class_id=class_id),
        primitive="current_time",
        reference_time_utc=reference_time_utc,
    ).canonical_now_utc
    ledger = _savings_ledger(seat_id, class_id, timeline)
    posted_now = _end_of_day_balances(ledger.history, [now_utc])[0]
    # A projected simple-interest day starts from the current principal-only
    # balance: interest already credited must not earn further interest (§4.1).
    principal_now = _end_of_day_balances(ledger.history, [now_utc], principal_only=True)[0]
    seat = Seat.query.filter_by(id=seat_id, class_id=class_id).one_or_none()
    accrue_after = _accrual_floor(class_id, ledger, seat.claimed_at if seat else None)

    today = canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION,
        canonical_execution_context=SimpleNamespace(class_id=class_id),
        primitive="evaluation_day_boundaries",
        reference_time_utc=now_utc,
    )
    today_start = today.boundary_start_utc
    today_date = canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION,
        canonical_execution_context=SimpleNamespace(class_id=class_id),
        primitive="localize_timestamp",
        timestamp=today_start,
    ).evaluation_date
    checkpoints_utc = [
        canonical_temporal_resolver(
            CLASS_LEVEL_EVALUATION,
            canonical_execution_context=SimpleNamespace(class_id=class_id),
            primitive="anchored_recurrence_boundary",
            anchor_date=today_date,
            cadence="month",
            index=month,
            overflow="clamp",
        ).boundary_start_utc
        for month in range(1, months + 1)
    ]
    # The open window always; then every window closing by the last forecast point.
    horizon = checkpoints_utc[-1] if checkpoints_utc else None
    windows = []
    closes = []
    window = payout_window_containing(class_id, cadence, now_utc)
    while not windows or (horizon is not None and not canonical_temporal_resolver(
        SYSTEM_LEVEL_EVALUATION,
        primitive="later_than",
        candidate=window.end_utc,
        reference=horizon,
    ).is_later):
        paid = savings_interest_idempotency_key(class_id, seat_id, window) in ledger.paid_keys
        days = _window_days(
            class_id, timeline, window, ledger.history, rate_at, accrue_after
        )
        windows.append([
            ProjectedSavingsDay(
                end_of_day_balance=(
                    None
                    if canonical_temporal_resolver(
                        SYSTEM_LEVEL_EVALUATION,
                        primitive="later_than",
                        candidate=day.day_end,
                        reference=today_start,
                    ).is_later
                    else day.balance
                ),
                annual_rate=None if paid else day.rate,
                capitalizes=day.capitalizes,
                calculation_type=day.calculation_type,
                compound_frequency=day.compound_frequency,
            )
            for day in days
        ])
        closes.append(window.end_utc)
        window = payout_window_containing(class_id, cadence, window.end_utc)

    series = project_savings_balances(
        posted_balance=posted_now,
        opening_principal=principal_now,
        windows=windows,
        checkpoints=[
            sum(
                1 for close in closes
                if not canonical_temporal_resolver(
                    SYSTEM_LEVEL_EVALUATION,
                    primitive="later_than",
                    candidate=close,
                    reference=point,
                ).is_later
            )
            for point in checkpoints_utc
        ],
    )
    next_credit = project_savings_balances(
        posted_balance=posted_now,
        opening_principal=principal_now,
        windows=windows[:1],
        checkpoints=[1],
    )[1] - series[0]
    return SimpleNamespace(policy=policy, next_credit=next_credit, series=series)


__all__ = [
    "WINDOW_KEYED_PAYOUT_START",
    "apply_savings_interest",
    "forecast_savings",
    "payout_window_containing",
    "resolve_savings_policy",
    "savings_interest_idempotency_key",
]
