"""Missed insurance billing periods: Obligations reads and waiver, permanent retirement.

FEAT-STOR-007, DOM-OBL-001 §V.7/§VIII, DOM-POL-001 §IX. chemistry_p1 is weekly
insurance bought Sunday Jan 10 2027, 15:00 class time; a period ends at each
following class-local Sunday midnight.
"""
from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from app.extensions import db
from app.feats.assess_obligation_feat import AssessmentRequest, assess_obligation
from app.feats.base import FEATContext
from app.feats.class_configuration import (
    configure_insurance_definition,
    set_insurance_definition_availability,
)
from app.feats.purchase_insurance_feat import execute_purchase_insurance
from app.feats.satisfy_obligation_feat import (
    MISSED_PREMIUM_DECISION,
    SatisfyObligationRequest,
    execute_satisfy_obligation_waiver,
    satisfy_obligation,
)
from app.feats.schedule_next_bill_cycle_feat import (
    ScheduleNextBillCycleRequest,
    schedule_next_bill_cycle,
)
from app.models import EntitlementEvent
from app.services import insurance_definition_service as defs
from app.services import obligations_service as obligations
from app.services.context_resolver import CanonicalContext
from app.services.insurance_configuration import InsuranceContractViolation
from app.services.insurance_coverage_service import premium_lineage_ref
from tests.helpers import temporal
from tests.helpers.canonical_classroom import provision_classroom
from tests.helpers.class_domain import enable_class_feature
from tests.helpers.classroom_initializer import initialize, initialize_as_teacher
from tests.helpers.ledger import create_ledger_idempotent_transaction

TERMS = dict(
    insurance_type="TRANSACTION", premium="10.00", charge_frequency="WEEKLY",
    reimbursement_percentage="100", payout_multiple="5", claims_per_week_equivalent="1",
    claim_window_days="7", bill_preview_days=3, nonpayment_mode="ACCUMULATE", title="Cover",
)


def _ids():
    return dict(correlation_id=f"corr_{uuid4().hex}", idempotency_key=f"missed:{uuid4().hex}")


def _teacher(classroom):
    return CanonicalContext(
        user_id=classroom.teacher_user_id, class_id=classroom.class_id,
        seat_id=classroom.teacher_seat_id, actor_role="teacher",
    )


def _policy(classroom, *, supersedes=None, **terms):
    row = configure_insurance_definition(
        class_id=classroom.class_id, submission={**TERMS, **terms},
        canonical_context=_teacher(classroom), supersedes_policy_uuid=supersedes, **_ids(),
    )
    policy_uuid = row.policy_uuid
    db.session.commit()
    return policy_uuid


def _availability(classroom, policy_uuid, state):
    set_insurance_definition_availability(
        class_id=classroom.class_id, policy_uuid=policy_uuid, availability_state=state,
        canonical_context=_teacher(classroom), **_ids(),
    )
    db.session.commit()


def _row(classroom, policy_uuid):
    db.session.expire_all()
    return defs.get_insurance_definition(policy_uuid, class_id=classroom.class_id)


