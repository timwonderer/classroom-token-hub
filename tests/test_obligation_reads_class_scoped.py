"""Obligation reads, derived Interpretation output and obligation writes stay inside one class.

INV-ARC-004 §V: a request reads and writes exactly one ``class_id``. Regression
for the waiver history listing every class's RENT waivers, and for the other
obligation reads that lost their ``class_id`` predicate in the same change.

Three populated boundaries, built through production rent configuration,
reconciliation, waiver and payment paths:

    A  chemistry_p1     teacher_alice
    B  ap_csp_p3        teacher_alice   (same teacher, other class)
    C  biology_block_a  teacher_brian   (other teacher)

Each class has a waived bill (with a class-unique note), a paid bill and an
outstanding bill. Every test asserts the authorized same-class result as well as
the foreign-class exclusion, so a vacuous empty result cannot pass.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

import pytest

from app.extensions import db
from app.feats.base import FEATContext
from app.feats.rent_payment_feat import execute_rent_bill_payment
from app.feats.satisfy_obligation_feat import execute_satisfy_obligation_waiver
from app.models import ObligationAssessment
from app.services import obligations_service
from app.services.interpretation.compute import compute_partial_payload
from app.services.ledger_balance_query_service import get_available_balance
from app.utils.canonical_temporal_resolver import TemporalResolutionError, utc_now
from tests.dom.obligations.test_rent_disablement_surviving_state import (
    _configure_rent,
    _fund,
    _pay,
    _reconcile,
    _rent_correlation,
)
from tests.helpers.canonical_classroom import login_student, login_teacher
from tests.helpers.classroom_initializer import initialize
from tests.helpers.canonical_session import student_context
from tests.helpers.class_request import class_request

# Rent and hall pass settings are prerequisites here: start from the preset classroom database.
pytestmark = pytest.mark.preset_classroom("chemistry_p1", "ap_csp_p3", "biology_block_a")

KEYS = ("A", "B", "C")
CLASSROOMS = {"A": "chemistry_p1", "B": "ap_csp_p3", "C": "biology_block_a"}
FOREIGN = {"A": ("B", "C"), "B": ("A", "C"), "C": ("A", "B")}
MISSING_SCOPES = (None, "", "00000000-0000-0000-0000-000000000000")


@dataclass
class Boundary:
    room: object
    waived_seat: int
    paid_seat: int
    open_seat: int

    @property
    def class_id(self):
        return self.room.class_id

    @property
    def canary(self):
        return f"ISO-CANARY-{self.class_id}"

    def corr(self, seat_id):
        return _rent_correlation(self.room, seat_id, 1)


def _provision(app):
    return {k: initialize(CLASSROOMS[k], app) for k in KEYS}


def _populate(room, now) -> Boundary:
    b = Boundary(room, *(s.seat.id for s in room.students[:3]))
    _configure_rent(room)
    _reconcile(room, now)
    execute_satisfy_obligation_waiver(
        b.corr(b.waived_seat), b.class_id, b.waived_seat,
        idempotency_key=f"iso:waive:{uuid4().hex}", notes=b.canary,
    )
    _fund(room, b.paid_seat)
    _pay(room, b.paid_seat, b.corr(b.paid_seat))
    db.session.commit()
    return b


@pytest.fixture
def world(app):
    rooms = _provision(app)
    with app.app_context():
        now = utc_now()
        bounds = {k: _populate(rooms[k], now) for k in KEYS}
        yield bounds, now - timedelta(hours=1), now + timedelta(hours=1)


# --------------------------------------------------------------------------- #
# Reads                                                                       #
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("key", KEYS)
def test_waiver_history_lists_only_the_active_class(world, key):
    bounds, _, _ = world
    notes = {row["notes"] for row in obligations_service.get_rent_waiver_history_for_class(bounds[key].class_id)}
    assert notes == {bounds[key].canary}


@pytest.mark.parametrize("key", KEYS)
def test_waivers_for_seat_refuse_a_foreign_seat(world, key):
    bounds, _, _ = world
    me = bounds[key]
    assert len(obligations_service.get_rent_waivers_for_seat(me.waived_seat, me.class_id)) == 1
    for other in FOREIGN[key]:
        assert obligations_service.get_rent_waivers_for_seat(bounds[other].waived_seat, me.class_id) == []


@pytest.mark.parametrize("key", KEYS)
def test_rent_payment_history_refuses_a_foreign_seat(world, key):
    bounds, _, _ = world
    me = bounds[key]
    assert obligations_service.get_rent_payment_history(me.paid_seat, me.class_id)
    for other in FOREIGN[key]:
        assert obligations_service.get_rent_payment_history(bounds[other].paid_seat, me.class_id) == []


@pytest.mark.parametrize("key", KEYS)
def test_payment_events_refuse_a_foreign_assessment(world, key):
    bounds, _, _ = world
    me = bounds[key]

    def assessment_id(b):
        return obligations_service.get_assessment_for_correlation(b.corr(b.paid_seat)).id

    assert obligations_service.get_payment_events_for_assessment(assessment_id(me), me.class_id)
    for other in FOREIGN[key]:
        assert obligations_service.get_payment_events_for_assessment(assessment_id(bounds[other]), me.class_id) == []


@pytest.mark.parametrize("key", KEYS)
def test_surviving_obligations_refuse_a_foreign_seat(world, key):
    bounds, _, _ = world
    me = bounds[key]
    assert obligations_service.seat_has_surviving_obligations(me.class_id, me.open_seat, ("RENT",))
    for other in FOREIGN[key]:
        assert not obligations_service.seat_has_surviving_obligations(
            me.class_id, bounds[other].open_seat, ("RENT",)
        )


@pytest.mark.parametrize("key", KEYS)
def test_obligation_window_contains_only_the_active_class(world, key):
    bounds, start, end = world
    me = bounds[key]
    rows = obligations_service.get_obligation_events_for_window(me.class_id, start, end)
    correlations = {r.correlation_id for r in rows}
    assert {me.corr(me.waived_seat), me.corr(me.paid_seat), me.corr(me.open_seat)} <= correlations
    assert all(c.startswith(f"rent:{me.class_id}:") for c in correlations)


@pytest.mark.parametrize("event_type", ["WITHDRAWN", "WAIVED"])
def test_obligation_window_ignores_foreign_rows_sharing_a_correlation(world, event_type):
    """The schema lets another class reuse a correlation id; the window read must not
    drop (WITHDRAWN) or extend (WAIVED) this class's obligation because of it."""
    bounds, start, end = world
    me, them = bounds["A"], bounds["C"]

    def snapshot():
        return sorted(
            (r.correlation_id, r.event_type, r.timestamp)
            for r in obligations_service.get_obligation_events_for_window(me.class_id, start, end)
        )

    before = snapshot()
    with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"iso:shared-corr:{uuid4().hex}"):
        db.session.add(ObligationAssessment(
            correlation_id=me.corr(me.open_seat), seat_id=them.open_seat, class_id=them.class_id,
            obligation_type="RENT", event_type=event_type, internal_ref=f"iso:{uuid4().hex}",
            timestamp=utc_now(),
        ))
        db.session.flush()
    db.session.commit()
    assert snapshot() == before


