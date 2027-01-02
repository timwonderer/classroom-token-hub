"""Tests for entitlement_service — grant, remove, consume, expire flows.

Validates DOM-STORE-001 contracts:
- One EntitlementEvent per pass (§VII)
- Lineage via entitlement_id reuse on terminal events
- PERK acquisition_type for rent-granted passes
- Expiration by correlation_id at rent cycle boundary (§VIII.6)
"""

from __future__ import annotations

import pytest

from app.extensions import db
from app.feats.base import FEATContext
from app.models import EntitlementEvent, HallPassLog, Seat
from app.services.context_resolver import CanonicalContext
from app.services.entitlement_service import (
    expire_rent_perks,
    get_hall_pass_balance,
    grant_hall_passes,
    remove_hall_passes,
)
from tests.helpers import temporal
from tests.helpers.canonical_classroom import provision_classroom

# Rent and hall pass settings are prerequisites here: start from the preset classroom database.
pytestmark = pytest.mark.preset_classroom


@pytest.fixture
def classroom(app):
    with app.app_context():
        classroom = provision_classroom("chemistry_p1")
        db.session.commit()
        return classroom


def _seat(app, classroom) -> Seat:
    return db.session.get(Seat, classroom.students[0].seat_id)


def _use_hall_pass(classroom, seat, tag):
    """Use one pass the only legal way: a teacher-approved hall-pass log (FEAT-PROD-002 §III)."""
    from app.feats.prod import record_hall_pass_log

    teacher = db.session.get(Seat, classroom.teacher_seat_id)
    return record_hall_pass_log(
        ctx=CanonicalContext(
            user_id=teacher.user_id, class_id=classroom.class_id,
            seat_id=teacher.id, actor_role="teacher",
        ),
        requested_by_seat_id=seat.id,
        destination="Bathroom",
        reason="teacher_approved",
        idempotency_key=f"hall-pass-use:{tag}",
    ).hall_pass_log


# ---------------------------------------------------------------------------
# grant_hall_passes
# ---------------------------------------------------------------------------


def test_grant_emits_one_event_per_pass(app, classroom):
    """DOM-STORE-001 §VII: one event per unit."""
    with app.app_context():
        seat = _seat(app, classroom)
        with FEATContext("FEAT-TEST-ENTITLEMENT", idempotency_key="grant-5"):
            grant_hall_passes(seat, 5, correlation_id="corr-test-001")

        events = EntitlementEvent.query.filter_by(
            target_seat_id=seat.id,
            class_id=seat.class_id,
            event_type="GRANTED",
        ).all()
        assert len(events) == 5
        assert all(e.correlation_id == "corr-test-001" for e in events)
        assert len({e.entitlement_id for e in events}) == 5


def test_grant_perk_acquisition_type(app, classroom):
    """Rent-granted passes use acquisition_type=PERK."""
    with app.app_context():
        seat = _seat(app, classroom)
        with FEATContext("FEAT-TEST-ENTITLEMENT", idempotency_key="grant-perk"):
            grant_hall_passes(seat, 2, acquisition_type="PERK", correlation_id="rent-corr-001")

        events = EntitlementEvent.query.filter_by(
            target_seat_id=seat.id,
            event_type="GRANTED",
        ).all()
        assert len(events) == 2
        assert all(e.acquisition_type == "PERK" for e in events)


def test_grant_with_actor_seat_id(app, classroom):
    """actor_seat_id can differ from target (teacher granting to student)."""
    with app.app_context():
        seat = _seat(app, classroom)
        teacher_seat_id = classroom.teacher_seat_id
        with FEATContext("FEAT-TEST-ENTITLEMENT", idempotency_key="grant-actor"):
            grant_hall_passes(seat, 1, actor_seat_id=teacher_seat_id)

        event = EntitlementEvent.query.filter_by(
            target_seat_id=seat.id,
            event_type="GRANTED",
        ).first()
        assert event.actor_seat_id == teacher_seat_id
        assert event.target_seat_id == seat.id


def test_grant_balance_reflects_quantity(app, classroom):
    with app.app_context():
        seat = _seat(app, classroom)
        with FEATContext("FEAT-TEST-ENTITLEMENT", idempotency_key="grant-balance"):
            balance = grant_hall_passes(seat, 3)
        assert balance == 3
        assert get_hall_pass_balance(seat.id, seat.class_id) == 3


