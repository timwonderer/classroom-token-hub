"""Entitlement reads and item use are bounded by the caller's class and seat.

INV-CORE-000 §III.1: domain services take ``class_id`` explicitly, so another
class's entitlement id finds nothing. FEAT-STOR-002 §V: the FEAT establishes
that the entitlement belongs to the expected class and target seat.
"""

import pytest

from app.extensions import db
from app.feats.base import FEATContext
from app.feats.entitlement_lifecycle_feat import execute_use_item_immediate, execute_use_item_request
from app.models import EntitlementEvent, PendingAction
from app.services import entitlement_service
from app.services.entitlement_read_service import (
    derive_display_status,
    entitlement_terminal_event,
    is_entitlement_exercisable,
    latest_entitlement_grant,
    pending_action_for_entitlement,
)
from tests.dom.entitlement.helpers import use_entitlement_item
from tests.helpers.canonical_classroom import login_student
from tests.helpers.classroom_initializer import initialize
from tests.test_store_item_expiry import _bought_after_setup, _buy, shop  # noqa: F401  (fixtures)

pytestmark = [pytest.mark.regression]


def test_another_class_finds_nothing_for_a_waiting_entitlement(client, app, shop):
    classroom, student, product = shop
    entitlement_id = _buy(client, student, product)
    login_student(client, student)
    response = use_entitlement_item(client, entitlement_id=entitlement_id, passphrase=student.passphrase)
    assert response.get_json()["status"] == "success", response.get_json()
    other = initialize("ap_csp_p3", app)

    with app.app_context():
        own, foreign = classroom.class_id, other.class_id
        assert latest_entitlement_grant(entitlement_id, own) is not None
        assert pending_action_for_entitlement(entitlement_id, own) is not None
        assert derive_display_status(entitlement_id, own) == "processing"

        assert latest_entitlement_grant(entitlement_id, foreign) is None
        assert pending_action_for_entitlement(entitlement_id, foreign) is None
        assert derive_display_status(entitlement_id, foreign) == "unknown"
        assert not is_entitlement_exercisable(entitlement_id, foreign)


def test_another_class_finds_no_terminal_event(client, app, shop):
    classroom, student, product = shop
    entitlement_id = _buy(client, student, product)
    other = initialize("ap_csp_p3", app)

    with app.app_context():
        grant = latest_entitlement_grant(entitlement_id, classroom.class_id)
        with FEATContext("FEAT-STOR-002", idempotency_key=f"t:end:{entitlement_id}"):
            entitlement_service.expire_entitlement(
                entitlement_id=entitlement_id, class_id=classroom.class_id,
                target_seat_id=student.seat_id, actor_seat_id=classroom.teacher_seat_id,
                product_id=grant.product_id, entitlement_type=grant.entitlement_type,
                acquisition_type=grant.acquisition_type, correlation_id=f"corr_t:{entitlement_id}",
            )
        db.session.commit()

        assert entitlement_terminal_event(entitlement_id, classroom.class_id) is not None
        assert entitlement_terminal_event(entitlement_id, other.class_id) is None


def test_item_use_refuses_an_entitlement_of_another_seat_or_class(client, app, shop):
    classroom, student, product = shop
    entitlement_id = _buy(client, student, product)
    other = initialize("ap_csp_p3", app)
    peer = classroom.students[1]

    with app.app_context():
        for class_id, seat_id in (
            (classroom.class_id, peer.seat_id),
            (other.class_id, other.students[0].seat_id),
        ):
            with pytest.raises(ValueError, match="not available"):
                execute_use_item_request(
                    class_id=class_id, seat_id=seat_id, entitlement_id=entitlement_id,
                    action_payload={"action": "REQUEST"}, idempotency_key=f"t:request:{seat_id}",
                )
            db.session.rollback()
            with pytest.raises(ValueError, match="not available"):
                execute_use_item_immediate(
                    entitlement_id=entitlement_id, class_id=class_id, target_seat_id=seat_id,
                    product_id=None, entitlement_type="DELAYED_USE", acquisition_type="PURCHASE",
                    item_type="immediate", details=None, idempotency_key=f"t:immediate:{seat_id}",
                )
            db.session.rollback()

        assert PendingAction.query.filter_by(entitlement_id=entitlement_id).count() == 0
        assert EntitlementEvent.query.filter_by(entitlement_id=entitlement_id).count() == 1
