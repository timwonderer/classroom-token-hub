"""The current rent policy is the row in force now (DOM-CLASS-003 §VII).

The greatest ``rent_effective_at`` at or before the instant wins; among equals,
the latest recorded. A row dated to a later charge date is pending, not current
(owner ruling 2026-12-28).
"""

from datetime import timedelta
from decimal import Decimal

from app.extensions import db
from app.feats.base import FEATContext
from app.services.admin_settings_service import supersede_rent_settings
from app.services.class_configuration_query_service import get_latest_rent_settings, get_rent_settings
from app.utils.canonical_temporal_resolver import utc_now
from tests.helpers.canonical_classroom import provision_classroom
from tests.helpers.class_domain import customize_rent_settings


def test_newest_recorded_rent_policy_is_current(app):
    with app.app_context():
        classroom = provision_classroom("chemistry_p1")
        first = customize_rent_settings(classroom.class_id, rent_amount=Decimal("40.00"))
        second = customize_rent_settings(classroom.class_id, rent_amount=Decimal("45.00"))
        db.session.commit()

        current = get_rent_settings(classroom.class_id)
        assert current.policy_uuid == second.policy_uuid
        assert current.policy_uuid != first.policy_uuid
        assert current.rent_amount == Decimal("45.00")
        assert current.rent_effective_at == current.rent_configured_at


def test_a_row_dated_to_a_later_charge_date_is_not_current_before_then(app):
    with app.app_context():
        classroom = provision_classroom("chemistry_p1")
        now_row = customize_rent_settings(classroom.class_id, rent_amount=Decimal("40.00"))
        boundary = utc_now() + timedelta(days=5)
        with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"rent-dated:{classroom.class_id}"):
            dated = supersede_rent_settings(
                class_id=classroom.class_id,
                updates={"rent_amount": Decimal("45.00")},
                effective_at=boundary,
            )
        db.session.commit()

        assert get_rent_settings(classroom.class_id).policy_uuid == now_row.policy_uuid
        assert get_rent_settings(classroom.class_id, as_of=boundary).policy_uuid == dated.policy_uuid
        assert get_latest_rent_settings(classroom.class_id).policy_uuid == dated.policy_uuid