class Lineage:
    """One bought weekly policy; later cycles are recorded with the domain commands."""

    def __init__(self, classroom, funds="10.00"):
        self.classroom, self.class_id = classroom, classroom.class_id
        student = classroom.students[0]
        self.seat_id = student.seat_id
        enable_class_feature(class_id=self.class_id, feature="insurance")
        with temporal.pinned_clock(self.at(9)):
            self.policy_uuid = _policy(classroom)
        self.purchased = self.at(10, 15)
        with temporal.pinned_clock(self.purchased):
            with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"fund:{uuid4().hex}"):
                create_ledger_idempotent_transaction(
                    idempotency_key=f"fund:{uuid4().hex}", seat_id=self.seat_id,
                    class_id=self.class_id, amount=Decimal(funds), account_type="checking",
                    type="payroll", description="Test funding",
                )
            db.session.commit()
            result = execute_purchase_insurance(
                canonical_context=CanonicalContext(
                    user_id=student.user_id, class_id=self.class_id,
                    seat_id=self.seat_id, actor_role="student",
                ),
                policy_uuid=self.policy_uuid, idempotency_key=f"buy:{uuid4().hex}",
            )
            db.session.commit()
        assert result.success, result.error_message
        self.ref = premium_lineage_ref(EntitlementEvent.query.filter_by(
            class_id=self.class_id, target_seat_id=self.seat_id, event_type="GRANTED",
            entitlement_type="INSURANCE",
        ).one().entitlement_id)

    def at(self, day, hour=0):
        """Class wall time on January ``day`` 2027 (32 is Feb 1)."""
        start = temporal.class_wall_time(self.class_id, date(2027, 1, 1), hour)
        return temporal.calendar_days_later(start, day - 1, class_id=self.class_id)

    def record(self, number, when):
        """Cycle ``number`` (2 is Jan 17-24), recorded unassessed at ``when``."""
        with temporal.pinned_clock(when), FEATContext("FEAT-STOR-007", **_ids()):
            cycle = obligations.get_latest_bill_cycle(self.ref)
            assert cycle.cycle_number == number - 1
            schedule_next_bill_cycle(ScheduleNextBillCycleRequest(
                class_id=self.class_id, internal_ref=self.ref,
                cycle_boundary_at=self.at(3 + 7 * number),
                next_assessment_at=self.at(10 + 7 * number),
                idempotency_key=f"cycle:{self.ref}:{number}", policy_uuid=self.policy_uuid,
                reference_time_utc=when,
            ), context=None)
        db.session.commit()

    def cycle(self, number):
        return obligations.get_bill_cycles_for_internal_ref(self.ref)[number - 1]

    def corr(self, number):
        return f"premium:{self.ref}:{number}"

    def assess(self, number, **kwargs):
        """Inside the caller's FEAT context."""
        return assess_obligation(AssessmentRequest(
            seat_id=self.seat_id, class_id=self.class_id, internal_ref=self.ref,
            correlation_id=self.corr(number), obligation_type="INSURANCE_PREMIUM",
            policy_uuid=self.policy_uuid, bill_cycle_id=self.cycle(number).id, **kwargs,
        ), context=None)

    def assess_at(self, number, when):
        with temporal.pinned_clock(when), FEATContext("FEAT-STOR-007", **_ids()):
            self.assess(number)
        db.session.commit()

    def waive(self, correlation_id, **kwargs):
        """Inside the caller's FEAT context."""
        authority = kwargs.pop("waiver_authority", MISSED_PREMIUM_DECISION)
        return satisfy_obligation(SatisfyObligationRequest(
            correlation_id=correlation_id, class_id=self.class_id, seat_id=self.seat_id,
            method="WAIVED", **kwargs,
        ), context=None, waiver_authority=authority)


# --------------------------------------------------------------------------- #
# Obligations reads                                                            #
# --------------------------------------------------------------------------- #


def test_missed_cycles_are_the_ended_periods_with_no_timely_assessment(app):
    w = Lineage(initialize("chemistry_p1", app))
    other = provision_classroom("ap_csp_p3")
    o = Lineage(other)
    for lineage in (w, o):
        lineage.record(2, lineage.at(17))
        lineage.record(3, lineage.at(24))
        lineage.record(4, lineage.at(31))
    w.assess_at(3, w.at(32))  # billed after its period ended (Jan 31)
    with temporal.pinned_clock(w.at(32)):
        missed = obligations.list_missed_cycles(w.class_id, [w.ref, o.ref])
        # Cycle 1 was billed on time; cycle 4 is still running.
        assert [(c.internal_ref, c.cycle_number) for c in missed] == [(w.ref, 2), (w.ref, 3)]
        assert obligations.list_missed_cycles(other.class_id, [w.ref]) == []
        assert obligations.list_missed_cycles(w.class_id, []) == []


def test_cycles_with_first_assessment_cover_the_range_and_the_period_before(app):
    w = Lineage(initialize("chemistry_p1", app))
    other = Lineage(provision_classroom("ap_csp_p3"))
    for lineage in (w, other):
        lineage.record(2, lineage.at(17))
        lineage.record(3, lineage.at(24))
        lineage.record(4, lineage.at(31))
    w.assess_at(3, w.at(25))

    rows = obligations.list_cycles_with_first_assessment(
        w.class_id, [w.ref, other.ref], window_start=w.at(25), window_end=w.at(26),
    )
    # Cycle 3 overlaps; cycle 2 is the one before. 1 and 4 are outside.
    assert [(c.class_id, c.cycle_number, when) for c, when in rows] == [
        (w.class_id, 2, None), (w.class_id, 3, w.at(25)),
    ]


def test_a_retried_premium_does_not_gate_before_its_grace_runs_out(app):
    w = Lineage(initialize("chemistry_p1", app))
    w.record(2, w.at(17))
    billed = w.at(26, 9)  # period 2 ended Jan 24
    w.assess_at(2, billed)
    deadline = w.at(29, 9)

    def current(at, **kwargs):
        return obligations.are_required_obligations_satisfied(
            w.class_id, w.ref, reference_time_utc=at, **kwargs)

    assert current(billed) is False  # default unchanged: gates from assessment
    assert current(billed, missed_grace_days=3) is True
    assert current(temporal.shifted(deadline, seconds=-1), missed_grace_days=3) is True
    assert current(deadline, missed_grace_days=3) is False


