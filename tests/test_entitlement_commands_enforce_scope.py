"""CONSUMED, EXPIRED and REVOKED are each refused inside the command itself.

FEAT-STOR-002 §V: the entitlement exists, belongs to the expected class and
target seat, has no conflicting terminal event, and the disposition is lawful.
Every case calls the command directly, with no route in front of it.
"""

import pytest

from app.extensions import db
from app.feats.base import FEATContext
from app.models import EntitlementEvent
from app.services import entitlement_service
from app.services.entitlement_read_service import latest_entitlement_grant
from app.services.ledger_balance_query_service import get_available_balance
from tests import test_store_item_expiry as store
from tests.dom.entitlement.helpers import purchase_entitlement_item, use_entitlement_item
from tests.helpers import temporal
from tests.helpers.canonical_classroom import login_student
from tests.helpers.classroom_initializer import initialize
from tests.test_store_item_expiry import _bought_after_setup, shop  # noqa: F401  (fixtures)

pytestmark = [pytest.mark.regression]

COMMANDS = {
    "consume": entitlement_service.consume_entitlement,
    "expire": entitlement_service.expire_entitlement,
    "revoke": entitlement_service.revoke_entitlement,
}


def _expiry(classroom):
    return temporal.calendar_days_later(store._BOUGHT_AT, 3, class_id=classroom.class_id)


def _now_for(operation, classroom):
    """Expiry is judged past the boundary; use and withdrawal before it."""
    return temporal.pinned_clock(temporal.shifted(_expiry(classroom), minutes=1 if operation == "expire" else -1))


def _run(operation, grant, *, key, **overrides):
    facts = dict(
        entitlement_id=grant.entitlement_id, class_id=grant.class_id,
        target_seat_id=grant.target_seat_id, actor_seat_id=grant.target_seat_id,
        product_id=grant.product_id, entitlement_type=grant.entitlement_type,
        acquisition_type=grant.acquisition_type, correlation_id=f"corr_t:{key}",
    )
    with FEATContext("FEAT-STOR-002", idempotency_key=f"t:{key}"):
        COMMANDS[operation](**{**facts, **overrides})


def _refused(operation, grant, match, **overrides):
    before = EntitlementEvent.query.filter_by(entitlement_id=grant.entitlement_id).count()
    with pytest.raises(ValueError, match=match):
        _run(operation, grant, key=f"refused:{operation}:{match}", **overrides)
    db.session.rollback()
    assert EntitlementEvent.query.filter_by(entitlement_id=grant.entitlement_id).count() == before


def _bought(client, app, shop):
    classroom, student, product = shop
    entitlement_id = store._buy(client, student, product)
    with app.app_context():
        return classroom, student, latest_entitlement_grant(entitlement_id, classroom.class_id)


@pytest.mark.parametrize("operation", COMMANDS)
def test_refuses_another_seat(client, app, shop, operation):
    classroom, _, grant = _bought(client, app, shop)
    peer = classroom.students[1].seat_id
    with app.app_context(), _now_for(operation, classroom):
        _refused(operation, grant, "not available", target_seat_id=peer, actor_seat_id=peer)


@pytest.mark.parametrize("operation", COMMANDS)
def test_refuses_another_class(client, app, shop, operation):
    classroom, _, grant = _bought(client, app, shop)
    other = initialize("ap_csp_p3", app)
    with app.app_context(), _now_for(operation, classroom):
        _refused(
            operation, grant, "not available", class_id=other.class_id,
            target_seat_id=other.students[0].seat_id, actor_seat_id=other.teacher_seat_id,
        )


@pytest.mark.parametrize("ended_by,operation", [
    ("revoke", "consume"), ("revoke", "expire"), ("consume", "revoke"),
])
def test_refuses_an_already_ended_lineage(client, app, shop, ended_by, operation):
    classroom, _, grant = _bought(client, app, shop)
    with app.app_context():
        with _now_for(ended_by, classroom):
            _run(ended_by, grant, key=f"end:{ended_by}")
            db.session.commit()
        with _now_for(operation, classroom):
            _refused(operation, grant, "already has terminal event")


def test_expiry_refuses_a_boundary_not_yet_reached(client, app, shop):
    classroom, _, grant = _bought(client, app, shop)
    with app.app_context(), _now_for("consume", classroom):
        _refused("expire", grant, "not reached")


@pytest.mark.parametrize("operation", ["consume", "revoke"])
def test_use_and_withdrawal_refuse_an_expired_item(client, app, shop, operation):
    classroom, _, grant = _bought(client, app, shop)
    with app.app_context(), _now_for("expire", classroom):
        _refused(operation, grant, "has expired")


@pytest.mark.parametrize("operation", ["consume", "revoke"])
def test_only_the_verdict_ends_an_item_with_a_request_waiting(client, app, shop, operation):
    classroom, student, grant = _bought(client, app, shop)
    with _now_for("consume", classroom):
        login_student(client, student)
        response = use_entitlement_item(client, entitlement_id=grant.entitlement_id, passphrase=student.passphrase)
    assert response.get_json()["status"] == "success", response.get_json()
    with app.app_context(), _now_for(operation, classroom):
        _refused(operation, grant, "request waiting")


@pytest.mark.parametrize("operation,entitlement_type,match", [
    ("consume", "HALL_PASS", "not consumed by Store"),
    ("consume", "INSURANCE", "not consumed by Store"),
    ("revoke", "INSURANCE", "never revoked"),
])
def test_refuses_a_disposition_the_type_does_not_allow(app, operation, entitlement_type, match):
    """The type is read from the grant, not from what the caller says it is."""
    classroom = initialize("chemistry_p1", app)
    student = classroom.students[0]
    with app.app_context():
        with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"t:grant:{entitlement_type}"):
            seat = db.session.get(entitlement_service.Seat, student.seat_id)
            if entitlement_type == "HALL_PASS":
                entitlement_service.grant_hall_passes(seat, 1)
            else:
                entitlement_service.grant_insurance_entitlement(seat, "t-policy-uuid")
        db.session.commit()
        grant = EntitlementEvent.query.filter_by(target_seat_id=student.seat_id).one()
        _refused(operation, grant, match, entitlement_type="DELAYED_USE")


