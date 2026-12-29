"""Regression: creating an insurance policy through the real admin route must work.

This path previously crashed with FEATContextError (FEAT-CLASS-003 executing
FEAT-POL-001 — illegal FEAT-to-FEAT nesting). The fix makes CLASS-003 invoke the
POL domain command directly. Route-level so the exact ingress is exercised.
"""
from __future__ import annotations

from uuid import uuid4

from app.models import InsurancePolicy
from tests.helpers.canonical_classroom import provision_classroom, login_teacher
from tests.helpers.class_domain import enable_class_feature
from tests.helpers.class_request import class_request


def test_admin_creates_insurance_policy_via_route(app, client):
    with app.app_context():
        classroom = provision_classroom("chemistry_p1")
        enable_class_feature(class_id=classroom.class_id, feature="insurance")
        class_id = classroom.class_id
        login_teacher(client, classroom)

    resp = class_request(client, class_id).post("/admin/insurance/new", data={
        "insurance_type": "TRANSACTION", "premium": "5.00", "charge_frequency": "WEEKLY", "bill_preview_days": "3", "nonpayment_mode": "ACCUMULATE",
        "reimbursement_percentage": "80", "payout_multiple": "3",
        "claims_per_week_equivalent": "1", "claim_window_days": "7",
        "title": "Attendance Insurance", "description": "Covers lost tokens",
    }, follow_redirects=False)
    # No 500 (the FEATContextError is gone); success redirects to the manager.
    assert resp.status_code == 302

    with app.app_context():
        rows = InsurancePolicy.query.filter_by(class_id=class_id).all()
        assert len(rows) == 1
        assert rows[0].insurance_type == "TRANSACTION"
        assert rows[0].availability_state == "IN_USE"


def _tier_post(client, group, level, *, group_new=None, title="Tier"):
    data = {
        "insurance_type": "TRANSACTION", "premium": "5.00", "charge_frequency": "WEEKLY", "bill_preview_days": "3", "nonpayment_mode": "ACCUMULATE",
        "reimbursement_percentage": "80", "payout_multiple": "3",
        "claims_per_week_equivalent": "1", "claim_window_days": "7",
        "title": title, "tier_group_id": group, "tier_level": str(level),
    }
    if group_new is not None:
        data["tier_group_new"] = group_new
    return client.post("/admin/insurance/new", data=data, follow_redirects=False)


def test_admin_creates_grouped_tier_via_route(app, client):
    """A new-group submission (tier_group=__new__ + tier_group_new) creates a grouped tier."""
    with app.app_context():
        classroom = provision_classroom("chemistry_p1")
        enable_class_feature(class_id=classroom.class_id, feature="insurance")
        class_id = classroom.class_id
        login_teacher(client, classroom)

    resp = _tier_post(class_request(client, class_id), "__new__", 1, group_new="Paycheck Protection", title="Basic")
    assert resp.status_code == 302

    with app.app_context():
        row = InsurancePolicy.query.filter_by(class_id=class_id).one()
        assert row.tier_group == "Paycheck Protection"
        assert row.tier_level == 1


def test_admin_duplicate_rank_in_group_rejected_via_route(app, client):
    """A second Basic in the same group is rejected by the guard (form re-renders, no 2nd row)."""
    with app.app_context():
        classroom = provision_classroom("chemistry_p1")
        enable_class_feature(class_id=classroom.class_id, feature="insurance")
        class_id = classroom.class_id
        login_teacher(client, classroom)

    assert _tier_post(class_request(client, class_id), "__new__", 1, group_new="Paycheck Protection").status_code == 302
    # Now the group exists; join it and try Basic again.
    with app.app_context():
        group_id = InsurancePolicy.query.filter_by(class_id=class_id).one().tier_group_id
    resp = _tier_post(class_request(client, class_id), group_id, 1)
    assert resp.status_code == 200  # re-rendered form with error, not a redirect

    with app.app_context():
        rows = InsurancePolicy.query.filter_by(class_id=class_id).all()
        assert len(rows) == 1  # the duplicate was not created


def _create_policy(client, title="Attendance Insurance"):
    return client.post("/admin/insurance/new", data={
        "insurance_type": "TRANSACTION", "premium": "5.00", "charge_frequency": "WEEKLY", "bill_preview_days": "3", "nonpayment_mode": "ACCUMULATE",
        "reimbursement_percentage": "80", "payout_multiple": "3",
        "claims_per_week_equivalent": "1", "claim_window_days": "7",
        "title": title,
    }, follow_redirects=False)


def test_admin_reactivates_hidden_policy_via_route(app, client):
    """Reactivation re-offers the hidden terms as a new IN_USE row and supersedes it."""
    with app.app_context():
        classroom = provision_classroom("chemistry_p1")
        enable_class_feature(class_id=classroom.class_id, feature="insurance")
        class_id = classroom.class_id
        login_teacher(client, classroom)

    _create_policy(class_request(client, class_id))
    with app.app_context():
        original = InsurancePolicy.query.filter_by(class_id=class_id).one()
        original_uuid = original.policy_uuid

    assert class_request(client, class_id).post(f"/admin/insurance/deactivate/{original_uuid}").status_code == 302
    resp = class_request(client, class_id).post(f"/admin/insurance/reactivate/{original_uuid}")
    assert resp.status_code == 302

    with app.app_context():
        hidden = InsurancePolicy.query.filter_by(policy_uuid=original_uuid).one()
        assert hidden.availability_state == "RETIRED"

        live = InsurancePolicy.query.filter_by(
            class_id=class_id, availability_state="IN_USE"
        ).one()
        assert live.policy_uuid != original_uuid
        assert live.title == "Attendance Insurance"
        assert live.premium == hidden.premium
        assert live.reimbursement_percentage == hidden.reimbursement_percentage


def test_admin_cannot_reactivate_a_policy_that_is_on_sale(app, client):
    """Reactivation only applies to a hidden row; an IN_USE one 404s (no duplicate)."""
    with app.app_context():
        classroom = provision_classroom("chemistry_p1")
        enable_class_feature(class_id=classroom.class_id, feature="insurance")
        class_id = classroom.class_id
        login_teacher(client, classroom)

    _create_policy(class_request(client, class_id))
    with app.app_context():
        policy_uuid = InsurancePolicy.query.filter_by(class_id=class_id).one().policy_uuid

    assert class_request(client, class_id).post(f"/admin/insurance/reactivate/{policy_uuid}").status_code == 404
    with app.app_context():
        assert InsurancePolicy.query.filter_by(class_id=class_id).count() == 1