def test_grace_does_not_apply_to_a_premium_billed_inside_its_period(app):
    w = Lineage(initialize("chemistry_p1", app))
    w.record(2, w.at(17))
    w.assess_at(2, w.at(18))
    assert obligations.are_required_obligations_satisfied(
        w.class_id, w.ref, reference_time_utc=w.at(18, 1), missed_grace_days=3) is False


# --------------------------------------------------------------------------- #
# Decision instant and premium waiver                                          #
# --------------------------------------------------------------------------- #


def test_skipped_premium_is_assessed_and_waived_at_one_instant(app):
    w = Lineage(initialize("chemistry_p1", app))
    w.record(2, w.at(17))
    with temporal.pinned_clock(w.at(26)), FEATContext("FEAT-STOR-007", **_ids()):
        decided = temporal.shifted(temporal.now(), seconds=5)  # not the column default
        assessment = w.assess(2, recorded_at=decided)
        with pytest.raises(ValueError, match="only lawful for RENT"):
            w.waive(w.corr(2), recorded_at=decided, waiver_authority=None)
        waiver = w.waive(w.corr(2), recorded_at=decided)
        assert assessment.timestamp == waiver.timestamp == decided
    db.session.commit()
    assert obligations.get_obligation_state(w.corr(2)).is_waived


def test_premium_waiver_is_refused_outside_the_decision(app):
    w = Lineage(initialize("chemistry_p1", app))
    w.record(2, w.at(17))
    w.assess_at(2, w.at(26))
    purchase = obligations.get_assessments_for_bill_cycle(w.cycle(1).id)[0].correlation_id
    with temporal.pinned_clock(w.at(27)):
        with pytest.raises(ValueError, match="only lawful for RENT"):
            execute_satisfy_obligation_waiver(
                w.corr(2), w.class_id, w.seat_id, idempotency_key=f"waive:{uuid4().hex}")
        db.session.rollback()
        with FEATContext("FEAT-STOR-007", **_ids()):
            # The purchase premium; a premium billed by an earlier command.
            for correlation, kwargs in (
                (purchase, dict(recorded_at=w.at(27))),
                (w.corr(2), dict(recorded_at=w.at(27))),
            ):
                with pytest.raises(ValueError, match="only lawful for RENT"):
                    w.waive(correlation, **kwargs)


def test_premium_waiver_is_refused_for_a_period_not_yet_begun(app):
    w = Lineage(initialize("chemistry_p1", app))
    w.record(2, w.at(14))  # advance: period 2 begins Jan 17
    with temporal.pinned_clock(w.at(14)), FEATContext("FEAT-STOR-007", **_ids()):
        w.assess(2, recorded_at=w.at(14))
        with pytest.raises(ValueError, match="only lawful for RENT"):
            w.waive(w.corr(2), recorded_at=w.at(14))


def test_recorded_at_earlier_than_the_command_is_refused(app):
    w = Lineage(initialize("chemistry_p1", app))
    w.record(2, w.at(17))
    with temporal.pinned_clock(w.at(26)), FEATContext("FEAT-STOR-007", **_ids()):
        earlier = temporal.shifted(w.at(26), seconds=-1)
        with pytest.raises(ValueError, match="recorded_at"):
            w.assess(2, recorded_at=earlier)
        w.assess(2)
        with pytest.raises(ValueError, match="recorded_at"):
            satisfy_obligation(SatisfyObligationRequest(
                correlation_id=w.corr(2), class_id=w.class_id, seat_id=w.seat_id,
                method="PAYMENT", ledger_transaction_id=1, recorded_at=earlier,
            ), context=None)


# --------------------------------------------------------------------------- #
# Permanent retirement                                                         #
# --------------------------------------------------------------------------- #


def test_retiring_twice_keeps_the_first_instant(app):
    c = initialize("chemistry_p1", app)
    uuid_ = _policy(c)
    first = temporal.class_wall_time(c.class_id, date(2027, 1, 10), 9)
    for when in (first, temporal.calendar_days_later(first, 5, class_id=c.class_id)):
        with temporal.pinned_clock(when):
            _availability(c, uuid_, defs.RETIRED)
    assert _row(c, uuid_).retired_at == first


@pytest.mark.parametrize("state", [defs.HIDDEN, defs.IN_USE])
def test_a_retired_policy_cannot_change_availability(app, state):
    c = initialize("chemistry_p1", app)
    uuid_ = _policy(c)
    _availability(c, uuid_, defs.RETIRED)
    with pytest.raises(InsuranceContractViolation, match="retired"):
        _availability(c, uuid_, state)
    db.session.rollback()
    assert _row(c, uuid_).availability_state == defs.RETIRED


