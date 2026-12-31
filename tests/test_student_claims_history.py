"""Claims history: one paginated, filterable list per seat and class (owner decision B7, 2026-12-31)."""
from __future__ import annotations

import re
from decimal import Decimal
from uuid import uuid4

from app.extensions import db
from app.feats.base import FEATContext
from app.services.insurance_definition_service import get_latest_successor
from tests.helpers import temporal
from tests.helpers.canonical_classroom import login_student, login_teacher, provision_classroom
from tests.helpers.class_domain import enable_class_feature
from tests.helpers.class_request import class_request
from tests.helpers.insurance_domain import buy_policy, file_claim, publish_policy
from tests.helpers.ledger import create_ledger_idempotent_transaction


def _terms(title, *, premium="10.00", claims="5"):
    return {
        "insurance_type": "TRANSACTION", "title": title, "premium": premium,
        "charge_frequency": "WEEKLY", "bill_preview_days": "3", "nonpayment_mode": "ACCUMULATE",
        "reimbursement_percentage": "80", "payout_multiple": "3",
        "claims_per_week_equivalent": claims, "claim_window_days": "7",
    }


def _setup(client, key="chemistry_p1"):
    classroom = provision_classroom(key)
    enable_class_feature(class_id=classroom.class_id, feature="insurance")
    login_teacher(client, classroom)
    return classroom


def _transaction(student, amount, type_):
    key = f"claims-history:{uuid4().hex}"
    with FEATContext("FEAT-TEST-SETUP", idempotency_key=key):
        transaction, _ = create_ledger_idempotent_transaction(
            idempotency_key=key, seat_id=student.seat_id, class_id=student.seat.class_id,
            amount=Decimal(amount), account_type="checking", type=type_, description="test",
        )
    db.session.commit()
    return transaction.id


def _buy(client, student, policy_uuid):
    login_student(client, student)
    _transaction(student, "100.00", "payroll")
    return buy_policy(client, student, policy_uuid)


def _claim(client, student, policy_uuid, entitlement_id, description):
    return file_claim(client, student.seat.class_id, policy_uuid, entitlement_id, {
        "transaction_id": str(_transaction(student, "-20.00", "purchase")),
        "description": description,
    })


def _history(client, **params):
    response = client.get("/student/insurance", query_string=params)
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    return html[html.index('id="claims" role="tabpanel"'):]


def _shown(html):
    return re.findall(r"claim-note-\d+", html)


def _option(html, title):
    return re.search(rf'<option value="([^"]+)"[^>]*>{title}</option>', html).group(1)


def test_history_spans_policies_and_periods_with_terms_as_filed(app, client):
    with app.app_context():
        earlier = temporal.calendar_days_later(temporal.now(), -10)
        with temporal.pinned_clock(earlier):
            teacher = app.test_client()
            classroom = _setup(teacher)
            gadget = publish_policy(teacher, classroom.class_id, _terms("Gadget Cover"))
            lunch = publish_policy(teacher, classroom.class_id, _terms("Lunch Cover"))
            student = classroom.students[0]
            then = app.test_client()
            old_grant = _buy(then, student, gadget)
            _claim(then, student, gadget, old_grant, "claim-note-1")

        teacher = app.test_client()
        login_teacher(teacher, classroom)
        response = class_request(teacher, classroom.class_id).post(
            f"/admin/insurance/edit/{gadget}", data=_terms("Gadget Cover Plus", premium="12.00"))
        assert response.status_code == 302
        newer = get_latest_successor(gadget, class_id=classroom.class_id).policy_uuid

        lunch_grant = _buy(client, student, lunch)
        lunch_claim = _claim(client, student, lunch, lunch_grant, "claim-note-2")
        newer_grant = _buy(client, student, newer)
        _claim(client, student, newer, newer_grant, "claim-note-3")
        response = class_request(teacher, classroom.class_id).post(
            f"/admin/insurance/claim/{lunch_claim}",
            data={"status": "rejected", "rejection_reason": "Not covered"})
        assert response.status_code == 302

        html = _history(client)
        assert _shown(html) == ["claim-note-3", "claim-note-2", "claim-note-1"]
        assert re.search(r"Gadget Cover\s*<details", html), "the version the claim was filed under"
        assert "$10.00 / weekly" in html and "$12.00 / weekly" in html
        assert "Waiting for review</span>" in html and "Rejected</span>" in html

        # One option per policy, whatever versions the claims were filed under.
        assert "Gadget Cover</option>" not in html
        gadget_option = _option(html, "Gadget Cover Plus")
        assert _shown(_history(client, policy=gadget_option)) == ["claim-note-3", "claim-note-1"]
        assert _shown(_history(client, policy=_option(html, "Lunch Cover"))) == ["claim-note-2"]
        assert _shown(_history(client, status="pending")) == ["claim-note-3", "claim-note-1"]
        assert _shown(_history(client, status="rejected")) == ["claim-note-2"]
        assert _shown(_history(client, policy=gadget_option, status="rejected")) == []
        assert "No claims match these filters." in _history(client, policy=gadget_option, status="approved")


def test_history_is_paginated_and_keeps_filters(app, client):
    with app.app_context():
        teacher = app.test_client()
        classroom = _setup(teacher)
        policy = publish_policy(teacher, classroom.class_id, _terms("Gadget Cover", claims="30"))
        student = classroom.students[0]
        grant = _buy(client, student, policy)
        for number in range(21):
            _claim(client, student, policy, grant, f"claim-note-{number}")

        first = _history(client, status="pending")
        second = _history(client, status="pending", page=2)

        assert _shown(first) == [f"claim-note-{n}" for n in range(20, 0, -1)]
        assert _shown(second) == ["claim-note-0"]
        assert re.search(r'href="[^"]*status=pending[^"]*page=2[^"]*#claims"', first)
        assert client.get("/student/insurance?page=3").status_code == 404


def test_history_shows_only_this_seat_in_this_class(app, client):
    with app.app_context():
        claimants = []
        for key, seats in (("chemistry_p1", (0, 1)), ("ap_csp_p3", (0,))):
            teacher = app.test_client()
            classroom = _setup(teacher, key)
            policy = publish_policy(teacher, classroom.class_id, _terms(f"Cover {key}"))
            for index in seats:
                student = classroom.students[index]
                browser = app.test_client()
                grant = _buy(browser, student, policy)
                _claim(browser, student, policy, grant, f"claim-note-{len(claimants)}")
                claimants.append((browser, student, policy))

        browser, student, policy = claimants[0]
        login_student(browser, student)
        html = _history(browser)

        assert _shown(html) == ["claim-note-0"]
        assert "Cover ap_csp_p3" not in html


def test_policy_and_claim_pages_keep_controls_but_list_no_claims(app, client):
    with app.app_context():
        teacher = app.test_client()
        classroom = _setup(teacher)
        policy = publish_policy(teacher, classroom.class_id, _terms("Gadget Cover"))
        student = classroom.students[0]
        grant = _buy(client, student, policy)
        _claim(client, student, policy, grant, "claim-note-1")

        view = client.get(f"/student/insurance/policy/{policy}").get_data(as_text=True)
        form = client.get(f"/student/insurance/claim/{policy}").get_data(as_text=True)

        assert "My Claims for This Policy" not in view and "claim-note-1" not in view
        assert "Your claims on this policy" not in form and "Waiting for review" not in form
        assert f'href="/student/insurance/claim/{policy}"' in view
        assert f'action="/student/insurance/cancel/{policy}"' in view
        assert 'name="claim_nonce"' in form
        assert "/student/insurance?page=1#claims" in view and "/student/insurance?page=1#claims" in form
