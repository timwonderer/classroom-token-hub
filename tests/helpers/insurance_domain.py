"""Insurance premium-lineage provisioning for tests (SPEC-TEST-001 domain helper).

An insurance entitlement is usable only inside a coverage period of its premium
lineage and only while every premium due so far is paid (DOM-STORE-001
§VIII.E.1). Tests that hand-insert a GRANTED insurance event (to control its
policy or timestamp) use :func:`establish_paid_premium_lineage` to give it the
lineage a real purchase would have: cycle 1 from the grant, every later period
through ``through_utc``, each premium assessed and paid through the canonical
Obligations and Ledger commands — never hand-written rows.

Call inside a FEAT context (the test's setup scaffold).
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from uuid import uuid4

from app.feats.assess_obligation_feat import AssessmentRequest, assess_obligation
from app.feats.insurance_premium_payment_feat import settle_insurance_premium
from app.feats.schedule_next_bill_cycle_feat import (
    ScheduleNextBillCycleRequest,
    schedule_next_bill_cycle,
)
from app.services.insurance_coverage_service import (
    class_local_date,
    coverage_boundary,
    premium_lineage_ref,
)
from app.services.insurance_definition_service import (
    get_insurance_definition,
    list_insurance_definitions,
)
from app.extensions import db
from app.models import EntitlementEvent
from app.services.insurance_claim_service import list_claims_for_entitlement
from tests.helpers.canonical_classroom import ProvisionedStudent, _expect, _land, _post
from tests.helpers import temporal
from tests.helpers.ledger import create_ledger_idempotent_transaction
from tests.helpers.runtime_role import acts_in_class


@acts_in_class
def establish_paid_premium_lineage(
    *,
    class_id: str,
    seat_id: int,
    entitlement_id: str,
    policy_uuid: str,
    start_utc: datetime,
    through_utc: datetime | None = None,
    paid: bool = True,
) -> list:
    """Create the entitlement's premium lineage from ``start_utc`` through ``through_utc``.

    Returns the bill cycles created. With ``paid`` each premium is funded and
    paid in full (net-zero on the seat's balance).
    """
    policy = get_insurance_definition(policy_uuid, class_id=class_id)
    premium = Decimal(str(policy.premium))
    start = start_utc
    through = through_utc if through_utc is not None else temporal.now()
    anchor = class_local_date(class_id, start)
    lineage = premium_lineage_ref(entitlement_id)

    cycles = []
    cycle_start = start
    n = 1
    while True:
        cycle_end = coverage_boundary(
            class_id, anchor_date=anchor, charge_frequency=policy.charge_frequency, index=n
        )
        cycle = schedule_next_bill_cycle(
            ScheduleNextBillCycleRequest(
                class_id=class_id,
                internal_ref=lineage,
                cycle_boundary_at=cycle_start,
                next_assessment_at=cycle_end,
                idempotency_key=f"test-lineage:{entitlement_id}:cycle:{n}",
                policy_uuid=policy_uuid,
                reference_time_utc=cycle_start,
            ),
            context=None,
        )
        correlation_id = f"insurance-premium:{entitlement_id}:{n}"
        assess_obligation(
            AssessmentRequest(
                seat_id=seat_id, class_id=class_id, internal_ref=lineage,
                correlation_id=correlation_id, obligation_type="INSURANCE_PREMIUM",
                policy_uuid=policy_uuid, bill_cycle_id=cycle.id,
            ),
            context=None,
        )
        if paid and premium > Decimal("0.00"):
            create_ledger_idempotent_transaction(
                idempotency_key=f"test-lineage-fund:{entitlement_id}:{n}:{uuid4().hex}",
                seat_id=seat_id, class_id=class_id, amount=premium,
                account_type="checking", type="payroll",
                description="Test funding for an insurance premium",
            )
            settle_insurance_premium(
                class_id=class_id, seat_id=seat_id, correlation_id=correlation_id,
                amount=premium,
                ledger_idempotency_key=f"test-lineage-pay:{entitlement_id}:{n}",
                description=f"Test insurance premium (cycle {n})",
            )
        cycles.append(cycle)
        if cycle_end > through:
            return cycles
        cycle_start = cycle_end
        n += 1


@acts_in_class
def provision_tier_group(class_id, key):
    """Stable explicit test identity; labels are never queried for membership."""
    from uuid import uuid5, NAMESPACE_URL
    from app.extensions import db
    from app.models import InsuranceTierGroup
    from app.feats.base import FEATContext
    group_id = str(uuid5(NAMESPACE_URL, class_id + key))
    with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"group:{uuid4()}"):
        if db.session.get(InsuranceTierGroup, (class_id, group_id)) is None:
            db.session.add(InsuranceTierGroup(class_id=class_id, group_id=group_id, name=key))
    return group_id


def publish_policy(teacher_client, class_id: str, submission: dict) -> str:
    """The teacher creates a policy on /admin/insurance/new. Returns its policy_uuid."""
    before = {d.policy_uuid for d in list_insurance_definitions(class_id=class_id)}
    response = _post(teacher_client, "/admin/insurance/new", data=submission)
    db.session.expire_all()
    created = [d.policy_uuid for d in list_insurance_definitions(class_id=class_id)
               if d.policy_uuid not in before]
    _expect(response.status_code == 302 and len(created) == 1, "insurance policy", response)
    _land(teacher_client, response)
    return created[0]


def buy_policy(student_client, student: ProvisionedStudent, policy_uuid: str) -> str:
    """The signed-in student buys the policy on the insurance page. Returns the entitlement_id."""
    def grant_ids():
        return {e.entitlement_id for e in EntitlementEvent.query.filter_by(
            class_id=student.seat.class_id, target_seat_id=student.seat_id,
            entitlement_type="INSURANCE", event_type="GRANTED").all()}

    before = grant_ids()
    response = _post(student_client, f"/student/insurance/purchase/{policy_uuid}",
                     data={"passphrase": student.passphrase})
    db.session.expire_all()
    created = grant_ids() - before
    _expect(len(created) == 1, "insurance purchase", response)
    _land(student_client, response)
    return created.pop()


def file_claim(student_client, class_id: str, policy_uuid: str, entitlement_id: str, data: dict) -> str:
    """The signed-in student files a claim on the claim page. Returns the claim_id."""
    def claim_ids():
        return {c.claim_id for c in list_claims_for_entitlement(
            class_id=class_id, entitlement_id=entitlement_id)}

    before = claim_ids()
    response = _post(student_client, f"/student/insurance/claim/{policy_uuid}", data=data)
    db.session.expire_all()
    created = claim_ids() - before
    _expect(response.status_code == 302 and len(created) == 1, "claim filing", response)
    _land(student_client, response)
    [claim_id] = created
    return claim_id
