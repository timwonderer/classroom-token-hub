"""Every rebalance row is carried out by the command that owns it.

FEAT-CLASS-005 §XI delegates rent to rent supersession and Store prices to
product version supersession. A scheduled Store price row had no path to its
owner when transitions were queued, while the page still flashed success.

Store prices have no later activation boundary (FEAT-ECON-001 §VIII), so they
take effect at once; rent terms always take effect from the next unbilled
period. There is no activation choice (owner ruling 2026-09-30), and a
submitted ``activation_mode`` changes nothing.

The owning table's new row is the whole record of a change: the rebalance keeps
no lineage of its own (operator ruling 2026-09-30, DOM-CLASS-003 §IX).
"""

from __future__ import annotations

import re
from decimal import Decimal

from app.extensions import db
from app.feats.base import FEATContext
from app.models import RentSettings, StoreProduct
from app.services import store_service
from app.services.class_configuration_query_service import get_rent_settings
from app.services.store_service import get_current_version
from tests.helpers.class_domain import customize_rent_settings, update_expected_weekly_hours
from tests.helpers.classroom_initializer import initialize_as_teacher
from tests.helpers.store_products import publish_store_product
from tests.helpers.class_request import class_request
import pytest

# Rent and hall pass settings are prerequisites here: start from the preset classroom database.
pytestmark = pytest.mark.preset_classroom


def _offered(client):
    body = client.get("/admin/economic-engine?review_rebalance=1").get_data(as_text=True)
    return set(re.findall(r'name="selected_changes"[^>]*value="([^"]+)"', body))


def _teacher_class(client, app):
    classroom = initialize_as_teacher("chemistry_p1", client, app)
    update_expected_weekly_hours(class_request(client, classroom.class_id), "40")
    return classroom


def _overpriced_store_item(classroom):
    with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"rebalance-owner:store:{classroom.class_id}"):
        product = publish_store_product(
            class_id=classroom.class_id,
            entitlement_type="DELAYED_USE",
            name="Overpriced Pass",
            price="9999.00",
            economic_role="necessity",
        )
    db.session.commit()
    return product


def test_a_store_price_takes_effect_at_once_whatever_mode_a_stale_form_posts(client, app):
    classroom = _teacher_class(client, app)
    product = _overpriced_store_item(classroom)
    key = f"store:{product.product_lineage_uuid}"
    assert key in _offered(client)

    response = class_request(client, product.class_id).post(
        "/admin/economy-policy/rebalance",
        data={"activation_mode": "next_renewal", "selected_changes": [key]},
    )

    assert response.status_code == 302
    with app.app_context():
        assert get_current_version(classroom.class_id, product.product_lineage_uuid).price < Decimal("9999.00")


def test_immediate_store_price_supersedes_the_product(client, app):
    classroom = _teacher_class(client, app)
    product = _overpriced_store_item(classroom)
    key = f"store:{product.product_lineage_uuid}"
    assert key in _offered(client)

    response = class_request(client, product.class_id).post(
        "/admin/economy-policy/rebalance",
        data={"selected_changes": [key]},
    )

    assert response.status_code == 302
    with app.app_context():
        current = get_current_version(classroom.class_id, product.product_lineage_uuid)
        assert current.policy_uuid != product.policy_uuid
        assert current.price < Decimal("9999.00")
        # The superseded version stays as history; the new one is the record.
        assert StoreProduct.query.filter_by(
            class_id=classroom.class_id, product_lineage_uuid=product.product_lineage_uuid,
        ).count() == 2


def test_scheduled_rent_and_late_penalty_become_one_dated_rent_row(client, app):
    """Both terms belong to one rent contract, so they land in one new row."""
    classroom = _teacher_class(client, app)
    with app.app_context():
        customize_rent_settings(
            classroom.class_id,
            rent_amount=Decimal("1.00"),
            late_penalty_amount=Decimal("0.01"),
        )
        db.session.commit()
    offered = _offered(client)
    rent_keys = {key for key in offered if key.startswith("rent")}
    assert "rent-late-penalty" in rent_keys and len(rent_keys) == 2, offered
    with app.app_context():
        rows_before = RentSettings.query.filter_by(class_id=classroom.class_id).count()

    response = class_request(client, classroom.class_id).post(
        "/admin/economy-policy/rebalance",
        data={"selected_changes": sorted(rent_keys)},
    )

    assert response.status_code == 302
    with app.app_context():
        assert RentSettings.query.filter_by(class_id=classroom.class_id).count() == rows_before + 1
        new = get_rent_settings(classroom.class_id)
        assert new.rent_amount > Decimal("1.00")
        assert new.late_penalty_amount > Decimal("0.01")
        assert new.rent_effective_at is not None


