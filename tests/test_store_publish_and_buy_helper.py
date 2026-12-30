"""The publish-and-buy helper leaves the state a real purchase leaves (SPEC-TEST-001)."""
from decimal import Decimal

import pytest

from app.models import StoreProduct, Transaction
from app.services.ledger_balance_query_service import get_available_balance
from tests.helpers.canonical_classroom import login_teacher
from tests.helpers.class_domain import manual_payroll
from tests.helpers.class_request import class_request
from tests.helpers.classroom_initializer import initialize_as_student
from tests.helpers.store_products import publish_and_buy


@pytest.mark.preset_classroom
def test_publish_and_buy_sells_a_published_product_to_the_student(client, app):
    classroom, student = initialize_as_student("chemistry_p1", client, app)
    teacher = app.test_client()
    login_teacher(teacher, classroom)
    assert manual_payroll(class_request(teacher, classroom.class_id), student_ids=[student.seat.public_id], description="test funding",
                          amount="100.00").status_code == 302
    before = get_available_balance(student.seat_id, classroom.class_id, "checking")

    bought = publish_and_buy(teacher, client, student, name="Pencil", price="20.00")

    assert StoreProduct.query.filter_by(class_id=classroom.class_id, policy_uuid=bought.policy_uuid).one()
    assert get_available_balance(student.seat_id, classroom.class_id, "checking") == before - Decimal("20.00")
    debit = Transaction.query.filter_by(class_id=classroom.class_id, id=bought.transaction_id).one()
    assert (debit.type, debit.amount) == ("purchase", Decimal("-20.00"))
