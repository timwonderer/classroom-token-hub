"""Missed insurance billing periods: the renewal job, Retry/Skip and cancellation.

FEAT-STOR-007 §V, §V.A-§V.C, §VII; DOM-STORE-001 §VIII.E.1. Weekly insurance
bought Sunday Jan 10 2027, 15:00 class time: period n+1 starts Sunday
Jan 10+7n and is assessed three days before. An outage is the job not running.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
from threading import Event, local
from time import monotonic
from uuid import uuid4

import pytest
from sqlalchemy import text

from app.extensions import db
from app.feats import insurance_coverage_renewal_feat as renewal
from app.feats.base import FEATContext
from app.feats.cancel_insurance_feat import execute_cancel_insurance
from app.feats.class_configuration import (
    configure_insurance_definition,
    set_insurance_definition_availability,
)
from app.feats.insurance_premium_payment_feat import execute_insurance_premium_payment
from app.feats.purchase_insurance_feat import execute_purchase_insurance
from app.models import AuditEvent, EntitlementEvent, ObligationAssessment, Transaction
from app.scheduled_tasks import run_insurance_renewal_job
from app.services import insurance_definition_service as defs
from app.services import obligations_service as obligations
from app.services.context_resolver import CanonicalContext
from app.services.insurance_coverage_service import is_insurance_usable, premium_lineage_ref
from app.utils.audit_verifier import verify_chain
from app.utils.student_deletion import remove_student_from_teacher_scope
from tests.helpers import temporal
from tests.helpers.canonical_classroom import provision_classroom
from tests.helpers.class_domain import enable_class_feature
from tests.helpers.classroom_initializer import initialize
from tests.helpers.ledger import create_ledger_idempotent_transaction

TERMS = dict(
    insurance_type="TRANSACTION", premium="10.00", charge_frequency="WEEKLY",
    reimbursement_percentage="100", payout_multiple="5", claims_per_week_equivalent="1",
    claim_window_days="7", bill_preview_days=3, nonpayment_mode="ACCUMULATE", title="Cover",
)
RETRY, SKIP = renewal.RETRY, renewal.SKIP


def _ids():
    return dict(correlation_id=f"corr_{uuid4().hex}", idempotency_key=f"decision:{uuid4().hex}")


class World:
    """A class with one weekly policy bought by ``holders`` students on Jan 10."""

    def __init__(self, classroom, *, holders=1, funds="100.00", **terms):
        self.classroom, self.class_id = classroom, classroom.class_id
        self.teacher = CanonicalContext(
            user_id=classroom.teacher_user_id, class_id=self.class_id,
            seat_id=classroom.teacher_seat_id, actor_role="teacher",
        )
        enable_class_feature(class_id=self.class_id, feature="insurance")
        self.policy = self.configure(self.at(9), **terms)
        self.teacher_user_id = classroom.teacher_user_id
        self.students = classroom.students[:holders]
        self.seats = [s.seat_id for s in self.students]
        for student in self.students:
            self.fund(student.seat_id, self.at(10, 14), funds)
            with temporal.pinned_clock(self.at(10, 15)):
                result = execute_purchase_insurance(
                    canonical_context=self.student_context(student),
                    policy_uuid=self.policy, idempotency_key=f"buy:{uuid4().hex}",
                )
                db.session.commit()
            assert result.success, result.error_message

    def at(self, day, hour=0):
        """Class wall time on January ``day`` 2027 (32 is Feb 1)."""
        start = temporal.class_wall_time(self.class_id, date(2027, 1, 1), hour)
        return temporal.calendar_days_later(start, day - 1, class_id=self.class_id)

    def student_context(self, student):
        return CanonicalContext(
            user_id=student.user_id, class_id=self.class_id,
            seat_id=student.seat_id, actor_role="student",
        )

    def configure(self, when, *, supersedes=None, **terms):
        with temporal.pinned_clock(when):
            policy_uuid = configure_insurance_definition(
                class_id=self.class_id, submission={**TERMS, **terms},
                canonical_context=self.teacher, supersedes_policy_uuid=supersedes, **_ids(),
            ).policy_uuid
            db.session.commit()
        return policy_uuid

    def set_availability(self, when, state, policy_uuid=None):
        with temporal.pinned_clock(when):
            set_insurance_definition_availability(
                class_id=self.class_id, policy_uuid=policy_uuid or self.policy,
                availability_state=state, canonical_context=self.teacher, **_ids(),
            )
            db.session.commit()

    def fund(self, seat_id, when, amount):
        if not Decimal(amount):
            return
        with temporal.pinned_clock(when):
            with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"fund:{uuid4().hex}"):
                create_ledger_idempotent_transaction(
                    idempotency_key=f"fund:{uuid4().hex}", seat_id=seat_id,
                    class_id=self.class_id, amount=Decimal(amount), account_type="checking",
                    type="payroll", description="Test funding",
                )
            db.session.commit()

    def run_job(self, when):
        with temporal.pinned_clock(when):
            run_insurance_renewal_job()
        db.session.expire_all()

    def entitlements(self, student=0):
        return [
            row.entitlement_id for row in EntitlementEvent.query.filter_by(
                class_id=self.class_id, target_seat_id=self.seats[student],
                event_type="GRANTED", entitlement_type="INSURANCE",
            ).order_by(EntitlementEvent.timestamp).all()
        ]

    def ref(self, student=0, lineage=0):
        return premium_lineage_ref(self.entitlements(student)[lineage])

    def cycles(self, student=0, lineage=0):
        db.session.expire_all()
        return obligations.get_bill_cycles_for_internal_ref(self.ref(student, lineage))

    def events(self, student=0, lineage=0, number=2):
        """Event types recorded on one period, in order."""
        cycle = next(c for c in self.cycles(student, lineage) if c.cycle_number == number)
        rows = ObligationAssessment.query.filter_by(
            class_id=self.class_id, bill_cycle_id=cycle.id,
        ).order_by(ObligationAssessment.id).all()
        return [row.event_type for row in rows]

    def state(self, student=0, lineage=0, number=2):
        entitlement_id = self.entitlements(student)[lineage]
        return obligations.get_obligation_state(
            renewal.premium_correlation_id(entitlement_id, number))

    def usable(self, when, student=0, lineage=0):
        return is_insurance_usable(
            self.class_id, self.entitlements(student)[lineage], reference_time_utc=when)

    def shown(self, when):
        with temporal.pinned_clock(when):
            return renewal.list_missed_premiums(self.class_id)

    def decide(self, when, choice, block=None, **overrides):
        block = block or self.shown(when)[0]
        arguments = dict(
            class_id=self.class_id, offering_id=block.offering_id, choice=choice,
            shown_cycle_ids=block.cycle_ids, canonical_context=self.teacher,
        )
        arguments.update(overrides)
        with temporal.pinned_clock(when):
            result = renewal.decide_missed_premiums(**arguments)
            db.session.commit()
        db.session.expire_all()
        return result

    def cancel(self, when, student=0):
        with temporal.pinned_clock(when):
            result = execute_cancel_insurance(
                canonical_context=self.student_context(self.students[student]),
                policy_uuid=self.policy, idempotency_key=f"cancel:{uuid4().hex}",
            )
            db.session.commit()
        db.session.expire_all()
        return result

    def counts(self):
        db.session.expire_all()
        return (
            ObligationAssessment.query.filter_by(class_id=self.class_id).count(),
            Transaction.query.filter_by(class_id=self.class_id).count(),
            sum(len(self.cycles(s, n)) for s in range(len(self.seats))
                for n in range(len(self.entitlements(s)))),
            self.decision_audits().count(),
        )

    def decision_audits(self):
        return AuditEvent.query.filter_by(
            class_id=self.class_id, table_name="insurance_premium_decision")


def _outage(app, **kwargs):
    """Bought Jan 10, first job run Jan 26: period 2 missed, period 3 running."""
    w = World(initialize("chemistry_p1", app), **kwargs)
    w.run_job(w.at(26, 9))
    return w


# --------------------------------------------------------------------------- #
# §V.B the job                                                                 #
# --------------------------------------------------------------------------- #


def test_billing_states_of_a_healthy_week(app):
    w = World(initialize("chemistry_p1", app))
    w.run_job(w.at(12))  # not at the assessment point: no cycle
    assert len(w.cycles()) == 1
    w.run_job(w.at(14))  # billed on time
    assert w.events(number=2) == ["ASSESSMENT", "PAYMENT"]
    assert w.shown(w.at(14)) == []


def test_a_late_run_inside_the_period_is_billed_as_usual(app):
    w = World(initialize("chemistry_p1", app))
    w.run_job(w.at(18))
    assert w.events(number=2) == ["ASSESSMENT", "PAYMENT"]
    assert w.shown(w.at(18)) == []


@pytest.mark.parametrize("seconds, billed", [(-1, True), (0, False)])
def test_a_period_is_missed_from_the_instant_it_ends(app, seconds, billed):
    w = World(initialize("chemistry_p1", app))
    w.run_job(temporal.shifted(w.at(24), seconds=seconds))
    assert w.events(number=2) == (["ASSESSMENT", "PAYMENT"] if billed else [])


def test_one_missed_period_is_recorded_not_billed_and_coverage_continues(app):
    w = _outage(app)

    assert [c.cycle_number for c in w.cycles()] == [1, 2, 3]
    assert w.events(number=2) == [] and w.events(number=3) == []  # missed, then deferred
    assert Transaction.query.filter_by(class_id=w.class_id, type="insurance_premium").count() == 1
    assert w.usable(w.at(18)) and w.usable(w.at(26, 10))
    [block] = w.shown(w.at(26, 10))
    assert block.offering_id == w.policy and block.title == "Cover"
    assert [(p.cycle_number, p.start_utc, p.end_utc, p.premium) for p in block.periods] == [
        (2, w.at(17), w.at(24), Decimal("10.00")), (3, w.at(24), w.at(31), Decimal("10.00")),
    ]
    assert block.student_count == 1


def test_several_missed_periods_keep_anchored_boundaries(app):
    w = World(initialize("chemistry_p1", app), holders=2)
    w.run_job(w.at(40))  # Feb 9
    w.run_job(w.at(40, 1))

    assert [c.cycle_boundary_at for c in w.cycles()][1:] == [w.at(17), w.at(24), w.at(31), w.at(38)]
    assert all(w.events(1, number=n) == [] for n in (2, 3, 4, 5))
    [block] = w.shown(w.at(40, 1))
    assert len(block.cycle_ids) == 8 and block.student_count == 2


def test_a_recorded_period_not_yet_begun_is_billed_after_the_decision(app):
    w = _outage(app)
    w.run_job(w.at(29))  # period 4 (Jan 31) recorded, still deferred
    assert w.events(number=4) == []
    [block] = w.shown(w.at(29))
    assert [p.cycle_number for p in block.periods] == [2, 3]  # not yet begun: not shown

    assert w.decide(w.at(29), SKIP).success
    assert w.shown(w.at(31, 1)) == []  # released: begun and unbilled, but not missed
    w.run_job(w.at(29, 1))
    assert w.events(number=4) == ["ASSESSMENT", "PAYMENT"]


# --------------------------------------------------------------------------- #
# §V.C the decision                                                            #
# --------------------------------------------------------------------------- #


def test_retry_bills_each_period_under_its_own_version(app):
    w = World(initialize("chemistry_p1", app), holders=2)
    w.fund(w.seats[1], w.at(10, 16), "0.01")
    # Student 2 keeps only the change from the purchase.
    with temporal.pinned_clock(w.at(10, 17)):
        with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"spend:{uuid4().hex}"):
            create_ledger_idempotent_transaction(
                idempotency_key=f"spend:{uuid4().hex}", seat_id=w.seats[1], class_id=w.class_id,
                amount=Decimal("-85.00"), account_type="checking", type="purchase",
                description="Spent",
            )
        db.session.commit()
    # Edited on Jan 19: after period 2's assessment point, before period 3's.
    w.configure(w.at(19), supersedes=w.policy, premium="15.00")
    w.run_job(w.at(26, 9))
    [block] = w.shown(w.at(26, 9))
    assert sorted({(p.start_utc, p.premium) for p in block.periods}) == [
        (w.at(17), Decimal("10.00")), (w.at(24), Decimal("15.00"))]

    result = w.decide(w.at(26, 10), RETRY)

    assert result.success and sorted(result.decided_cycle_ids) == sorted(block.cycle_ids)
    assert w.state(0).is_satisfied and w.state(0, 1, 1).assessed_amount == Decimal("15.00")
    assert w.state(0, 1, 1).is_satisfied
    assert w.state(1).is_outstanding and w.state(1, 1, 1).is_outstanding  # 5.01 left
    assert w.events(number=2) == ["ASSESSMENT", "PAYMENT"]


@pytest.mark.parametrize("mode", ["CANCEL_AFTER_X_DAYS", "ACCUMULATE"])
def test_a_retried_premium_restricts_only_prospectively(app, mode):
    """Period 2 ended unbilled; period 3 is still running, so it is ordinary late billing."""
    extra = {"cancel_after_days": 3} if mode == "CANCEL_AFTER_X_DAYS" else {}
    w = _outage(app, funds="10.00", nonpayment_mode=mode, **extra)
    assert w.usable(w.at(26, 10))  # undecided: nothing is owed

    assert w.decide(w.at(27, 9), RETRY).success

    assert w.usable(w.at(27, 8))  # never retroactive
    assert not w.usable(w.at(27, 9))  # period 3 gates from its assessment
    w.fund(w.seats[0], w.at(27, 10), "10.00")
    with temporal.pinned_clock(w.at(27, 11)):
        paid = execute_insurance_premium_payment(
            class_id=w.class_id, seat_id=w.seats[0], entitlement_id=w.entitlements()[0],
            correlation_id=renewal.premium_correlation_id(w.entitlements()[0], 3),
            idempotency_key=f"pay:{uuid4().hex}",
        )
        db.session.commit()
    assert paid.success, paid.error_message
    db.session.expire_all()
    assert w.state(number=2).is_outstanding

    if mode == "ACCUMULATE":
        assert not w.usable(w.at(27, 12))  # the missed premium gates from assessment
        return
    # CANCEL: the missed premium gates only at its own deadline, three days on.
    assert w.usable(temporal.shifted(w.at(30, 9), seconds=-1))
    assert not w.usable(w.at(30, 9))
    w.run_job(w.at(30, 9))
    expired = EntitlementEvent.query.filter_by(class_id=w.class_id, event_type="EXPIRED").one()
    assert expired.timestamp == w.at(30, 9)


def test_skip_waives_without_money_and_is_audited(app):
    w = _outage(app, holders=2)
    money = Transaction.query.filter_by(class_id=w.class_id).count()

    assert w.decide(w.at(26, 10), SKIP).success

    for student in (0, 1):
        for number in (2, 3):
            assert w.events(student, number=number) == ["ASSESSMENT", "WAIVED"]
            assert w.state(student, number=number).is_waived
        rows = ObligationAssessment.query.filter_by(
            internal_ref=w.ref(student), bill_cycle_id=w.cycles(student)[1].id).all()
        assert {row.timestamp for row in rows} == {w.at(26, 10)}
    assert Transaction.query.filter_by(class_id=w.class_id).count() == money
    evaluation = renewal.evaluate_premium(
        w.class_id, renewal.premium_correlation_id(w.entitlements()[0], 2),
        cancel_after_days=3, reference_time_utc=w.at(27))
    assert evaluation.status is renewal.PremiumStatus.WAIVED
    assert w.usable(w.at(26, 11))
    audits = w.decision_audits().all()
    assert len(audits) == 4
    assert {(a.operation, a.actor_type, a.seat_id) for a in audits} == {
        ("TRANSITION", "teacher", w.teacher.seat_id)}
    assert len({a.correlation_id for a in audits}) == 1
    assert verify_chain(f"class:{w.class_id}").state == "VERIFIED"
    assert w.shown(w.at(26, 11)) == []
    w.run_job(w.at(28))  # billing resumes at the next assessment point
    assert w.events(number=4) == ["ASSESSMENT", "PAYMENT"]


def test_skip_is_one_transaction(app, monkeypatch):
    w = _outage(app, holders=2)
    before = w.counts()
    real, calls = renewal.emit_audit_event, []

    def failing(*args, **kwargs):
        calls.append(1)
        if len(calls) == 3:
            raise RuntimeError("mid-decision failure")
        return real(*args, **kwargs)

    monkeypatch.setattr(renewal, "emit_audit_event", failing)
    with pytest.raises(RuntimeError):
        w.decide(w.at(26, 10), SKIP)
    db.session.rollback()

    assert w.counts() == before


@pytest.mark.parametrize("shown", ["subset", "extra", "empty"])
def test_a_stale_decision_writes_nothing(app, shown):
    w = _outage(app)
    [block] = w.shown(w.at(26, 10))
    ids = {
        "subset": block.cycle_ids[:1],
        "extra": block.cycle_ids + [w.cycles()[0].id],
        "empty": [],
    }[shown]
    before = w.counts()

    result = w.decide(w.at(26, 10), SKIP, block, shown_cycle_ids=ids)

    assert (result.success, result.error_code) == (False, "STALE_DECISION")
    assert w.counts() == before


def test_a_begun_period_not_yet_recorded_is_refused_as_reconciliation_pending(app):
    w = _outage(app)
    [block] = w.shown(w.at(26, 10))
    before = w.counts()

    result = w.decide(w.at(32), SKIP, block)  # period 4 began Jan 31, no run since

    assert result.error_code == "RECONCILIATION_PENDING"
    assert w.counts() == before


def test_a_repeated_decision_succeeds_without_writing(app):
    w = _outage(app)
    [block] = w.shown(w.at(26, 10))
    assert w.decide(w.at(26, 10), RETRY, block).success
    before = w.counts()

    again = w.decide(w.at(26, 11), RETRY, block)

    assert again.success and again.decided_cycle_ids == []
    assert w.decide(w.at(26, 11), SKIP, block).error_code == "STALE_DECISION"
    assert w.counts() == before


def test_a_period_missed_after_a_decision_needs_a_new_one(app):
    w = _outage(app)
    assert w.decide(w.at(26, 10), SKIP).success

    w.run_job(w.at(40))  # Feb 9: period 4 ended unrecorded

    assert w.events(number=4) == [] and w.events(number=5) == []
    [block] = w.shown(w.at(40))
    assert [p.cycle_number for p in block.periods] == [4, 5]


def test_the_decision_is_scoped_to_its_class_and_teacher(app):
    w = _outage(app)
    other = World(provision_classroom("ap_csp_p3"))
    other.run_job(other.at(26, 9))
    [block] = w.shown(w.at(26, 10))
    [theirs] = other.shown(other.at(26, 10))
    before, their_before = w.counts(), other.counts()

    def refused(**overrides):
        return w.decide(w.at(26, 10), SKIP, block, **overrides).error_code

    assert refused(canonical_context=w.student_context(w.students[0])) == "NOT_AUTHORIZED"
    assert refused(canonical_context=other.teacher) == "NOT_AUTHORIZED"
    assert refused(canonical_context=CanonicalContext(
        user_id=w.students[0].user_id, class_id=w.class_id,
        seat_id=w.seats[0], actor_role="teacher",
    )) == "NOT_AUTHORIZED"
    assert refused(offering_id=theirs.offering_id) == "OFFERING_NOT_FOUND"
    assert refused(shown_cycle_ids=theirs.cycle_ids) == "STALE_DECISION"
    assert w.counts() == before

    assert w.decide(w.at(26, 10), SKIP, block).success
    assert other.counts() == their_before
    assert other.events(number=2) == []


def test_a_removed_students_cycles_are_not_listed(app):
    w = _outage(app, holders=2)
    db.session.expunge_all()
    with FEATContext("FEAT-IDEN-006", idempotency_key=f"delete:{uuid4().hex}"):
        assert remove_student_from_teacher_scope(
            w.seats[1], w.teacher_user_id, w.class_id)
    db.session.commit()

    [block] = w.shown(w.at(26, 10))
    assert {p.seat_id for p in block.periods} == {w.seats[0]}
    assert w.decide(w.at(26, 10), SKIP, block).success


# --------------------------------------------------------------------------- #
# §V.A versions                                                                #
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("seconds, stops_at", [(0, 17), (1, 24)])
def test_retirement_counts_only_from_the_assessment_point(app, seconds, stops_at):
    w = World(initialize("chemistry_p1", app))
    w.set_availability(temporal.shifted(w.at(14), seconds=seconds), defs.RETIRED)

    w.run_job(w.at(26, 9))  # late: resolved as of each period's own point

    assert w.cycles()[-1].next_assessment_at is None
    assert w.cycles()[-1].cycle_boundary_at == w.at(stops_at)


def _bad_version(w, supersedes, *, state=defs.IN_USE, **stamps):
    """A row in a shape no command produces today, as older data may hold."""
    with temporal.pinned_clock(w.at(11)), FEATContext("FEAT-CLASS-003", **_ids()):
        row = defs.create_insurance_definition(
            class_id=w.class_id, availability_state=state,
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


def _operational_reports():
    return db.session.execute(text(
        "SELECT correlation_id FROM operational_events "
        "WHERE message = 'insurance.insurance_renewal_version_unresolved'"
    )).scalars().all()


@pytest.mark.parametrize("shape", ["R1", "R3", "R5", "sibling", "scheduled-before-it-existed"])
def test_an_unresolved_history_writes_nothing_and_is_reported(app, shape):
    w = World(initialize("chemistry_p1", app))
    other = World(provision_classroom("ap_csp_p3"))
    if shape == "scheduled-before-it-existed":
        with FEATContext("FEAT-CLASS-003", **_ids()):
            defs.get_insurance_definition(w.policy, class_id=w.class_id).created_at = w.at(20)
        db.session.commit()
    elif shape == "sibling":
        # The lineage sits on one branch; the bad row is on the other.
        current = _bad_version(w, w.policy)
        _bad_version(w, w.policy, state=defs.RETIRED)
        with FEATContext("FEAT-CLASS-003", **_ids()):
            grant = EntitlementEvent.query.filter_by(
                class_id=w.class_id, entitlement_id=w.entitlements()[0]).one()
            cycle = w.cycles()[0]
            grant.payload = {**grant.payload, "policy_uuid": current}
            cycle.policy_uuid = current
        db.session.commit()
    else:
        stamps = {
            "R1": dict(state=defs.RETIRED),
            "R3": dict(retired_at=w.at(12)),
            "R5": dict(state=defs.RETIRED, retired_at=w.at(10)),
        }[shape]
        _bad_version(w, w.policy, **stamps)
    before = w.counts()

    w.run_job(w.at(26, 9))

    assert w.counts() == before
    assert w.shown(w.at(26, 10)) == []
    assert _operational_reports() == [f"insurance-integrity:{w.entitlements()[0]}"]
    assert len(other.cycles()) == 3  # unrelated lineages still run


# --------------------------------------------------------------------------- #
# §VII cancellation during a gap                                               #
# --------------------------------------------------------------------------- #


def test_cancel_during_a_gap_first_records_the_begun_periods(app):
    w = World(initialize("chemistry_p1", app))

    result = w.cancel(w.at(29))  # period 4's point has passed; it starts Jan 31

    assert result.success and result.coverage_boundary_at == w.at(31)
    assert [(c.cycle_number, c.next_assessment_at) for c in w.cycles()][1:] == [
        (2, w.at(24)), (3, w.at(31)), (4, None)]
    assert w.events(number=2) == [] and w.events(number=3) == []
    [block] = w.shown(w.at(29))
    assert [p.cycle_number for p in block.periods] == [2, 3]


def test_cancel_in_a_late_running_period_bills_it(app):
    w = World(initialize("chemistry_p1", app))

    result = w.cancel(w.at(18))

    assert result.success and result.coverage_boundary_at == w.at(24)
    assert w.events(number=2) == ["ASSESSMENT", "PAYMENT"]


def test_cancel_during_a_gap_follows_an_edit_made_in_it(app):
    w = World(initialize("chemistry_p1", app))
    w.configure(w.at(19), supersedes=w.policy, premium="15.00")

    result = w.cancel(w.at(26))

    assert result.success and result.coverage_boundary_at == w.at(31)
    assert result.internal_ref == w.ref(0, 1)
    assert w.cycles(0, 0)[-1].cycle_boundary_at == w.at(24)


@pytest.mark.parametrize("day, allowed", [(16, True), (26, False)])
def test_cancel_with_an_unresolved_history(app, day, allowed):
    w = World(initialize("chemistry_p1", app))
    _bad_version(w, w.policy, state=defs.RETIRED)
    before = w.counts()

    result = w.cancel(w.at(day))

    assert result.success is allowed
    if not allowed:
        assert result.error_code == "RENEWAL_RECONCILIATION_PENDING"
        assert "reconciliation is pending" in result.error_message
        assert w.counts() == before


# --------------------------------------------------------------------------- #
# Concurrency                                                                  #
# --------------------------------------------------------------------------- #


def _race(app, monkeypatch, target, first, second):
    """Run ``second`` while ``first`` is paused after ``target``; return (results, second_waited)."""
    real = getattr(renewal, target)
    worker, paused, waited, done = local(), Event(), Event(), Event()

    def pausing(*args, **kwargs):
        value = real(*args, **kwargs)
        if getattr(worker, "first", False) and not paused.is_set():
            pid = db.session.execute(text("SELECT pg_backend_pid()")).scalar_one()
            paused.set()
            deadline = monotonic() + 10
            while not done.is_set() and monotonic() < deadline:
                with db.engine.connect() as probe:
                    if probe.execute(text(
                        "SELECT count(*) FROM pg_stat_activity WHERE :p = ANY(pg_blocking_pids(pid))"
                    ), {"p": pid}).scalar_one():
                        waited.set()
                        break
                done.wait(.01)
        return value

    monkeypatch.setattr(renewal, target, pausing)

    def run(action, is_first):
        with app.app_context():
            worker.first = is_first
            try:
                if not is_first:
                    assert paused.wait(10)
                result = action()
                db.session.commit()
                return result
            finally:
                worker.first = False
                if not is_first:
                    done.set()
                db.session.remove()

    db.session.remove()
    with ThreadPoolExecutor(max_workers=2) as pool:
        a = pool.submit(run, first, True)
        b = pool.submit(run, second, False)
        results = a.result(timeout=30), b.result(timeout=30)
    return results, waited.is_set()


def _racing(w, block, choice):
    return lambda: renewal.decide_missed_premiums(
        class_id=w.class_id, offering_id=block.offering_id, choice=choice,
        shown_cycle_ids=block.cycle_ids, canonical_context=w.teacher)


@pytest.mark.parametrize("choice", [RETRY, SKIP])
@pytest.mark.parametrize("job_first", [True, False], ids=["job-first", "decision-first"])
def test_the_job_and_a_decision_never_bill_a_period_twice(app, monkeypatch, choice, job_first):
    w = _outage(app)
    [block] = w.shown(w.at(26, 10))
    decide = _racing(w, block, choice)
    order = (run_insurance_renewal_job, decide) if job_first else (decide, run_insurance_renewal_job)
    target = "schedule_next_bill_cycle" if job_first else "assess_obligation"

    with temporal.pinned_clock(w.at(29)):  # the job has period 4 to record
        results, waited = _race(app, monkeypatch, target, *order)

    assert waited
    assert [r.success for r in results if r is not None] == [True]
    satisfaction = "WAIVED" if choice == SKIP else "PAYMENT"
    assert [w.events(number=n) for n in (2, 3)] == [["ASSESSMENT", satisfaction]] * 2
    assert len(w.cycles()) == 4


@pytest.mark.parametrize("second_choice", [RETRY, SKIP])
def test_two_decisions_apply_once(app, monkeypatch, second_choice):
    w = _outage(app)
    [block] = w.shown(w.at(26, 10))

    with temporal.pinned_clock(w.at(26, 10)):
        results, waited = _race(
            app, monkeypatch, "assess_obligation",
            _racing(w, block, RETRY), _racing(w, block, second_choice))

    assert waited
    expected = (True, None) if second_choice == RETRY else (False, "STALE_DECISION")
    assert (results[1].success, results[1].error_code) == expected
    assert w.events(number=2) == ["ASSESSMENT", "PAYMENT"]
    assert w.decision_audits().count() == 2