def test_INV_ARC_017__a_refused_republication_persists_none_of_the_rebalance(client, app, monkeypatch):
    """Rent and the first price are written before the second republication is refused."""
    classroom = _teacher_class(client, app)
    with app.app_context():
        customize_rent_settings(classroom.class_id, rent_amount=Decimal("1.00"))
        db.session.commit()
    products = [_overpriced_store_item(classroom)]
    with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"rebalance-refused:store:{classroom.class_id}"):
        products.append(publish_store_product(
            class_id=classroom.class_id, entitlement_type="DELAYED_USE", name="Second Overpriced Pass",
            price="8888.00", economic_role="necessity",
        ))
    db.session.commit()
    keys = ["rent"] + [f"store:{product.product_lineage_uuid}" for product in products]
    assert set(keys) <= _offered(client)
    with app.app_context():
        rent_rows = RentSettings.query.filter_by(class_id=classroom.class_id).count()

    # Publication refuses no term these items can lawfully hold, so the refusal is injected.
    publish = store_service.publish_product
    published = []

    def _publish_or_refuse(**kwargs):
        if published:
            raise store_service.InvalidDefinition("injected refusal")
        published.append(kwargs)
        return publish(**kwargs)

    monkeypatch.setattr(store_service, "publish_product", _publish_or_refuse)

    response = class_request(client, classroom.class_id).post(
        "/admin/economy-policy/rebalance", data={"selected_changes": keys},
    )

    assert published, "no change was written before the refusal"
    assert response.status_code == 302
    assert response.headers["Location"].endswith("/admin/economic-engine?review_rebalance=1")
    with client.session_transaction() as session:
        assert ("error", "The rebalance was not applied: injected refusal") in session["_flashes"]
    with app.app_context():
        db.session.rollback()  # only what the request committed counts
        assert RentSettings.query.filter_by(class_id=classroom.class_id).count() == rent_rows
        assert get_rent_settings(classroom.class_id).rent_amount == Decimal("1.00")
        assert StoreProduct.query.filter_by(class_id=classroom.class_id).count() == len(products)
        for product in products:
            current = get_current_version(classroom.class_id, product.product_lineage_uuid)
            assert current.policy_uuid == product.policy_uuid


def test_a_selection_past_an_advisory_insurance_row_is_applied(client, app):
    """Advisory insurance rows carry no change.

    The route indexed ``item['change']`` while matching the selection, so any
    selected row listed after an out-of-band insurance policy raised KeyError.
    Rendering the page with an insurance policy also runs the budget survival
    check, which reads the premium off the offered ``insurance_policies`` rows.
    """
    from app.services.insurance_definition_service import create_insurance_definition

    classroom = _teacher_class(client, app)
    with app.app_context():
        with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"rebalance-owner:insurance:{classroom.class_id}"):
            create_insurance_definition(
                class_id=classroom.class_id,
                actor_seat_id=classroom.teacher_seat.id,
                definition={
                    "title": "Overpriced Cover",
                    "insurance_type": "TRANSACTION",
                    "premium": Decimal("9999.00"),
                    "charge_frequency": "WEEKLY",
                    "reimbursement_percentage": Decimal("80"),
                    "payout_multiple": Decimal("3"),
                    "claims_per_week_equivalent": Decimal("1"),
                    "claim_window_days": 7,
                    "bill_preview_days": 3,
                    "nonpayment_mode": "ACCUMULATE",
                },
            )
        db.session.commit()
    product = _overpriced_store_item(classroom)

    page = client.get("/admin/economic-engine?review_rebalance=1")
    assert page.status_code == 200, page.get_data(as_text=True)[:2000]
    assert "Insurance: Overpriced Cover" in page.get_data(as_text=True)
    key = f"store:{product.product_lineage_uuid}"

    response = class_request(client, product.class_id).post(
        "/admin/economy-policy/rebalance",
        data={"selected_changes": [key]},
    )

    assert response.status_code == 302, response.get_data(as_text=True)[:2000]
    with app.app_context():
        assert get_current_version(classroom.class_id, product.product_lineage_uuid).price < Decimal("9999.00")


def test_INV_ECON_001__correctly_priced_monthly_insurance_is_not_flagged_out_of_range(client, app):
    """Issue #1762: the rebalance preview always resolved insurance on a WEEKLY
    coverage period, so a correctly-priced MONTHLY-billed policy's premium was
    compared against a weekly-scaled band (~30/7 narrower) and wrongly flagged
    "out of range". A premium priced exactly at the authoring form's own
    recommendation (``build_insurance_premium_helper``, which already scales by
    coverage period per SPEC-ECON-003 §4.5.2) must not appear in the preview.
    """
    from app.services.insurance_definition_service import create_insurance_definition
    from app.services.insurance_premium_helper import build_insurance_premium_helper

    classroom = _teacher_class(client, app)
    with app.app_context():
        helper = build_insurance_premium_helper(classroom.class_id)
        assert helper is not None
        recommended_monthly_premium = Decimal(str(helper["frequencies"]["MONTHLY"]["recommended"]["single"]))

        with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"rebalance-owner:insurance-monthly:{classroom.class_id}"):
            create_insurance_definition(
                class_id=classroom.class_id,
                actor_seat_id=classroom.teacher_seat.id,
                definition={
                    "title": "Correctly Priced Monthly Cover",
                    "insurance_type": "TRANSACTION",
                    "premium": recommended_monthly_premium,
                    "charge_frequency": "MONTHLY",
                    "reimbursement_percentage": Decimal("80"),
                    "payout_multiple": Decimal("3"),
                    "claims_per_week_equivalent": Decimal("1"),
                    "claim_window_days": 7,
                    "bill_preview_days": 3,
                    "nonpayment_mode": "ACCUMULATE",
                },
            )
        db.session.commit()

    page = client.get("/admin/economic-engine?review_rebalance=1")
    assert page.status_code == 200, page.get_data(as_text=True)[:2000]
    assert "Correctly Priced Monthly Cover" not in page.get_data(as_text=True)


