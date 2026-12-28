"""A rent period takes the terms in force when it was scheduled to be issued.

DOM-CLASS-003 §VII: "A rent policy binds when a period is issued ... a change
saved mid-period governs the next period". DOM-OBL-001 §V.7: a successor is
scheduled for issue at ``next_assessment_at − preview``. A late reconciliation
run must price each missed period as the on-time run would have (§VII.2).
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

from app.feats.class_configuration import execute_disable_feature
from app.feats.reconcile_rent_feat import execute_reconcile_rent
from app.models import BillCycle, ObligationAssessment
from app.services import obligations_service
from app.services.context_resolver import CanonicalContext
from tests.helpers import temporal
from tests.helpers.class_domain import customize_rent_settings, enable_class_feature
from tests.helpers.classroom_initializer import initialize


def _at(month, day, hour=12):
    return datetime(2027, month, day, hour, tzinfo=timezone.utc)


def _room(app, key="chemistry_p1"):
    """$50 monthly, due the 20th from Feb, previewed 7 days ahead, 3 days grace."""
    room = initialize(key, app)
    with temporal.pinned_clock(_at(1, 2)):
        enable_class_feature(class_id=room.class_id, feature="rent")
        customize_rent_settings(
            room.class_id, frequency_type="monthly", due_day_of_month=20,
            first_rent_due_date=_at(2, 20, 20), grace_period_days=3,
            bill_preview_enabled=True, bill_preview_days=7,
            rent_amount=Decimal("50.00"), late_penalty_amount=Decimal("0.00"),
        )
    return room


def _change(room, at, **fields):
    with temporal.pinned_clock(at):
        customize_rent_settings(room.class_id, **fields)


def _run(room, at):
    with temporal.pinned_clock(at):
        return execute_reconcile_rent(room.class_id, reference_time_utc=at)


def _bills(room):
    """[(cycle number, amount, days of grace)] billed to the first seat."""
    seat = room.students[0].seat.id
    rows = ObligationAssessment.query.filter_by(
        class_id=room.class_id, seat_id=seat, obligation_type="RENT", event_type="ASSESSMENT",
    ).all()
    out = []
    for row in rows:
        cycle = BillCycle.query.filter_by(id=row.bill_cycle_id, class_id=room.class_id).one()
        state = obligations_service.get_obligation_state(row.correlation_id)
        grace = (cycle.grace_boundary_at - cycle.cycle_boundary_at).days
        out.append((cycle.cycle_number, state.assessed_amount, grace))
    return sorted(out)


def _expect(*amounts, grace=3):
    return [(n, Decimal(a), grace) for n, a in enumerate(amounts, start=1)]


def test_DOM_CLASS_003__catch_up_prices_each_missed_period_at_its_issue_time_terms(app):
    """Owner's example: $50 -> $80 on Apr 15; 2/20, 3/20, 4/20 are $50; 5/20 is $80."""
    room = _room(app)
    with app.app_context():
        _run(room, _at(2, 20, 21))
        _change(room, _at(4, 15), rent_amount=Decimal("80.00"), grace_period_days=5)

        _run(room, _at(4, 20))
        assert _bills(room) == _expect("50", "50", "50")

        again = _run(room, _at(4, 20))
        assert (again.cycles_created, again.assessments_created) == ([], 0)

        _run(room, _at(5, 13))
        assert _bills(room) == _expect("50", "50", "50") + [(4, Decimal("80"), 5)]


def test_DOM_CLASS_003__on_time_runs_give_the_same_amounts(app):
    room = _room(app)
    with app.app_context():
        for at in (_at(2, 20, 21), _at(3, 13), _at(4, 13)):
            _run(room, at)
        _change(room, _at(4, 15), rent_amount=Decimal("80.00"))
        _run(room, _at(5, 13))
        assert _bills(room) == _expect("50", "50", "50", "80")


def test_DOM_CLASS_003__class_with_no_change_is_unaffected_by_catch_up(app):
    room = _room(app)
    with app.app_context():
        _run(room, _at(2, 20, 21))
        _run(room, _at(4, 20))
        assert _bills(room) == _expect("50", "50", "50")


def test_DOM_CLASS_003__change_saved_before_a_missed_preview_governs_that_period(app):
    """Saved Mar 10, before March's Mar 13 issue point: March is the first at $80."""
    room = _room(app)
    with app.app_context():
        _run(room, _at(2, 20, 21))
        _change(room, _at(3, 10), rent_amount=Decimal("80.00"))
        _run(room, _at(4, 20))
        assert _bills(room) == _expect("50", "80", "80")


def test_DOM_CLASS_003__change_after_preview_issue_applies_to_following_period(app):
    room = _room(app)
    with app.app_context():
        _run(room, _at(2, 20, 21))
        _run(room, _at(3, 13))  # March issued in preview
        _change(room, _at(3, 14), rent_amount=Decimal("80.00"))
        _run(room, _at(4, 13))
        assert _bills(room) == _expect("50", "50", "80")


def test_DOM_CLASS_003__change_after_a_charge_date_never_reaches_it(app):
    """A period binds to the row in force at its due boundary, so a change made
    on April 20 (rent off) reaches May, not the April 20 charge issued on
    re-enablement."""
    room = _room(app)
    with app.app_context():
        _run(room, _at(2, 20, 21))
        with temporal.pinned_clock(_at(3, 1)):
            result = execute_disable_feature(
                canonical_context=CanonicalContext(
                    user_id=room.teacher_user.id, class_id=room.class_id,
                    seat_id=room.teacher_seat_id, actor_role="teacher",
                ),
                class_id=room.class_id, feature="rent", idempotency_key="disable-rent",
            )
        assert result.success, result.error_message
        _change(room, _at(4, 20), rent_amount=Decimal("80.00"))
        with temporal.pinned_clock(_at(5, 1)):
            enable_class_feature(class_id=room.class_id, feature="rent")
        _run(room, _at(5, 1, 13))
        assert [(n, a) for n, a, _ in _bills(room)] == [(1, Decimal("50")), (3, Decimal("50"))]
        _run(room, _at(5, 14))
        assert [(n, a) for n, a, _ in _bills(room)][-1] == (4, Decimal("80"))


def test_DOM_CLASS_003__first_period_never_issued_takes_the_current_terms(app):
    """No run since setup: there is no issue point to read for period 1, so it
    keeps the current terms, and later periods never go back to older ones."""
    room = _room(app)
    with app.app_context():
        _change(room, _at(4, 15), rent_amount=Decimal("80.00"))
        _run(room, _at(4, 20))
        assert _bills(room) == _expect("80", "80", "80")
