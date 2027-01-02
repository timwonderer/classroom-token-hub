"""
Store product test helper.

Tests used to build catalog rows by handing a JSON payload to
``StorePolicyResolver.create_store_product``. That path is gone: a product is
now one typed, versioned row published through
``app.services.store_service.publish_product``.

This helper exists so tests keep speaking the domain vocabulary they assert in
(``entitlement_type``) while writing the column the catalog actually stores
(``item_type``). It is a thin adapter over the production publisher — it does
not construct a StoreProduct itself.

Two identifiers come back on the returned row and mixing them up is the usual
mistake:

* ``policy_uuid`` — the version. Purchases and grants resolve against it.
* ``product_lineage_uuid`` — the product. This is what ``StorePolicyConfig``
  exposes as ``product_id``, and what entitlement history keys off.

Must be called inside an active FEAT context, like the production publisher.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Optional

from app.extensions import db
from app.models import Seat
from app.services import store_service
from app.services.store_policy_resolver import StorePolicyResolver
from app.models import EntitlementEvent, StoreProduct, Transaction
from tests.helpers.canonical_classroom import ProvisionedStudent, _expect, _land, _post
from tests.helpers.runtime_role import acts_in_class


@dataclass(frozen=True)
class PublishedProduct:
    """A detached snapshot of a published version.

    Fixtures routinely hand their result across an ``app_context`` boundary,
    and a live ORM row raises ``DetachedInstanceError`` the moment a test
    touches an attribute on the far side. Returning plain values instead makes
    that whole class of fixture breakage impossible; a test that genuinely
    needs the row queries it by ``policy_uuid``.
    """

    policy_uuid: str
    product_lineage_uuid: str
    class_id: str
    name: str
    price: Decimal | None
    item_type: str


# Domain vocabulary (what SPEC-STORE-001 validates) → catalog vocabulary (what
# the teacher-facing column stores). Inverted from the resolver's own map so the
# two cannot drift apart.
ENTITLEMENT_TYPE_TO_ITEM_TYPE = {
    entitlement_type: item_type
    for item_type, entitlement_type in
    StorePolicyResolver._ITEM_TYPE_TO_ENTITLEMENT_TYPE.items()
}


@acts_in_class
def publish_store_product(
    *,
    class_id: str,
    entitlement_type: str,
    created_by_seat_id: Optional[int] = None,
    name: Optional[str] = None,
    price: str | None = "0.00",
    availability_state: str = store_service.IN_USE,
    product_lineage_uuid: Optional[str] = None,
    **definition,
) -> PublishedProduct:
    """Publish one live product version and return a snapshot of it.

    The author is a class-scoped teacher seat.
    """
    try:
        item_type = ENTITLEMENT_TYPE_TO_ITEM_TYPE[entitlement_type]
    except KeyError:
        raise ValueError(
            f"Unknown entitlement_type {entitlement_type!r}; "
            f"expected one of {sorted(ENTITLEMENT_TYPE_TO_ITEM_TYPE)}"
        ) from None

    if created_by_seat_id is None:
        from app.services.identity_service import resolve_teacher_seat_for_class
        created_by_seat_id = resolve_teacher_seat_for_class(class_id).id

    definition.setdefault('economic_role', 'necessity')

    definition.setdefault('direct_purchase_allowed', True)
    if item_type == 'privilege':
        definition.setdefault('auto_expiry_days', 30)

    product = store_service.publish_product(
        class_id=class_id,
        definition={
            "name": name or f"Test {item_type} item",
            "price": price,
            "item_type": item_type,
            **definition,
        },
        product_lineage_uuid=product_lineage_uuid,
        availability_state=availability_state,
        actor_seat_id=created_by_seat_id,
    )
    return PublishedProduct(
        policy_uuid=product.policy_uuid,
        product_lineage_uuid=product.product_lineage_uuid,
        class_id=product.class_id,
        name=product.name,
        price=Decimal(str(product.price)) if product.price is not None else None,
        item_type=product.item_type,
    )


def db_seat(seat_id: int) -> Seat:
    seat = db.session.get(Seat, seat_id)
    if seat is None:
        raise LookupError(f"Seat {seat_id} does not exist")
    return seat


@dataclass(frozen=True)
class StorePurchase:
    policy_uuid: str
    transaction_id: int
    entitlement_id: str


def publish_and_buy(teacher_client, student_client, student: ProvisionedStudent, *,
                    name: str, price: str) -> StorePurchase:
    """The teacher publishes a product on /admin/store and the student buys it in the shop.

    Both clients are already signed in, in the student's class, with the store on. ``name``
    must be new to the class. No FEAT context is needed: these are page requests.
    """
    class_id, seat_id = student.seat.class_id, student.seat_id
    response = _post(teacher_client, "/admin/store", data={
        "name": name, "price": price, "item_type": "immediate", "economic_role": "necessity"})
    db.session.expire_all()
    product = StoreProduct.query.filter_by(class_id=class_id, name=name).one_or_none()
    _expect(response.status_code == 302 and product is not None, "store publish", response)
    policy_uuid, lineage = product.policy_uuid, product.product_lineage_uuid
    _land(teacher_client, response)

    response = _post(student_client, "/api/purchase-item", json={
        "policy_uuid": policy_uuid, "passphrase": student.passphrase})
    _expect(response.status_code == 200, "store purchase", response)
    db.session.expire_all()
    grant = EntitlementEvent.query.filter_by(
        class_id=class_id, target_seat_id=seat_id, product_id=lineage, event_type="GRANTED").one()
    debit = Transaction.query.filter_by(
        class_id=class_id, seat_id=seat_id, type="purchase",
        correlation_id=response.get_json()["correlation_id"]).one()
    return StorePurchase(policy_uuid=policy_uuid, transaction_id=debit.id,
                         entitlement_id=grant.entitlement_id)