def test_insurance_advisory_row_is_judged_in_the_class_policy_mode(app, monkeypatch):
    """The checker exposes ``policy_mode``; reading ``mode`` always fell back to default."""
    from types import SimpleNamespace

    from app.routes.admin import _build_rebalance_preview
    from app.services import economic_engine

    seen = []

    def fake_resolve_insurance(*, product, cwi, mode, coverage_period=None, covered_calendar_days=None):
        seen.append(mode)
        return SimpleNamespace(cwi=None)

    monkeypatch.setattr(economic_engine, "resolve_insurance", fake_resolve_insurance)
    policy = SimpleNamespace(
        policy_uuid="policy-uuid", premium=Decimal("5.00"), insurance_type="TRANSACTION",
        title="Cover", tier_name=None,
    )
    checker = SimpleNamespace(policy_mode="tight", store_role_bands=lambda cwi: {})

    with app.app_context():
        _build_rebalance_preview(
            None, "class-id", checker, Decimal("100.00"), None, [policy],
            store_items=[],
        )

    assert seen == ["tight"]


def _review_rows(client):
    body = client.get("/admin/economic-engine?review_rebalance=1").get_data(as_text=True)
    return {
        re.sub(r"<[^>]+>.*", "", cells[1], flags=re.DOTALL).strip(): " ".join(cells)
        for cells in (re.findall(r"<td>(.*?)</td>", row, re.DOTALL) for row in re.findall(r"<tr>.*?</tr>", body, re.DOTALL))
        if len(cells) == 4
    }


def test_an_opted_out_store_price_stays_in_the_review_but_cannot_be_applied(client, app):
    """The opt-out suppresses the warning, not the calculation (SPEC-ECON-003 §4.8)."""
    classroom = _teacher_class(client, app)
    warned = _overpriced_store_item(classroom)
    with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"opt-out:store:{classroom.class_id}"):
        ignored = publish_store_product(
            class_id=classroom.class_id, entitlement_type="DELAYED_USE", name="Deliberate Price",
            price="8888.00", economic_role="necessity", bypass_cwi_warnings=True,
        )
    db.session.commit()
    key = f"store:{ignored.product_lineage_uuid}"

    offered = _offered(client)
    assert key not in offered
    assert f"store:{warned.product_lineage_uuid}" in offered
    row = _review_rows(client)["Store: Deliberate Price"]
    assert "Review only" in row and "$8888.00" in row and "–$" in row

    # A form left open from before the opt-out still names the row.
    class_request(client, classroom.class_id).post("/admin/economy-policy/rebalance", data={"selected_changes": [key]})
    with app.app_context():
        assert get_current_version(classroom.class_id, ignored.product_lineage_uuid).price == Decimal("8888.00")


def test_opted_out_rent_covers_the_late_penalty_and_cannot_be_applied(client, app):
    """Both amounts belong to the one rent policy that carries the opt-out."""
    classroom = _teacher_class(client, app)
    with app.app_context():
        customize_rent_settings(
            classroom.class_id, rent_amount=Decimal("1.00"),
            late_penalty_amount=Decimal("0.01"), bypass_cwi_warnings=True,
        )
        db.session.commit()

    assert not {key for key in _offered(client) if key.startswith("rent")}
    rows = _review_rows(client)
    assert "Review only" in rows["Rent"] and "Review only" in rows["Rent: Late penalty"]

    class_request(client, classroom.class_id).post("/admin/economy-policy/rebalance", data={"selected_changes": ["rent", "rent-late-penalty"]})
    with app.app_context():
        assert get_rent_settings(classroom.class_id).rent_amount == Decimal("1.00")
        assert get_rent_settings(classroom.class_id).late_penalty_amount == Decimal("0.01")


def test_health_summary_counts_only_prices_the_teacher_has_not_opted_out(client, app):
    classroom = _teacher_class(client, app)

    def rent_warned(ignored):
        with app.app_context():
            customize_rent_settings(
                classroom.class_id, rent_amount=Decimal("9999.00"), bypass_cwi_warnings=ignored)
            db.session.commit()
        return "Adjust rent" in client.get("/admin/economic-engine").get_data(as_text=True)

    assert rent_warned(False)
    assert not rent_warned(True)
