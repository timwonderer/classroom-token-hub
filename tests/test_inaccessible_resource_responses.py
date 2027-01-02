"""A record outside the caller's class or seat answers exactly like one that does not exist.

SPEC-OPS-007 §X.3.2. A caller who can see the record and fails a business rule
still gets that rule's own refusal.
"""

from __future__ import annotations

import re
from decimal import Decimal

import pytest

from app.extensions import db
from app.feats.base import FEATContext
from app.feats.transfer_feat import execute_account_transfer
from tests.dom.attendance.test_hall_pass_verify import _issue_hall_pass
from tests.helpers import temporal
from tests.helpers.canonical_classroom import _post, login_student, login_teacher
from tests.helpers.class_domain import enable_class_feature
from tests.helpers.classroom_initializer import initialize
from tests.helpers.ledger import create_ledger_idempotent_transaction
from tests.helpers.store_products import publish_store_product

pytestmark = pytest.mark.preset_classroom("chemistry_p1", "ap_csp_p3")

MISSING_ID = 987654321
XHR = {"X-Requested-With": "XMLHttpRequest"}


@pytest.fixture
def classes(app):
    """Two classes of the same teacher, at class midday."""
    mine, other = initialize("chemistry_p1", app), initialize("ap_csp_p3", app)
    day = temporal.class_date_of(
        temporal.calendar_days_later(temporal.now(), 3, class_id=mine.class_id), mine.class_id)
    with temporal.pinned_clock(temporal.class_wall_time(mine.class_id, day, 12)):
        yield mine, other


def _answer(response):
    # The support reference and script nonce differ between any two requests, and the
    # 404 page repeats the caller's own URL.
    text = response.get_data(as_text=True).replace(response.request.path, "PATH")
    body = re.sub(r'(nonce="|[Rr]eference\D{0,40}?)[\w+/=-]{8,}', r"\1X", text)
    return response.status_code, response.mimetype, body


def _assert_indistinguishable(inaccessible, missing):
    assert inaccessible.status_code == 404, inaccessible.get_data(as_text=True)
    assert _answer(inaccessible) == _answer(missing)


def _assert_pass_not_found(inaccessible, missing):
    _assert_indistinguishable(inaccessible, missing)
    assert inaccessible.is_json
    assert inaccessible.get_json()["message"] == "Pass not found."


def _transaction(classroom, key, type_="payroll"):
    student = classroom.students[0]
    with FEATContext("FEAT-TEST-SETUP", idempotency_key=key):
        row = create_ledger_idempotent_transaction(
            idempotency_key=key, seat_id=student.seat_id, class_id=classroom.class_id,
            amount=Decimal("5.00"), account_type="checking", type=type_, description=key,
        )
        db.session.flush()
    db.session.commit()
    return row[0].id


@pytest.mark.parametrize("headers", [XHR, {}], ids=["xhr", "form"])
def test_void_transaction(app, classes, headers):
    mine, other = classes
    theirs = _transaction(other, "r1-void-other")
    teacher = app.test_client()
    login_teacher(teacher, mine)
    _assert_indistinguishable(
        _post(teacher, f"/admin/void-transaction/{theirs}", headers=headers),
        _post(teacher, f"/admin/void-transaction/{MISSING_ID}", headers=headers),
    )


def test_own_transfer_leg_says_why_it_is_not_reversible(app, classes):
    mine, _ = classes
    student = mine.students[0]
    _transaction(mine, "r1-fund")
    with FEATContext("FEAT-LED-005", idempotency_key="r1-transfer:own:move"):
        leg = execute_account_transfer(
            seat_id=student.seat_id, class_id=mine.class_id, user_id=student.user.id,
            amount=Decimal("1.00"), from_account="checking", to_account="savings",
        ).withdrawal_transaction_id
    db.session.commit()
    teacher = app.test_client()
    login_teacher(teacher, mine)
    refused = _post(teacher, f"/admin/void-transaction/{leg}", headers=XHR)
    assert refused.status_code == 400
    assert refused.get_json()["message"] == "This kind of transaction can't be reversed."


@pytest.mark.parametrize("action", ["leave", "return"])
def test_teacher_hall_pass_action(app, classes, action):
    mine, other = classes
    theirs = _issue_hall_pass(other).id
    teacher = app.test_client()
    login_teacher(teacher, mine)
    _assert_pass_not_found(
        _post(teacher, f"/api/hall-pass/{theirs}/{action}"),
        _post(teacher, f"/api/hall-pass/{MISSING_ID}/{action}"),
    )


@pytest.mark.parametrize("path", ["/api/hall-pass/checkout", "/api/hall-pass/checkin"])
@pytest.mark.parametrize("whose", ["classmate", "other_class"])
def test_student_hall_pass_move(app, classes, path, whose):
    mine, other = classes
    theirs = (_issue_hall_pass(mine, student_index=1) if whose == "classmate" else _issue_hall_pass(other)).id
    student = app.test_client()
    login_student(student, mine.students[0])
    _assert_pass_not_found(
        _post(student, path, json={"pass_id": theirs}),
        _post(student, path, json={"pass_id": MISSING_ID}),
    )


def test_own_ended_pass_says_why(app, classes):
    mine, _ = classes
    own = _issue_hall_pass(mine).id
    student = app.test_client()
    login_student(student, mine.students[0])
    for path in ("checkout", "checkin"):
        assert _post(student, f"/api/hall-pass/{path}", json={"pass_id": own}).status_code == 200
    refused = _post(student, "/api/hall-pass/checkout", json={"pass_id": own})
    assert (refused.status_code, refused.get_json()["message"]) == (400, "This pass has already ended.")
    teacher = app.test_client()
    login_teacher(teacher, mine)
    refused = _post(teacher, f"/api/hall-pass/{own}/leave")
    assert (refused.status_code, refused.get_json()["message"]) == (400, "This pass has already ended.")


def _product(classroom, name):
    enable_class_feature(class_id=classroom.class_id, feature="store")
    with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"r1:publish:{name}"):
        product = publish_store_product(
            class_id=classroom.class_id, entitlement_type="DELAYED_USE",
            created_by_seat_id=classroom.teacher_seat_id, name=name, price="10.00",
        )
    db.session.commit()
    return product.policy_uuid


def test_purchase_item(app, classes):
    mine, other = classes
    own, theirs = _product(mine, "Own pass"), _product(other, "Other pass")
    student = app.test_client()
    login_student(student, mine.students[0])

    def buy(policy_uuid):
        return _post(student, "/api/purchase-item", json={
            "policy_uuid": policy_uuid, "passphrase": mine.students[0].passphrase})

    inaccessible, missing = buy(theirs), buy("00000000-0000-0000-0000-000000000000")
    assert inaccessible.status_code == missing.status_code == 400
    assert _answer(inaccessible) == _answer(missing)
    assert inaccessible.get_json()["message"] == "This item is no longer available."
    assert buy(own).get_json()["message"] == "You do not have enough in checking to buy this right now."