def test_a_retired_policy_cannot_be_edited(app):
    c = initialize("chemistry_p1", app)
    uuid_ = _policy(c)
    _availability(c, uuid_, defs.RETIRED)
    with pytest.raises(InsuranceContractViolation, match="retired"):
        _policy(c, supersedes=uuid_, premium="11.00")
    db.session.rollback()
    assert len(defs.list_insurance_definitions(class_id=c.class_id)) == 1


@pytest.mark.parametrize("method, path", [
    ("get", "edit"), ("post", "edit"), ("post", "deactivate"), ("post", "reactivate"),
])
def test_routes_refuse_a_retired_policy_with_a_message(client, app, method, path):
    c = initialize_as_teacher("chemistry_p1", client, app)
    uuid_ = _policy(c)
    _availability(c, uuid_, defs.RETIRED)
    retired_at = _row(c, uuid_).retired_at

    data = {key: str(value) for key, value in TERMS.items()} if method == "post" else None
    response = getattr(client, method)(f"/admin/insurance/{path}/{uuid_}", data=data)

    assert response.status_code == 302
    with client.session_transaction() as session:
        flashed = [message for _, message in session["_flashes"]]
    assert flashed == [defs.RETIRED_REFUSAL]
    row = _row(c, uuid_)
    assert (row.availability_state, row.retired_at) == (defs.RETIRED, retired_at)
    assert len(defs.list_insurance_definitions(class_id=c.class_id)) == 1


def test_an_edit_stamps_both_versions_with_one_instant(app):
    c = initialize("chemistry_p1", app)
    first = _policy(c)
    second = _policy(c, supersedes=first, premium="11.00")
    assert _row(c, first).retired_at == _row(c, second).created_at


# --------------------------------------------------------------------------- #
# As-of successors, offering and unresolved history                            #
# --------------------------------------------------------------------------- #


def test_successor_as_of_an_instant_ignores_later_edits(app):
    c = initialize("chemistry_p1", app)
    monday = temporal.class_wall_time(c.class_id, date(2027, 1, 11), 9)
    later = [temporal.calendar_days_later(monday, n, class_id=c.class_id) for n in (1, 2)]
    with temporal.pinned_clock(monday):
        first = _policy(c)
    with temporal.pinned_clock(later[1]):
        second = _policy(c, supersedes=first, premium="11.00")

    def successor(as_of):
        row = defs.get_latest_successor(first, class_id=c.class_id, as_of=as_of)
        return row and row.policy_uuid

    assert successor(later[0]) is None
    assert successor(later[1]) == second
    assert successor(None) == second


def _raw(classroom, *, supersedes=None, state=defs.IN_USE, **stamps):
    """A row in a shape no command produces today, as older data may hold."""
    with FEATContext("FEAT-CLASS-003", **_ids()):
        row = defs.create_insurance_definition(
            class_id=classroom.class_id, availability_state=state,
            definition=dict(
                insurance_type="NON_MONETARY", premium=Decimal("5"), charge_frequency="WEEKLY",
                claims_per_week_equivalent=Decimal("1"), waiting_period_days=0,
                bill_preview_days=3, nonpayment_mode="ACCUMULATE",
                supersedes_policy_uuid=supersedes,
            ),
        )
        for name, value in stamps.items():
            setattr(row, name, value)
        policy_uuid = row.policy_uuid
    db.session.commit()
    return policy_uuid


@pytest.mark.parametrize("shape", ["R1", "R3", "R5"])
def test_unresolved_history_is_found_from_an_earlier_version(app, shape):
    c = initialize("chemistry_p1", app)
    other = provision_classroom("ap_csp_p3")
    now = temporal.now()
    stamps = {
        "R1": dict(state=defs.RETIRED),
        "R3": dict(retired_at=now),
        "R5": dict(state=defs.RETIRED, retired_at=temporal.calendar_days_later(now, -1)),
    }[shape]
    root = _raw(c)
    bad = _raw(c, supersedes=root, **stamps)

    assert [r.policy_uuid for r in defs.find_unresolved_versions(root, class_id=c.class_id)] == [bad]
    assert defs.find_unresolved_versions(root, class_id=other.class_id) == []


def test_a_clean_history_is_resolved_and_the_offering_holds_every_branch(app):
    c = initialize("chemistry_p1", app)
    other = provision_classroom("ap_csp_p3")
    root = _policy(c)
    second = _policy(c, supersedes=root, premium="11.00")
    third = _raw(c, supersedes=root)  # a second branch from the root
    unrelated = _policy(c)

    assert defs.find_unresolved_versions(root, class_id=c.class_id) == []
    offering = defs.list_offering_versions(second, class_id=c.class_id)
    assert {r.policy_uuid for r in offering} == {root, second, third}
    assert unrelated not in {r.policy_uuid for r in offering}
    assert defs.list_offering_versions(second, class_id=other.class_id) == []