# ---------------------------------------------------------------------------
# remove_hall_passes
# ---------------------------------------------------------------------------


def test_remove_reuses_entitlement_id(app, classroom):
    """DOM-STORE-001: REVOKED event must reuse the grant's entitlement_id."""
    with app.app_context():
        seat = _seat(app, classroom)
        with FEATContext("FEAT-TEST-ENTITLEMENT", idempotency_key="remove-setup"):
            grant_hall_passes(seat, 2)

        granted_ids = {
            e.entitlement_id
            for e in EntitlementEvent.query.filter_by(
                target_seat_id=seat.id, event_type="GRANTED",
            ).all()
        }

        with FEATContext("FEAT-TEST-ENTITLEMENT", idempotency_key="remove-exec"):
            remove_hall_passes(seat, 1)

        revoked = EntitlementEvent.query.filter_by(
            target_seat_id=seat.id, event_type="REVOKED",
        ).first()
        assert revoked.entitlement_id in granted_ids
        assert get_hall_pass_balance(seat.id, seat.class_id) == 1


@pytest.mark.parametrize("acquisition_type", ["PERK", "PURCHASE"])
def test_remove_refuses_non_direct_grants(app, classroom, acquisition_type):
    with app.app_context():
        seat = _seat(app, classroom)
        with FEATContext("FEAT-TEST-ENTITLEMENT", idempotency_key="remove:setup"):
            grant_hall_passes(seat, 1, acquisition_type=acquisition_type)
        with pytest.raises(ValueError, match="teacher-granted"), FEATContext(
            "FEAT-TEST-ENTITLEMENT", idempotency_key="remove:exec",
        ):
            remove_hall_passes(seat, 1)
        assert get_hall_pass_balance(seat.id, seat.class_id) == 1
        assert EntitlementEvent.query.filter_by(
            class_id=seat.class_id, target_seat_id=seat.id, event_type="REVOKED",
        ).count() == 0


def test_removal_refuses_an_already_used_direct_grant(app, classroom):
    with app.app_context():
        seat = _seat(app, classroom)
        with FEATContext("FEAT-TEST-ENTITLEMENT", idempotency_key="used-removal:grant"):
            grant_hall_passes(seat, 1)
        _use_hall_pass(classroom, seat, "used-removal")
        before = get_hall_pass_balance(seat.id, seat.class_id)
        with pytest.raises(ValueError, match="teacher-granted"), FEATContext(
            "FEAT-TEST-ENTITLEMENT", idempotency_key="used-removal:remove",
        ):
            remove_hall_passes(seat, 1)
        assert get_hall_pass_balance(seat.id, seat.class_id) == before
        assert EntitlementEvent.query.filter_by(
            class_id=seat.class_id, target_seat_id=seat.id, event_type="REVOKED",
        ).count() == 0


# ---------------------------------------------------------------------------
# Using a hall pass: the log is the only consumption record (owner ruling 2026-10-09)
# ---------------------------------------------------------------------------


def test_use_names_the_pass_in_the_log_and_writes_no_entitlement_event(app, classroom):
    with app.app_context():
        seat = _seat(app, classroom)
        with FEATContext("FEAT-TEST-ENTITLEMENT", idempotency_key="use-setup"):
            grant_hall_passes(seat, 1)
        granted = EntitlementEvent.query.filter_by(
            target_seat_id=seat.id, event_type="GRANTED",
        ).one()

        log = _use_hall_pass(classroom, seat, "use-1")
        db.session.commit()

        assert log.hall_pass_id == granted.entitlement_id
        assert EntitlementEvent.query.filter_by(
            entitlement_id=granted.entitlement_id, event_type="CONSUMED",
        ).count() == 0, "using a pass writes nothing to the entitlement history"
        assert get_hall_pass_balance(seat.id, seat.class_id) == 0


