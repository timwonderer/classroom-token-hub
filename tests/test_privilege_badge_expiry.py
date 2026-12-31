"""A lapsed privilege is not badged, whether or not the expiry sweep has run.

DOM-STORE-001 §VIII.C: EXPIRED means the entitlement ceased to be exercisable.
§XI derives that from the governing product version and canonical time, so the
teacher's roster and student page may not wait for the sweep to write EXPIRED.
"""

import html
import re
import uuid
from decimal import Decimal

import pytest

from app.extensions import db
from app.feats.base import FEATContext
from app.feats.store_purchase_feat import execute_store_purchase
from app.services.context_resolver import CanonicalContext
from tests.helpers import temporal
from tests.helpers.canonical_classroom import login_teacher, provision_classroom
from tests.helpers.class_domain import enable_class_feature
from tests.helpers.ledger import create_ledger_idempotent_transaction
from tests.helpers.store_products import publish_store_product

pytestmark = pytest.mark.regression


def _buy_privilege(classroom, student, name, expiry_days, bought_at):
    with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"badge:{name}"):
        product = publish_store_product(
            class_id=classroom.class_id, entitlement_type="PRIVILEGE", name=name,
            price="5.00", auto_expiry_days=expiry_days,
            created_by_seat_id=classroom.teacher_seat_id,
        )
    db.session.commit()
    with temporal.pinned_clock(bought_at):
        result = execute_store_purchase(
            canonical_context=CanonicalContext(
                user_id=student.user_id, class_id=classroom.class_id,
                seat_id=student.seat_id, actor_role="student",
            ),
            policy_uuid=product.policy_uuid, quantity=1, idempotency_key=uuid.uuid4().hex,
        )
    assert result.success, result.error_message


def _pages(client, classroom, student):
    """The roster and one student's page, as the class's teacher sees them."""
    login_teacher(client, classroom)
    roster = client.get("/admin/students")
    assert roster.status_code == 200
    roster = roster.get_data(as_text=True)
    url = re.search(rf'href="(/admin/students/{student.seat.public_id}\?[^"]+)"', roster).group(1)
    detail = client.get(html.unescape(url))
    assert detail.status_code == 200
    return roster, detail.get_data(as_text=True)


def test_expired_unswept_privilege_has_no_badge(app, client):
    with app.app_context():
        classroom = provision_classroom("chemistry_p1")
        other = provision_classroom("ap_csp_p3")
        student = classroom.students[0]
        enable_class_feature(class_id=classroom.class_id, feature="store")
        with FEATContext("FEAT-TEST-SETUP", idempotency_key="badge:fund"):
            create_ledger_idempotent_transaction(
                idempotency_key="badge-fund", seat_id=student.seat_id,
                class_id=classroom.class_id, amount=Decimal("100.00"),
                account_type="checking", type="payroll", description="funds",
            )
        db.session.commit()

        bought_at = temporal.shifted(temporal.now(), hours=1)
        _buy_privilege(classroom, student, "Lapsed Seat Choice", 3, bought_at)
        _buy_privilege(classroom, student, "Current Line Leader", 30, bought_at)

        later = temporal.calendar_days_later(bought_at, 10, class_id=classroom.class_id)
        with temporal.pinned_clock(later):
            roster, detail = _pages(client, classroom, student)
            other_roster, other_detail = _pages(client, other, other.students[0])

        panel = detail.split("Active rent privileges", 1)[1].split('id="studentDetailTabs"', 1)[0]
        assert "Current Line Leader" in roster and "Current Line Leader" in panel
        assert "Lapsed Seat Choice" not in roster
        assert "Lapsed Seat Choice" not in panel
        assert "Current Line Leader" not in other_roster + other_detail