def _perk(app, key="perk"):
    """One rent-perk item and the classroom that granted it."""
    classroom = initialize("chemistry_p1", app)
    with app.app_context():
        with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"t:{key}"):
            entitlement_service.grant_store_entitlements(
                db.session.get(entitlement_service.Seat, classroom.students[0].seat_id), 1,
                entitlement_type="DELAYED_USE", product_lineage_uuid="t-lineage",
                policy_uuid="t-policy-uuid", acquisition_type="PERK", correlation_id="t-rent-cycle",
            )
        db.session.commit()
        grant = EntitlementEvent.query.filter_by(correlation_id="t-rent-cycle").one()
    return classroom, grant


def _expire_perks(class_id, actor_seat_id, boundary_at, *, key):
    with FEATContext("FEAT-STOR-002", idempotency_key=f"t:perks:{key}"):
        return entitlement_service.expire_rent_perks(
            correlation_id="t-rent-cycle", class_id=class_id,
            actor_seat_id=actor_seat_id, boundary_at=boundary_at,
        )


def test_rent_perk_expiry_refuses_a_boundary_not_yet_reached(app):
    classroom, grant = _perk(app)
    with app.app_context():
        later = temporal.calendar_days_later(temporal.now(), 1, class_id=classroom.class_id)
        with pytest.raises(ValueError, match="not reached"):
            _expire_perks(classroom.class_id, classroom.teacher_seat_id, later, key="early")
        db.session.rollback()
        assert EntitlementEvent.query.filter_by(entitlement_id=grant.entitlement_id).count() == 1


def test_rent_perk_expiry_stays_in_its_class_and_skips_ended_items(app):
    classroom, grant = _perk(app)
    other = initialize("ap_csp_p3", app)
    with app.app_context():
        now = temporal.now()
        assert _expire_perks(other.class_id, other.teacher_seat_id, now, key="other") == 0
        with pytest.raises(ValueError, match="seat in the class"):
            _expire_perks(classroom.class_id, other.teacher_seat_id, now, key="foreign-actor")
        db.session.rollback()
        assert _expire_perks(classroom.class_id, classroom.teacher_seat_id, now, key="once") == 1
        assert _expire_perks(classroom.class_id, classroom.teacher_seat_id, now, key="again") == 0
        event = EntitlementEvent.query.filter_by(
            entitlement_id=grant.entitlement_id, event_type="EXPIRED").one()
        assert (event.target_seat_id, event.actor_seat_id, event.acquisition_type, event.correlation_id,
                event.payload) == (grant.target_seat_id, classroom.teacher_seat_id, "PERK",
                                   "t-rent-cycle", {"source": "expire_rent_perks"})


@pytest.mark.parametrize("overrides,match", [
    ({"target_seat_id": "peer"}, "not available"),
    ({"class_id": "other"}, "not available"),
])
def test_a_rent_boundary_does_not_widen_who_can_be_expired(app, overrides, match):
    classroom, grant = _perk(app)
    other = initialize("ap_csp_p3", app)
    with app.app_context():
        if "class_id" in overrides:
            overrides = {"class_id": other.class_id, "target_seat_id": other.students[0].seat_id,
                         "actor_seat_id": other.teacher_seat_id}
        else:
            peer = classroom.students[1].seat_id
            overrides = {"target_seat_id": peer, "actor_seat_id": peer}
        _refused("expire", grant, match, rent_boundary_at=temporal.now(), **overrides)


def test_a_rent_boundary_ends_only_rent_perks(client, app, shop):
    classroom, _, grant = _bought(client, app, shop)
    with app.app_context(), _now_for("consume", classroom):
        _refused("expire", grant, "not a rent perk", rent_boundary_at=temporal.now())


def _instant_buy(client, app, shop):
    classroom, student, _ = shop
    with app.app_context():
        product = store._publish(classroom, "Instant", "IMMEDIATE_USE")
        db.session.commit()
    with temporal.pinned_clock(store._BOUGHT_AT):
        login_student(client, student)
        response = purchase_entitlement_item(client, policy_uuid=product.policy_uuid,
                                             passphrase=student.passphrase)
    with app.app_context():
        events = EntitlementEvent.query.filter_by(product_id=product.product_lineage_uuid).all()
        balance = get_available_balance(student.seat_id, classroom.class_id, "checking")
    return response, events, balance


def test_instant_use_purchase_consumes_with_the_grant(client, app, shop):
    response, events, _ = _instant_buy(client, app, shop)
    assert response.get_json()["status"] == "success", response.get_json()
    granted, consumed = sorted(events, key=lambda event: event.event_type != "GRANTED")
    assert (consumed.event_type, consumed.timestamp) == ("CONSUMED", granted.timestamp)
    assert consumed.payload == {"consumed_at_purchase": True, "purchase_instant_use": True,
                                "policy_uuid": granted.payload["policy_uuid"]}


def test_instant_use_purchase_is_bound_by_the_command_checks(client, app, shop, monkeypatch):
    """A refusal by consume_entitlement leaves no grant and no charge."""
    def refuse(*args):
        raise ValueError("This item is not available.")

    monkeypatch.setattr(entitlement_service, "require_seat_grant", refuse)
    response, events, balance = _instant_buy(client, app, shop)
    assert response.status_code == 500
    assert events == []
    assert balance == 100