def test_use_carries_the_pass_correlation_id(app, classroom):
    with app.app_context():
        seat = _seat(app, classroom)
        with FEATContext("FEAT-TEST-ENTITLEMENT", idempotency_key="use-corr-setup"):
            grant_hall_passes(seat, 1, correlation_id="orig-corr-123")

        log = _use_hall_pass(classroom, seat, "use-corr")

        assert log.correlation_id == "orig-corr-123"


def test_use_fails_when_no_passes(app, classroom):
    with app.app_context():
        seat = _seat(app, classroom)
        with pytest.raises(ValueError, match="No available hall-pass"):
            _use_hall_pass(classroom, seat, "use-empty")


def test_uses_take_passes_oldest_first_and_never_the_same_one(app, classroom):
    with app.app_context():
        seat = _seat(app, classroom)
        with FEATContext("FEAT-TEST-ENTITLEMENT", idempotency_key="use-fifo-setup"):
            grant_hall_passes(seat, 2)

        first = _use_hall_pass(classroom, seat, "use-fifo-1")
        second = _use_hall_pass(classroom, seat, "use-fifo-2")
        db.session.commit()

        assert first.hall_pass_id != second.hall_pass_id
        assert get_hall_pass_balance(seat.id, seat.class_id) == 0
        with pytest.raises(ValueError, match="No available hall-pass"):
            _use_hall_pass(classroom, seat, "use-fifo-3")


def test_a_pass_cannot_be_logged_twice(app, classroom):
    """The pass's entitlement_id is spent at most once (uq_hall_pass_logs_hall_pass_id)."""
    from sqlalchemy.exc import IntegrityError

    with app.app_context():
        seat = _seat(app, classroom)
        with FEATContext("FEAT-TEST-ENTITLEMENT", idempotency_key="use-twice-setup"):
            grant_hall_passes(seat, 1)
        log = _use_hall_pass(classroom, seat, "use-twice")
        db.session.commit()

        with pytest.raises(IntegrityError):
            with FEATContext("FEAT-TEST-SETUP", idempotency_key="use-twice-dup"):
                db.session.add(HallPassLog(
                    requested_by_seat_id=log.requested_by_seat_id,
                    class_id=log.class_id,
                    correlation_id="dup",
                    policy_uuid=log.policy_uuid,
                    hall_pass_id=log.hall_pass_id,
                    destination="Bathroom",
                ))
                db.session.flush()
        db.session.rollback()


# ---------------------------------------------------------------------------
# expire_rent_perks
# ---------------------------------------------------------------------------


def test_expire_by_correlation_id(app, classroom):
    """DOM-OBL-001 §IX.9: perk passes expire at rent boundary by correlation_id."""
    with app.app_context():
        seat = _seat(app, classroom)
        with FEATContext("FEAT-TEST-ENTITLEMENT", idempotency_key="expire-setup"):
            grant_hall_passes(
                seat, 3,
                acquisition_type="PERK",
                correlation_id="rent-cycle-001",
            )

        with FEATContext("FEAT-TEST-ENTITLEMENT", idempotency_key="expire-exec"):
            expired_count = expire_rent_perks(
                correlation_id="rent-cycle-001",
                class_id=seat.class_id,
                actor_seat_id=classroom.teacher_seat_id, boundary_at=temporal.now()
            )

        assert expired_count == 3
        assert get_hall_pass_balance(seat.id, seat.class_id) == 0

        expired_events = EntitlementEvent.query.filter_by(
            target_seat_id=seat.id, event_type="EXPIRED",
        ).all()
        assert len(expired_events) == 3
        assert all(e.acquisition_type == "PERK" for e in expired_events)
        assert all(e.correlation_id == "rent-cycle-001" for e in expired_events)