@pytest.mark.parametrize("key", KEYS)
def test_self_payment_seats_contain_only_the_active_class(world, key):
    bounds, start, end = world
    me = bounds[key]
    assert obligations_service.get_seat_ids_with_self_payments(me.class_id, start, end) == {me.paid_seat}


@pytest.mark.parametrize("scope", MISSING_SCOPES)
def test_missing_or_unknown_scope_reads_nothing(world, scope):
    bounds, start, end = world
    seat = bounds["A"].waived_seat
    assert obligations_service.get_rent_waiver_history_for_class(scope) == []
    assert obligations_service.get_rent_waivers_for_seat(seat, scope) == []
    assert obligations_service.get_rent_payment_history(seat, scope) == []
    assert obligations_service.get_obligation_events_for_window(scope, start, end) == []
    assert obligations_service.get_seat_ids_with_self_payments(scope, start, end) == set()
    # Refuses rather than answering: the class clock cannot be resolved without a class.
    with pytest.raises(TemporalResolutionError):
        obligations_service.seat_has_surviving_obligations(scope, bounds["A"].open_seat, ("RENT",))


def test_required_obligations_ignore_a_foreign_row_on_this_class_cycle(world):
    """The schema accepts an assessment whose class differs from its bill cycle's class
    (no composite key), so the class predicate is the only thing excluding it."""
    bounds, _, _ = world
    me, them = bounds["A"], bounds["C"]
    lineage = f"rent:{me.class_id}"
    for s in me.room.students:
        seat = s.seat.id
        if seat in (me.waived_seat, me.paid_seat):
            continue
        execute_satisfy_obligation_waiver(
            me.corr(seat), me.class_id, seat, idempotency_key=f"iso:settle:{uuid4().hex}",
        )
    db.session.commit()
    assert obligations_service.are_required_obligations_satisfied(me.class_id, lineage)

    cycle = obligations_service.get_assessment_for_correlation(me.corr(me.waived_seat)).bill_cycle_id
    foreign = obligations_service.get_assessment_for_correlation(them.corr(them.open_seat))
    with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"iso:foreign-row:{uuid4().hex}"):
        db.session.add(ObligationAssessment(
            correlation_id=f"iso-foreign:{uuid4().hex}", seat_id=them.open_seat, class_id=them.class_id,
            obligation_type="RENT", event_type="ASSESSMENT", internal_ref=f"iso:{uuid4().hex}",
            policy_uuid=foreign.policy_uuid, bill_cycle_id=cycle, timestamp=foreign.timestamp,
        ))
        db.session.flush()
    db.session.commit()
    assert obligations_service.are_required_obligations_satisfied(me.class_id, lineage)


