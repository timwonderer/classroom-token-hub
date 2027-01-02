"""Tests for the Phase 5 entitlement read service."""

from __future__ import annotations

import pytest

from app.extensions import db
from app.feats.base import FEATContext
from app.models import EntitlementEvent
from app.services.entitlement_read_service import get_hall_pass_balance
from app.feats.direct_entitlement_grant_feat import execute_hall_pass_adjustment
from app.services.context_resolver import CanonicalContext
from tests.helpers.canonical_classroom import provision_classroom


@pytest.fixture
def classroom(app):
    with app.app_context():
        return provision_classroom("chemistry_p1")


def test_get_hall_pass_balance_derives_from_events(app, classroom):
    with app.app_context():
        classroom_obj = classroom
        ctx = CanonicalContext(
            user_id=classroom_obj.teacher_user_id,
            class_id=classroom_obj.class_id,
            seat_id=classroom_obj.teacher_seat_id,
            actor_role="teacher",
        )

        execute_hall_pass_adjustment(
            canonical_context=ctx,
            target_seat_id=classroom_obj.students[0].seat_id,
            quantity=2,
            operation="add",
            idempotency_key="phase5-read-service:grant",
        )

        assert get_hall_pass_balance(classroom_obj.students[0].seat_id, classroom_obj.class_id) == 2

        # Consume one entitlement and ensure the derived balance updates.
        granted = (
            EntitlementEvent.query
            .filter_by(
                class_id=classroom_obj.class_id,
                target_seat_id=classroom_obj.students[0].seat_id,
                event_type="GRANTED",
                acquisition_type="GRANT",
            )
            .order_by(EntitlementEvent.timestamp.asc())
            .first()
        )
        with FEATContext("FEAT-TEST-SETUP", idempotency_key="phase5-read-service:consume"):
            consumed = EntitlementEvent(
                class_id=classroom_obj.class_id,
                entitlement_id=granted.entitlement_id,
                target_seat_id=classroom_obj.students[0].seat_id,
                actor_seat_id=classroom_obj.teacher_seat_id,
                product_id=granted.product_id,
                entitlement_type=granted.entitlement_type,
                acquisition_type=granted.acquisition_type,
                event_type="CONSUMED",
                correlation_id=granted.correlation_id,
                payload={"reason": "test"},
            )
            db.session.add(consumed)
            db.session.flush()

        assert get_hall_pass_balance(classroom_obj.students[0].seat_id, classroom_obj.class_id) == 1