def test_expire_rent_perks_covers_every_rent_grantable_type(app, classroom):
    """DOM-OBL-001 §IX.9 expires rent perks, not only hall-pass perks.

    A delayed-use or privilege item granted for paying rent carries the same
    rent-cycle boundary (SPEC-STORE-001 §V.A); only hall passes used to expire.
    """
    from app.services.entitlement_service import grant_store_entitlements

    with app.app_context():
        seat = _seat(app, classroom)
        with FEATContext("FEAT-TEST-ENTITLEMENT", idempotency_key="expire-typed-setup"):
            grant_hall_passes(seat, 1, acquisition_type="PERK", correlation_id="rent-cycle-typed")
            for entitlement_type in ("DELAYED_USE", "PRIVILEGE"):
                grant_store_entitlements(
                    seat, 1,
                    entitlement_type=entitlement_type,
                    product_lineage_uuid=f"lineage-{entitlement_type}",
                    policy_uuid=f"policy-{entitlement_type}",
                    acquisition_type="PERK",
                    correlation_id="rent-cycle-typed",
                )

        with FEATContext("FEAT-TEST-ENTITLEMENT", idempotency_key="expire-typed-exec"):
            expired_count = expire_rent_perks(
                correlation_id="rent-cycle-typed",
                class_id=seat.class_id,
                actor_seat_id=classroom.teacher_seat_id, boundary_at=temporal.now()
            )

        assert expired_count == 3
        expired_types = {
            event.entitlement_type
            for event in EntitlementEvent.query.filter_by(
                target_seat_id=seat.id, event_type="EXPIRED", correlation_id="rent-cycle-typed",
            )
        }
        assert expired_types == {"HALL_PASS", "DELAYED_USE", "PRIVILEGE"}


def test_expire_does_not_affect_non_perk_passes(app, classroom):
    """Only PERK passes expire; GRANT passes are untouched."""
    with app.app_context():
        seat = _seat(app, classroom)
        with FEATContext("FEAT-TEST-ENTITLEMENT", idempotency_key="expire-mixed-setup"):
            grant_hall_passes(seat, 2, acquisition_type="GRANT", correlation_id="teacher-grant")
            grant_hall_passes(seat, 3, acquisition_type="PERK", correlation_id="rent-cycle-002")

        with FEATContext("FEAT-TEST-ENTITLEMENT", idempotency_key="expire-mixed-exec"):
            expired_count = expire_rent_perks(
                correlation_id="rent-cycle-002",
                class_id=seat.class_id,
                actor_seat_id=classroom.teacher_seat_id, boundary_at=temporal.now()
            )

        assert expired_count == 3
        assert get_hall_pass_balance(seat.id, seat.class_id) == 2


def test_expire_skips_already_consumed(app, classroom):
    """Already consumed passes should not be expired again."""
    with app.app_context():
        seat = _seat(app, classroom)
        with FEATContext("FEAT-TEST-ENTITLEMENT", idempotency_key="expire-consumed-setup"):
            grant_hall_passes(seat, 2, acquisition_type="PERK", correlation_id="rent-cycle-003")

        _use_hall_pass(classroom, seat, "expire-consumed-use")

        with FEATContext("FEAT-TEST-ENTITLEMENT", idempotency_key="expire-consumed-exec"):
            expired_count = expire_rent_perks(
                correlation_id="rent-cycle-003",
                class_id=seat.class_id,
                actor_seat_id=classroom.teacher_seat_id, boundary_at=temporal.now()
            )

        assert expired_count == 1
        assert get_hall_pass_balance(seat.id, seat.class_id) == 0


def test_expire_different_correlation_ids_isolated(app, classroom):
    """Passes from different rent cycles are isolated by correlation_id."""
    with app.app_context():
        seat = _seat(app, classroom)
        with FEATContext("FEAT-TEST-ENTITLEMENT", idempotency_key="expire-iso-setup"):
            grant_hall_passes(seat, 2, acquisition_type="PERK", correlation_id="cycle-A")
            grant_hall_passes(seat, 3, acquisition_type="PERK", correlation_id="cycle-B")

        with FEATContext("FEAT-TEST-ENTITLEMENT", idempotency_key="expire-iso-exec"):
            expired_count = expire_rent_perks(
                correlation_id="cycle-A",
                class_id=seat.class_id,
                actor_seat_id=classroom.teacher_seat_id, boundary_at=temporal.now()
            )

        assert expired_count == 2
        assert get_hall_pass_balance(seat.id, seat.class_id) == 3