# --------------------------------------------------------------------------- #
# Derived Interpretation output                                               #
# --------------------------------------------------------------------------- #

def test_interpretation_payload_is_unchanged_by_other_classes_activity(app):
    """The persisted Interpretation payload for A is the same with or without B and C's data."""
    rooms = _provision(app)
    with app.app_context():
        now = utc_now()
        a = _populate(rooms["A"], now)
        start, end = now - timedelta(hours=1), now + timedelta(hours=1)
        alone = compute_partial_payload(a.class_id, start, end)
        _populate(rooms["B"], now)
        _populate(rooms["C"], now)
        assert compute_partial_payload(a.class_id, start, end) == alone


# --------------------------------------------------------------------------- #
# Writes                                                                      #
# --------------------------------------------------------------------------- #

def _events(correlation_id, event_type):
    return ObligationAssessment.query.filter_by(correlation_id=correlation_id, event_type=event_type).count()


@pytest.mark.parametrize("other", FOREIGN["A"])
def test_waiver_feat_refuses_a_foreign_assessment(world, other):
    bounds, _, _ = world
    me, them = bounds["A"], bounds[other]
    target = them.corr(them.open_seat)
    for seat in (me.open_seat, them.open_seat):
        with pytest.raises(ValueError, match="scope mismatch"):
            execute_satisfy_obligation_waiver(
                target, me.class_id, seat, idempotency_key=f"iso:xwaive:{uuid4().hex}",
            )
        db.session.rollback()
    assert _events(target, "WAIVED") == 0


@pytest.mark.parametrize("other", FOREIGN["A"])
def test_bill_payment_feat_refuses_a_foreign_bill(world, other):
    bounds, _, _ = world
    me, them = bounds["A"], bounds[other]
    target = them.corr(them.open_seat)
    _fund(me.room, me.open_seat)
    db.session.commit()
    before = get_available_balance(me.open_seat, me.class_id, "checking")
    try:
        result = execute_rent_bill_payment(
            me.class_id, me.open_seat, target, canonical_context=student_context(me.open_seat), idempotency_key=f"iso:xpay:{uuid4().hex}",
        )
        assert not result.success
    except ValueError:
        pass
    db.session.rollback()
    assert _events(target, "PAYMENT") == 0
    assert get_available_balance(me.open_seat, me.class_id, "checking") == before


# --------------------------------------------------------------------------- #
# Routes                                                                      #
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("key", KEYS)
def test_rent_page_discloses_only_the_active_class(client, world, key):
    bounds, _, _ = world
    login_teacher(client, bounds[key].room)
    html = client.get("/admin/rent-settings").get_data(as_text=True)
    assert bounds[key].canary in html
    for other in FOREIGN[key]:
        assert bounds[other].canary not in html
        assert f"Seat {bounds[other].waived_seat}<" not in html


@pytest.mark.parametrize("other", FOREIGN["A"])
def test_waiver_route_refuses_a_foreign_correlation(client, world, other):
    bounds, _, _ = world
    target = bounds[other].corr(bounds[other].open_seat)
    own = bounds["A"].corr(bounds["A"].open_seat)
    login_teacher(client, bounds["A"].room)
    response = class_request(client, bounds["A"].room.class_id).post("/admin/rent-waiver/add", data={"correlation_ids": [target], "notes": "x"})
    assert response.status_code in (302, 400, 403, 404)
    db.session.expire_all()
    assert _events(target, "WAIVED") == 0
    # Positive control: the same session and route do waive the active class's own bill.
    class_request(client, bounds["A"].room.class_id).post("/admin/rent-waiver/add", data={"correlation_ids": [own], "notes": "x"})
    db.session.expire_all()
    assert _events(own, "WAIVED") == 1


@pytest.mark.parametrize("other", FOREIGN["A"])
def test_rent_pay_route_refuses_a_foreign_correlation(client, world, other):
    bounds, _, _ = world
    me = bounds["A"]
    target = bounds[other].corr(bounds[other].open_seat)
    student = next(s for s in me.room.students if s.seat.id == me.open_seat)
    _fund(me.room, me.open_seat)
    db.session.commit()
    login_student(client, student)
    response = client.post("/student/rent/pay/current", data={"correlation_id": target, "payment_nonce": uuid4().hex})
    assert response.status_code in (302, 400, 403, 404)
    db.session.expire_all()
    assert _events(target, "PAYMENT") == 0
    assert _events(me.corr(me.open_seat), "PAYMENT") == 0
    # Positive control: the same session and route do pay the student's own bill.
    client.post("/student/rent/pay/current", data={"correlation_id": me.corr(me.open_seat), "payment_nonce": uuid4().hex})
    db.session.expire_all()
    assert _events(me.corr(me.open_seat), "PAYMENT") == 1
