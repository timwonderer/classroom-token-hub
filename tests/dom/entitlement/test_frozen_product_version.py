"""An entitlement resolves to the exact product version frozen on it, or to none.

DOM-POL-001 §VII: resolving a frozen reference returns the version with the stored
``policy_uuid`` and never a newer or otherwise different one.

The refused events are unpersisted arguments to the read, not stored state
(SPEC-TEST-001 §XI.C): no application workflow produces a product-backed grant
without a resolvable version, so ordinary workflows cannot show the refusal.
"""

from types import SimpleNamespace

import pytest

from app.feats.base import FEATContext
from app.routes.student import _product_for_entitlement, _resolve_entitlement_products
from app.services import store_service
from tests.helpers.classroom_initializer import initialize
from tests.helpers.store_products import publish_store_product


@pytest.fixture
def published(app):
    classroom = initialize("chemistry_p1", app)
    with app.app_context():
        with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"frozen:publish:{classroom.class_id}"):
            bought = publish_store_product(
                class_id=classroom.class_id, entitlement_type="DELAYED_USE",
                created_by_seat_id=classroom.teacher_seat_id, name="As Bought", price="1.00",
            )
        with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"frozen:edit:{classroom.class_id}"):
            store_service.supersede_product(
                current=store_service.get_product_version(classroom.class_id, bought.policy_uuid),
                definition={"name": "As Edited", "price": "2.00", "item_type": bought.item_type,
                            "economic_role": "necessity", "direct_purchase_allowed": True},
                actor_seat_id=classroom.teacher_seat_id,
            )
        yield classroom.class_id, bought


def _both_reads(class_id, product, policy_uuid):
    """The product each of the two resolvers returns for one grant's facts."""
    payload = {"policy_uuid": policy_uuid} if policy_uuid else {}
    event = SimpleNamespace(class_id=class_id, product_id=product.product_lineage_uuid, payload=payload)
    entry = {"product_id": product.product_lineage_uuid, "policy_uuid": policy_uuid}
    return (
        store_service.resolve_entitlement_product(event),
        _product_for_entitlement(_resolve_entitlement_products(class_id), entry),
    )


def test_DOM_POL_001__the_frozen_version_resolves_after_a_newer_one(published):
    class_id, bought = published
    assert [p.policy_uuid for p in _both_reads(class_id, bought, bought.policy_uuid)] == [bought.policy_uuid] * 2


@pytest.mark.parametrize("policy_uuid", [None, "00000000-0000-0000-0000-000000000000"])
def test_DOM_POL_001__no_other_version_stands_in(published, policy_uuid):
    class_id, bought = published
    assert _both_reads(class_id, bought, policy_uuid) == (None, None)


def test_DOM_POL_001__a_version_does_not_resolve_in_another_class(app, published):
    _class_id, bought = published
    other = initialize("ap_csp_p3", app)
    assert _both_reads(other.class_id, bought, bought.policy_uuid) == (None, None)
