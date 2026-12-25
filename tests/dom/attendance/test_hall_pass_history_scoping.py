"""Tests for hall-pass history API class scoping."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app import rls
from app.extensions import db
from app.feats.base import FEATContext
from app.feats.prod import record_hall_pass_log
from app.models import HallPassSettings
from app.services.context_resolver import CanonicalContext
from app.services.entitlement_service import grant_hall_passes
from tests.helpers.classroom_initializer import initialize, initialize_as_teacher


ISSUED_AT = datetime(2026, 7, 19, 15, 0, tzinfo=timezone.utc)


def _teacher_ctx(classroom) -> CanonicalContext:
    return CanonicalContext(
        user_id=classroom.teacher_user.id,
        class_id=classroom.class_id,
        seat_id=classroom.teacher_seat.id,
        actor_role="teacher",
    )


def _seed_hall_pass_settings(classroom) -> None:
    """Supersede the class's hall-pass policy with a single-pass-type variant.

    Hall-pass policy is append-only with at most one IN_USE row per class
    (DOM-POL-001 §VI.1), so the initializer's policy must be retired in the same
    transaction rather than shadowed by a second live row.
    """
    # The teacher sets each class's hall pass policy inside that class (app/rls.py).
    with rls.class_context(db.session, classroom.class_id):
        predecessor = (
            HallPassSettings.query
            .filter_by(class_id=classroom.class_id, availability_state='IN_USE')
            .first()
        )
        if predecessor is not None:
            predecessor.availability_state = 'RETIRED'
            db.session.flush()

        db.session.add(HallPassSettings(
            class_id=classroom.class_id,
            # A pass is issued only under settings already in effect (FEAT-PROD-002
            # §III); the passes below are issued at ISSUED_AT, not at insert time.
            effective_date=ISSUED_AT - timedelta(hours=1),
            max_queue_limit=10,
            pass_type_payload=[{"pass_name": "Bathroom", "max_queue": 10, "consume_pass": True}],
        ))
        db.session.flush()


def _issue_hall_pass(classroom, *, hall_pass_id: str, correlation_id: str):
    # The pass is granted and issued inside its class (app/rls.py).
    with rls.class_context(db.session, classroom.class_id):
        student = classroom.students[0]
        with FEATContext("FEAT-BYPASS-LEGACY", correlation_id=f"bypass:{correlation_id}"):
            grant_hall_passes(
                student.seat,
                1,
                correlation_id=correlation_id,
            )

        return record_hall_pass_log(
            ctx=_teacher_ctx(classroom),
            requested_by_seat_id=student.seat.id,
            destination="Bathroom",
            reason="teacher_approved",
            idempotency_key=f"hall-pass-history:{hall_pass_id}",
            reference_time_utc=ISSUED_AT,
        ).hall_pass_log


def test_DOM_PROD_002__hall_pass_history_requires_admin_login(client):
    """History endpoint requires an authenticated teacher session."""
    response = client.get("/api/hall-pass/history")
    assert response.status_code in [302, 401, 403]


def test_DOM_PROD_002__hall_pass_history_scoped_to_active_class(client):
    """Teacher logged into class A only sees class A hall-pass history."""
    class_a = initialize_as_teacher("chemistry_p1", client, client.application)
    class_b = initialize("biology_block_a", client.application)

    with FEATContext("FEAT-IDEN-001", idempotency_key="hall-pass-history:settings"):
        _seed_hall_pass_settings(class_a)
        _seed_hall_pass_settings(class_b)

    pass_a = _issue_hall_pass(
        class_a,
        hall_pass_id="HP-HISTORY-A",
        correlation_id="corr-hall-pass-history-a",
    )
    pass_b = _issue_hall_pass(
        class_b,
        hall_pass_id="HP-HISTORY-B",
        correlation_id="corr-hall-pass-history-b",
    )

    response = client.get("/api/hall-pass/history")
    assert response.status_code == 200

    json_data = response.get_json()
    assert json_data["status"] == "success"

    record_ids = [record.get("id") for record in json_data["records"]]
    assert pass_a.id in record_ids
    assert pass_b.id not in record_ids
