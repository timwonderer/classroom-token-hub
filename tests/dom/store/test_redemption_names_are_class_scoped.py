"""Redemption views resolve student names only from the class being listed (INV-ARC-004 §V).

``pending_actions.seat_id`` is not constrained to the row's class, and a legacy
rejected request is listed without checking its seat against a grant. The name
lookup must therefore scope by class itself, or a mis-anchored row would put
another class's student name on this class's page.
"""
from __future__ import annotations

import pytest

from app.extensions import db
from app.feats.base import FEATContext
from app.models import IdentityProfile, PendingAction
from app.services.redemption_query_service import REDEMPTION_FEAT, list_resolved_redemptions
from tests.helpers.classroom_initializer import initialize


@pytest.mark.parametrize("foreign_key", ["ap_csp_p3", "biology_block_a"])  # same teacher, other teacher
def test_INV_ARC_004__resolved_redemptions_never_name_a_student_of_another_class(app, foreign_key):
    own = initialize("chemistry_p1", app)
    foreign = initialize(foreign_key, app)
    with app.app_context():
        foreign_seat_id = foreign.students[0].seat.id
        foreign_name = IdentityProfile.query.filter_by(seat_id=foreign_seat_id).one().full_name
        with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"misanchored:{foreign_key}"):
            db.session.add(PendingAction(
                class_id=own.class_id, seat_id=foreign_seat_id, entitlement_id="ent-misanchored",
                correlation_id=f"misanchored-{foreign_key}", authoritative_feat=REDEMPTION_FEAT,
                payload={"details": "legacy", "outcome": "REJECTED"},
            ))

        views = list_resolved_redemptions(own.class_id)

        assert [view.student_name for view in views] == ["Unknown student"]
        assert foreign_name not in {view.student_name for view in views}