def test_expire_entitlement_id_lineage(app, classroom):
    """EXPIRED events must reuse the grant's entitlement_id for lineage."""
    with app.app_context():
        seat = _seat(app, classroom)
        with FEATContext("FEAT-TEST-ENTITLEMENT", idempotency_key="expire-lineage-setup"):
            grant_hall_passes(seat, 1, acquisition_type="PERK", correlation_id="rent-cycle-lin")

        granted = EntitlementEvent.query.filter_by(
            target_seat_id=seat.id, event_type="GRANTED",
        ).first()

        with FEATContext("FEAT-TEST-ENTITLEMENT", idempotency_key="expire-lineage-exec"):
            expire_rent_perks(
                correlation_id="rent-cycle-lin",
                class_id=seat.class_id,
                actor_seat_id=classroom.teacher_seat_id, boundary_at=temporal.now()
            )

        expired = EntitlementEvent.query.filter_by(
            target_seat_id=seat.id, event_type="EXPIRED",
        ).first()
        assert expired.entitlement_id == granted.entitlement_id


def test_double_expire_produces_single_expired_event(app, classroom):
    """Calling expire twice must not create duplicate EXPIRED events."""
    with app.app_context():
        seat = _seat(app, classroom)
        with FEATContext("FEAT-TEST-ENTITLEMENT", idempotency_key="double-expire-setup"):
            grant_hall_passes(seat, 2, acquisition_type="PERK", correlation_id="rent-double")

        with FEATContext("FEAT-TEST-ENTITLEMENT", idempotency_key="double-expire-1"):
            count1 = expire_rent_perks(
                correlation_id="rent-double",
                class_id=seat.class_id,
                actor_seat_id=classroom.teacher_seat_id, boundary_at=temporal.now()
            )

        with FEATContext("FEAT-TEST-ENTITLEMENT", idempotency_key="double-expire-2"):
            count2 = expire_rent_perks(
                correlation_id="rent-double",
                class_id=seat.class_id,
                actor_seat_id=classroom.teacher_seat_id, boundary_at=temporal.now()
            )

        assert count1 == 2
        assert count2 == 0

        expired_events = EntitlementEvent.query.filter_by(
            target_seat_id=seat.id,
            event_type="EXPIRED",
            correlation_id="rent-double",
        ).all()
        assert len(expired_events) == 2


def test_unique_index_rejects_duplicate_terminal_events(app, classroom):
    """DB unique partial index prevents duplicate terminal events per lineage.

    The ix_entitlement_events_one_terminal_per_lineage index enforces at most
    one terminal event (CONSUMED/EXPIRED/REVOKED) per (entitlement_id, class_id).
    This is the last line of defense if FOR UPDATE serialization fails.
    """
    from sqlalchemy.exc import IntegrityError as SAIntegrityError

    with app.app_context():
        seat = _seat(app, classroom)
        with FEATContext("FEAT-TEST-ENTITLEMENT", idempotency_key="dup-terminal-setup"):
            grant_hall_passes(seat, 1, acquisition_type="PERK", correlation_id="rent-dup")

        granted = EntitlementEvent.query.filter_by(
            target_seat_id=seat.id, event_type="GRANTED",
        ).first()
        assert granted is not None

        # First EXPIRED event succeeds.
        with FEATContext("FEAT-TEST-ENTITLEMENT", idempotency_key="dup-terminal-1"):
            expire_rent_perks(
                correlation_id="rent-dup",
                class_id=seat.class_id,
                actor_seat_id=classroom.teacher_seat_id, boundary_at=temporal.now()
            )

        # Manually inserting a second terminal event for the same lineage
        # must be rejected by the unique partial index.
        with pytest.raises(SAIntegrityError):
            with FEATContext("FEAT-TEST-ENTITLEMENT", idempotency_key="dup-terminal-2"):
                duplicate = EntitlementEvent(
                    class_id=seat.class_id,
                    target_seat_id=seat.id,
                    actor_seat_id=classroom.teacher_seat_id,
                    entitlement_id=granted.entitlement_id,
                    entitlement_type="HALL_PASS",
                    acquisition_type="PERK",
                    event_type="EXPIRED",
                    correlation_id="rent-dup",
                )
                db.session.add(duplicate)
                db.session.flush()

        # Verify only the original EXPIRED event exists.
        expired_events = EntitlementEvent.query.filter_by(
            target_seat_id=seat.id,
            event_type="EXPIRED",
            correlation_id="rent-dup",
        ).all()
        assert len(expired_events) == 1
