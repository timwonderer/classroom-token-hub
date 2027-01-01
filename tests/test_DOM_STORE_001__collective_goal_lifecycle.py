"""A collective goal's outcome belongs to the class (DOM-STORE-001 §VIII.E.5).

Owner rulings 2026-12-24. The outcome used to be read back from the contributors,
so unclaiming or deleting them could change it, and one unclaimed contributor
blocked everyone else.
"""

import importlib
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from flask import session

from app.extensions import db
from app.feats.base import FEATContext
from app.feats.identity_feat import activate_student_credentials, bind_authenticated_student_to_class
from app.feats.store_purchase_feat import execute_store_purchase
from app.feats.transaction_void_feat import execute_goal_class_reversal
from app.models import (
    ClassEconomy, CollectiveGoalEvent, EntitlementEvent, Seat, StoreProduct, Transaction,
)
from app.scheduled_tasks import run_collective_goal_expiry_job
from app.services import store_service
from app.services.context_resolver import CanonicalContext
from app.services.ledger_balance_query_service import get_available_balance
from app.services.store import collective_goals
from app.services.store.collective_goals import goal_reversal_state
from tests.helpers import temporal
from tests.helpers.canonical_session import set_canonical_context, request_principal
from tests.helpers.class_domain import enable_class_feature
from tests.helpers.classroom_initializer import initialize_as_teacher
from tests.dom.identity.helpers import prepared_credential_attempt
from tests.test_FEAT_LED_002__reversal_authorization import (
    _balances, _buy, _delete, _fund, _goal, _goal_events, _join, _redeem, _reverse_class, _teacher,
    _unclaim, classroom,  # noqa: F401 - pytest fixture
)
from tests.helpers.class_request import class_request

ENDED = {"redeem": "CONSUMED", "reverse": "REVOKED", "deadline": "EXPIRED"}
RECORDED = {"redeem": ["MET", "REDEEMED"], "reverse": ["MET", "REVERSED"], "deadline": ["EXPIRED"]}
REFUNDED = {"redeem": False, "reverse": True, "deadline": True}


ORDINARY = dict(item_type="delayed", collective_goal_type=None, collective_goal_target=None,
                collective_goal_expires_at=None, collective_goal_instance_code=None)


def _outcomes(room, lineage):
    return sorted(e.event_type for e in CollectiveGoalEvent.query.filter_by(
        class_id=room.class_id, product_lineage_uuid=lineage))


def _version(lineage):
    return StoreProduct.query.filter_by(product_lineage_uuid=lineage).order_by(
        StoreProduct.created_at.desc()).first()


def _after_deadline(room):
    return temporal.pinned_clock(temporal.calendar_days_later(temporal.now(), 40, class_id=room.class_id))


def _decide(room, lineage, action):
    if action == "redeem":
        _redeem(room, lineage)
    elif action == "reverse":
        _reverse_class(room, lineage)
        db.session.commit()
    else:
        with _after_deadline(room):
            run_collective_goal_expiry_job()


def _reclaim(room, student, username="cometreturn"):
    db.session.expire_all()
    result = activate_student_credentials(
        **prepared_credential_attempt(seat_id=student.seat_id, username=username),
        seat_id=student.seat_id, user_id=None, username=username, pin="4826", passphrase="new-passphrase7",
        claim_generation=db.session.get(Seat, student.seat_id).claim_generation,
        correlation_id="goal-reclaim", idempotency_key=f"goal:reclaim:{student.seat_id}")
    assert result.success, result.error_message
    db.session.commit()


def _seat_rows(seat_id):
    """Every economic row on a seat, by identity."""
    return (
        sorted(e.event_id for e in EntitlementEvent.query.filter_by(target_seat_id=seat_id)),
        sorted(t.id for t in Transaction.query.filter_by(seat_id=seat_id)),
    )


def _try_buy(room, student, lineage):
    _fund(room, student)
    result = execute_store_purchase(
        canonical_context=CanonicalContext(user_id=student.user_id, class_id=room.class_id,
                                           seat_id=student.seat_id, actor_role="student"),
        policy_uuid=_version(lineage).policy_uuid, quantity=1)
    db.session.commit()
    return result


def _edit(room, lineage, **changes):
    current = store_service.get_current_version(room.class_id, lineage)
    definition = {f: getattr(current, f) for f in store_service._DEFINITION_FIELDS}
    definition.update(changes)
    try:
        with FEATContext("FEAT-SETTINGS-001", idempotency_key=f"goal:edit:{changes}"):
            store_service.supersede_product(
                current=current, definition=definition, actor_seat_id=room.teacher_seat_id)
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise


def test_DOM_POL_001__a_goal_refund_names_the_purchased_version(app, classroom):
    buyer = classroom.students[0]
    lineage, _purchases = _goal(classroom, [buyer], collective_goal_target=3)
    bought = _version(lineage).name
    _edit(classroom, lineage, name="Renamed Goal")

    _decide(classroom, lineage, "deadline")

    refund = Transaction.query.filter_by(
        class_id=classroom.class_id, seat_id=buyer.seat_id, type="REVERSAL").one()
    assert refund.description == f"Refund: collective goal not reached - {bought}"


def test_DOM_POL_001__a_goal_refund_without_its_version_is_still_paid(app, classroom, monkeypatch, caplog):
    """No workflow produces such a contribution, so the product read is stubbed."""
    buyer = classroom.students[0]
    lineage, (purchase,) = _goal(classroom, [buyer], collective_goal_target=3)
    paid = -purchase.amount
    _edit(classroom, lineage, name="Renamed Goal")
    monkeypatch.setattr(store_service, "resolve_entitlement_product", lambda event: None)

    _decide(classroom, lineage, "deadline")
    _decide(classroom, lineage, "deadline")

    refund = Transaction.query.filter_by(
        class_id=classroom.class_id, seat_id=buyer.seat_id, type="REVERSAL").one()
    assert (refund.amount, refund.description) == (paid, "Refund: collective goal not reached")
    assert caplog.text.count("Integrity defect") == 1


# ---- class outcome now, unclaimed seat later -------------------------------

@pytest.mark.parametrize("action", ["redeem", "reverse", "deadline"])
def test_DOM_IDEN_002__an_unclaimed_contributor_settles_once_after_reclaim(
    client, app, classroom, action,
):
    present, absent = classroom.students[:2]
    lineage, _purchases = _goal(classroom, [present, absent],
                                collective_goal_target=3 if action == "deadline" else 2)
    _unclaim(client, absent)
    frozen = _seat_rows(absent.seat_id)

    _decide(classroom, lineage, action)

    assert _outcomes(classroom, lineage) == RECORDED[action], "the class outcome does not wait"
    assert [e.target_seat_id for e in EntitlementEvent.query.filter_by(
        product_id=lineage, event_type=ENDED[action])] == [present.seat_id]
    run_collective_goal_expiry_job()
    assert _seat_rows(absent.seat_id) == frozen, "nothing is written on the frozen seat"

    _reclaim(classroom, absent)
    run_collective_goal_expiry_job()

    assert _goal_events(classroom, lineage, ENDED[action]) == 2
    paid = Decimal("100.00") if REFUNDED[action] else Decimal("95.00")
    assert _balances(classroom, [present, absent]) == [paid, paid], "no refund is forfeited"
    settled = _seat_rows(absent.seat_id)
    run_collective_goal_expiry_job()
    assert _seat_rows(absent.seat_id) == settled, "settled once"
    assert _outcomes(classroom, lineage) == RECORDED[action]


@pytest.mark.parametrize("action", ["redeem", "reverse", "deadline"])
def test_DOM_STORE_001__the_outcome_survives_every_contributor(client, app, classroom, action):
    buyers = classroom.students[:2]
    lineage, _purchases = _goal(classroom, buyers, collective_goal_target=3 if action == "deadline" else 2)
    _unclaim(client, buyers[1])
    _decide(classroom, lineage, action)
    for student in buyers:
        _delete(classroom, student)
    assert not EntitlementEvent.query.filter_by(product_id=lineage).count()
    before = Transaction.query.count()

    run_collective_goal_expiry_job()

    assert _outcomes(classroom, lineage) == RECORDED[action]
    assert Transaction.query.count() == before
    assert not _try_buy(classroom, classroom.students[2], lineage).success


# ---- met is recorded by whatever completes the goal, and is final ----------

def test_DOM_STORE_001__met_is_final_for_roster_contributors_and_terms(client, app, classroom):
    lineage, _purchases = _goal(classroom, classroom.students[:2])
    assert _outcomes(classroom, lineage) == ["MET"]

    assert not _try_buy(classroom, classroom.students[2], lineage).success, "a met goal takes no more"
    _edit(classroom, lineage, collective_goal_target=50)
    assert not _try_buy(classroom, classroom.students[2], lineage).success, "nor after an edit"
    _join(classroom)
    _unclaim(client, classroom.students[0])
    _delete(classroom, classroom.students[1])
    _delete(classroom, classroom.students[0])
    with _after_deadline(classroom):
        run_collective_goal_expiry_job()

    assert _outcomes(classroom, lineage) == ["MET"]
    page = client.get("/admin/store").get_data(as_text=True)
    assert "Mark as redeemed" in page
    assert _redeem(classroom, lineage) == 0, "redeemable with no contributor left"
    assert goal_reversal_state(classroom.class_id, lineage) == "REDEEMED"


@pytest.mark.parametrize("change", ["lower_target", "unclaim", "delete", "bulk_delete"])
def test_DOM_STORE_001__a_change_that_completes_the_goal_records_met_with_it(
    client, app, classroom, change,
):
    *payers, holdout = classroom.students
    if change == "lower_target":
        lineage, _p = _goal(classroom, payers, collective_goal_target=len(payers) + 1)
    else:
        lineage, _p = _goal(classroom, payers, collective_goal_type="whole_class")
    assert _outcomes(classroom, lineage) == []

    if change == "lower_target":
        _edit(classroom, lineage, collective_goal_target=len(payers))
    elif change == "unclaim":
        _unclaim(client, holdout)
    elif change == "delete":
        _delete(classroom, holdout)
    else:
        response = class_request(client, classroom.class_id).post("/admin/students/bulk-delete", json=dict(
            student_ids=[holdout.seat_id], gate_phrase="DELETE STUDENTS",
            gate_countdown_seconds=30, gate_hold_seconds=10))
        assert response.status_code == 200, response.get_data(as_text=True)

    assert _outcomes(classroom, lineage) == ["MET"]


@pytest.mark.parametrize("path", ["new_account", "existing_account"])
def test_DOM_STORE_001__a_returning_contributor_can_complete_the_goal(client, app, classroom, path):
    leaver, other = classroom.students[:2]
    lineage, _p = _goal(classroom, [leaver])
    _unclaim(client, leaver)
    _fund(classroom, other)
    _buy(classroom, other, _version(lineage))
    assert _outcomes(classroom, lineage) == [], "an unclaimed seat is not counted"

    if path == "new_account":
        _reclaim(classroom, leaver)
    else:
        class_id = classroom.class_id
        join_code = db.session.get(ClassEconomy, class_id).join_code
        other = initialize_as_teacher("biology_block_a", client, app)
        elsewhere = other.students[0].user_id
        set_canonical_context(session, user_id=elsewhere, class_id=other.class_id,
                              seat_id=other.students[0].seat_id, role="student")
        result = bind_authenticated_student_to_class(
            user_id=elsewhere, join_code=join_code, first_name="Former", last_name="Holder",
            correlation_id="goal-bind", idempotency_key="goal:bind", principal=request_principal())
        assert result.success, result.error_message
        db.session.commit()

    assert _outcomes(classroom, lineage) == ["MET"]


@pytest.mark.parametrize("change", ["purchase", "unclaim"])
def test_DOM_STORE_001__met_commits_with_the_change_or_neither_does(
    client, app, classroom, monkeypatch, change,
):
    *payers, holdout = classroom.students
    lineage, _p = _goal(classroom, payers, collective_goal_type="whole_class")
    _fund(classroom, holdout)
    real = collective_goals.record_goal_outcome

    def fail_after_recording(*args):
        real(*args)
        raise RuntimeError("injected")

    monkeypatch.setattr(collective_goals, "record_goal_outcome", fail_after_recording)
    if change == "purchase":
        with pytest.raises(RuntimeError, match="injected"):
            _buy(classroom, holdout, _version(lineage))
    else:
        with pytest.raises(AssertionError):  # the route answers 500
            _unclaim(client, holdout)
    db.session.rollback()
    db.session.expire_all()

    assert _outcomes(classroom, lineage) == []
    assert _goal_events(classroom, lineage, "GRANTED") == len(payers)
    assert db.session.get(Seat, holdout.seat_id).user_id is not None


def test_DOM_STORE_001__deleting_a_contributor_before_completion_leaves_the_goal_open(app, classroom):
    leaver, second, third = classroom.students[:3]
    lineage, _p = _goal(classroom, [leaver])
    _delete(classroom, leaver)
    _fund(classroom, second)
    _buy(classroom, second, _version(lineage))
    assert goal_reversal_state(classroom.class_id, lineage) == "OPEN"
    _fund(classroom, third)
    _buy(classroom, third, _version(lineage))
    assert goal_reversal_state(classroom.class_id, lineage) == "MET"


def test_DOM_STORE_001__the_hourly_job_records_a_completion_missed_before_the_deadline(
    app, classroom, monkeypatch,
):
    """What the previous release may leave behind while this one is being deployed."""
    buyers = classroom.students[:2]
    lineage, _p = _goal(classroom, buyers, collective_goal_target=3)
    with monkeypatch.context() as previous_release:
        previous_release.setattr(collective_goals, "record_goals_met", lambda class_id: None)
        _edit(classroom, lineage, collective_goal_target=2)
    assert _outcomes(classroom, lineage) == []
    run_collective_goal_expiry_job()
    assert _outcomes(classroom, lineage) == ["MET"]
    assert _balances(classroom, buyers) == [Decimal("95.00")] * 2


# ---- the deadline decides, the job only settles (owner ruling 2026-12-24) ---

@pytest.mark.parametrize("change", ["unclaim", "delete"])
def test_DOM_STORE_001__a_roster_change_after_the_deadline_cannot_complete_the_goal(
    client, app, classroom, change,
):
    *payers, holdout = classroom.students
    lineage, _p = _goal(classroom, payers, collective_goal_type="whole_class",
                        collective_goal_expires_at=temporal.shifted(temporal.now(), minutes=30))
    with temporal.pinned_clock(temporal.shifted(temporal.now(), minutes=31)):
        _unclaim(client, holdout) if change == "unclaim" else _delete(classroom, holdout)
        assert collective_goals.goal_conditions_hold(_version(lineage)), "the smaller class would satisfy it"
        assert _outcomes(classroom, lineage) == []
        run_collective_goal_expiry_job()
    assert _outcomes(classroom, lineage) == ["EXPIRED"]
    assert _balances(classroom, payers) == [Decimal("100.00")] * len(payers)


@pytest.mark.parametrize("change", ["target", "deadline"])
def test_DOM_STORE_001__goal_terms_are_fixed_once_the_deadline_passes(app, classroom, change):
    buyers = classroom.students[:2]
    lineage, _p = _goal(classroom, buyers, collective_goal_target=3)
    deadline = _version(lineage).collective_goal_expires_at
    with _after_deadline(classroom):
        changes = dict(collective_goal_target=2) if change == "target" else dict(
            collective_goal_target=2, collective_goal_expires_at=temporal.shifted(temporal.now(), hours=48))
        with pytest.raises(store_service.InvalidDefinition, match="deadline has passed"):
            _edit(classroom, lineage, **changes)
        _edit(classroom, lineage, price=Decimal("6.00"))
        assert _version(lineage).collective_goal_expires_at == deadline
        run_collective_goal_expiry_job()
    assert _outcomes(classroom, lineage) == ["EXPIRED"]
    assert _balances(classroom, buyers) == [Decimal("100.00")] * 2


def test_DOM_STORE_001__a_lapsed_goal_nobody_joined_cannot_change_type(app, classroom):
    """Turning it into an ordinary item, then back into a goal, would have given it a new deadline."""
    lineage, _p = _goal(classroom, [])
    with _after_deadline(classroom):
        with pytest.raises(store_service.InvalidDefinition, match="deadline has passed"):
            _edit(classroom, lineage, **ORDINARY)
        run_collective_goal_expiry_job()
    assert _outcomes(classroom, lineage) == ["EXPIRED"]


def test_DOM_STORE_001__a_goal_converted_before_its_deadline_can_become_a_goal_again(app, classroom):
    lineage, _p = _goal(classroom, [])
    _edit(classroom, lineage, **ORDINARY)
    with _after_deadline(classroom):
        _edit(classroom, lineage, **_goal_again(20))
    assert _version(lineage).item_type == "collective"


def test_DOM_STORE_001__a_contribution_accepted_before_the_deadline_counts_if_the_clock_passes_it(
    app, classroom, monkeypatch,
):
    early, late = classroom.students[:2]
    lineage, _p = _goal(classroom, [early])
    deadline = _version(lineage).collective_goal_expires_at
    _fund(classroom, late)
    real = collective_goals.record_goals_met
    with temporal.movable_clock(temporal.shifted(deadline, seconds=-1)) as clock:
        def deadline_passes_first(*args, **kwargs):
            clock.now = temporal.shifted(deadline, seconds=1)
            return real(*args, **kwargs)
        monkeypatch.setattr(collective_goals, "record_goals_met", deadline_passes_first)
        _buy(classroom, late, _version(lineage))
        run_collective_goal_expiry_job()
    assert _outcomes(classroom, lineage) == ["MET"]


def test_DOM_STORE_001__the_student_card_reads_the_recorded_outcome(app, classroom):
    from app.services.store.builders import build_collective_progress_view
    lineage, _p = _goal(classroom, classroom.students[:1])
    view = lambda met: build_collective_progress_view(  # noqa: E731
        item=_version(lineage), purchase_count=2, class_size=3, goal_met=met)
    assert not view(False).is_complete, "enough contributors after the deadline is not a met goal"
    assert view(True).is_complete


# ---- withdrawing, editing, isolation, destruction --------------------------

def test_DOM_STORE_001__a_met_goal_cannot_be_withdrawn_unsettled(client, app, classroom):
    lineage, _p = _goal(classroom, classroom.students[:2])
    page = class_request(client, classroom.class_id).post(f"/admin/item/deactivate/{lineage}", follow_redirects=True).get_data(as_text=True)
    assert "has been met" in page
    assert store_service.get_current_version(classroom.class_id, lineage) is not None


def test_DOM_STORE_001__a_withdrawn_open_goal_is_refunded_at_its_deadline(client, app, classroom):
    buyer = classroom.students[0]
    lineage, _p = _goal(classroom, [buyer])
    class_request(client, classroom.class_id).post(f"/admin/item/deactivate/{lineage}")
    assert store_service.get_current_version(classroom.class_id, lineage) is None
    run_collective_goal_expiry_job()
    assert _outcomes(classroom, lineage) == []
    with _after_deadline(classroom):
        run_collective_goal_expiry_job()
    assert _outcomes(classroom, lineage) == ["EXPIRED"]
    assert _balances(classroom, [buyer]) == [Decimal("100.00")]


@pytest.mark.parametrize("met_then_all_deleted", [False, True])
def test_DOM_STORE_001__an_unresolved_goal_stays_a_goal(app, classroom, met_then_all_deleted):
    buyers = classroom.students[:2] if met_then_all_deleted else classroom.students[:1]
    lineage, _p = _goal(classroom, buyers)
    if met_then_all_deleted:
        for student in buyers:
            _delete(classroom, student)
    with pytest.raises(store_service.InvalidDefinition, match="must stay a goal"):
        _edit(classroom, lineage, **ORDINARY)


@pytest.mark.parametrize("historical_contribution", [False, True])
def test_DOM_STORE_001__an_old_deadline_does_not_withdraw_the_item_a_goal_became(
    app, classroom, monkeypatch, historical_contribution,
):
    buyers = classroom.students[:1] if historical_contribution else []
    lineage, _p = _goal(classroom, buyers)
    _once_a_goal(classroom, lineage, monkeypatch)

    with _after_deadline(classroom):
        run_collective_goal_expiry_job()
        run_collective_goal_expiry_job()

    assert store_service.get_live_product(classroom.class_id, lineage).item_type == "delayed"
    assert _balances(classroom, buyers) == [Decimal("100.00")] * len(buyers)
    assert _outcomes(classroom, lineage) == (["EXPIRED"] if historical_contribution else [])


def test_DOM_STORE_001__the_hourly_job_does_not_revisit_a_settled_goal(app, classroom, monkeypatch):
    settled, _p = _goal(classroom, classroom.students[:2])
    _redeem(classroom, settled)
    still_open, _p = _goal(classroom, classroom.students[:1])
    looked_at, real = [], collective_goals.newest_goal_version
    monkeypatch.setattr(collective_goals, "newest_goal_version",
                        lambda class_id, lineage: looked_at.append(lineage) or real(class_id, lineage))
    monkeypatch.setattr(collective_goals, "unsettled_contributions",
                        lambda class_id, lineage: looked_at.append(lineage) or [])
    run_collective_goal_expiry_job()
    assert looked_at == [still_open]


def _once_a_goal(room, lineage, monkeypatch):
    """The previous release let a goal holding money become an ordinary item."""
    with monkeypatch.context() as previous_release:
        previous_release.setattr(collective_goals, "standing_contributions", lambda *goal: [])
        _edit(room, lineage, **ORDINARY)


def _goal_again(days):
    return dict(item_type="collective", collective_goal_type="fixed", collective_goal_target=1,
                collective_goal_instance_code="AGAIN1",
                collective_goal_expires_at=temporal.calendar_days_later(temporal.now(), days))


def test_DOM_STORE_001__a_converted_goal_expires_for_the_class_while_its_contributor_is_unclaimed(
    client, app, classroom, monkeypatch,
):
    leaver = classroom.students[0]
    lineage, _p = _goal(classroom, [leaver])
    _once_a_goal(classroom, lineage, monkeypatch)
    _unclaim(client, leaver)
    before = _seat_rows(leaver.seat_id)
    with _after_deadline(classroom):
        run_collective_goal_expiry_job()
        assert _outcomes(classroom, lineage) == ["EXPIRED"]
        assert _seat_rows(leaver.seat_id) == before
        _reclaim(classroom, leaver)
        run_collective_goal_expiry_job()
    assert _balances(classroom, [leaver]) == [Decimal("100.00")]


def test_DOM_STORE_001__an_item_turned_back_into_a_goal_is_met_with_the_edit(app, classroom, monkeypatch):
    lineage, _p = _goal(classroom, classroom.students[:1])
    _once_a_goal(classroom, lineage, monkeypatch)
    _edit(classroom, lineage, **_goal_again(20))
    assert _outcomes(classroom, lineage) == ["MET"]
    assert not _try_buy(classroom, classroom.students[1], lineage).success


@pytest.mark.parametrize("already_expired", [False, True])
def test_DOM_STORE_001__turning_an_item_back_into_a_goal_cannot_undo_its_deadline(
    app, classroom, monkeypatch, already_expired,
):
    lineage, _p = _goal(classroom, classroom.students[:1])
    _once_a_goal(classroom, lineage, monkeypatch)
    with _after_deadline(classroom):
        if already_expired:
            run_collective_goal_expiry_job()
        with pytest.raises(store_service.InvalidDefinition, match="deadline has passed"):
            _edit(classroom, lineage, **_goal_again(20))
        run_collective_goal_expiry_job()
    assert _outcomes(classroom, lineage) == ["EXPIRED"]


def test_DOM_STORE_001__a_goal_that_cannot_be_reversed_can_still_be_redeemed(
    client, app, classroom, monkeypatch,
):
    from app.services import ledger_correction_service
    lineage, _p = _goal(classroom, classroom.students[:2])
    monkeypatch.setattr(ledger_correction_service, "resolve_goal_purchases",
                        lambda contributions: ledger_correction_service.GoalClassReversal(False, "No payment found."))
    page = client.get("/admin/store").get_data(as_text=True)
    assert f"/{lineage}" in page and "Mark as redeemed" in page and "No payment found." in page
    assert "Reverse for class" not in page


@pytest.mark.parametrize("action", ["redeem", "reverse", "deadline"])
def test_DOM_STORE_001__settling_a_goal_closes_its_old_redemption_requests(client, app, classroom, action):
    """Students could once ask to use a contribution; such a request must not outlive it."""
    from app.feats.entitlement_lifecycle_feat import execute_use_item_request
    from app.services.redemption_query_service import get_pending_redemption_count, list_resolved_redemptions
    buyers = classroom.students[:1 if action == "deadline" else 2]
    lineage, _p = _goal(classroom, buyers)
    grant = EntitlementEvent.query.filter_by(target_seat_id=buyers[0].seat_id, event_type="GRANTED").one()
    execute_use_item_request(
        class_id=classroom.class_id, seat_id=buyers[0].seat_id, entitlement_id=grant.entitlement_id,
        action_payload={"action": "REQUEST", "details": "Friday please"}, idempotency_key="goal:old-request")
    db.session.commit()
    assert get_pending_redemption_count(classroom.class_id) == 1

    _decide(classroom, lineage, action)

    assert get_pending_redemption_count(classroom.class_id) == 0
    ended = EntitlementEvent.query.filter_by(
        entitlement_id=grant.entitlement_id, event_type=ENDED[action]).one()
    assert ended.payload["details"] == "Friday please"
    # Only the student who asked has a request to show in the teacher's history.
    history = list_resolved_redemptions(classroom.class_id)
    assert [(v.seat_id, v.outcome, v.student_note) for v in history] == (
        [(buyers[0].seat_id, "APPROVED", "Friday please")] if action == "redeem" else [])


@pytest.mark.parametrize("decision", ["approve", "reject"])
def test_DOM_STORE_001__an_old_request_cannot_settle_one_student_of_a_goal(client, app, classroom, decision):
    """Denying one would spend the contribution unrefunded and miss the class refund."""
    from app.feats.entitlement_lifecycle_feat import execute_use_item_request
    from app.models import PendingAction
    buyers = classroom.students[:2]
    lineage, _p = _goal(classroom, buyers)
    grant = EntitlementEvent.query.filter_by(target_seat_id=buyers[0].seat_id, event_type="GRANTED").one()
    execute_use_item_request(
        class_id=classroom.class_id, seat_id=buyers[0].seat_id, entitlement_id=grant.entitlement_id,
        action_payload={"action": "REQUEST"}, idempotency_key="goal:one-student")
    db.session.commit()
    request_id = PendingAction.query.filter_by(entitlement_id=grant.entitlement_id).one().pending_action_id

    refused = class_request(client, grant.class_id).post(f"/api/{decision}-redemption", json={"request_id": request_id})
    assert refused.status_code == 409
    assert "whole class" in refused.get_json()["message"]
    assert class_request(client, grant.class_id).post("/api/return-redemption", json={"request_id": request_id}).status_code == 200
    _reverse_class(classroom, lineage)
    db.session.commit()
    assert _balances(classroom, buyers) == [Decimal("100.00")] * 2


def test_INV_ARC_004__an_outcome_belongs_to_one_class(client, app, classroom):
    lineage, _p = _goal(classroom, classroom.students[:2])
    other = initialize_as_teacher("biology_block_a", client, app)
    enable_class_feature(class_id=other.class_id, feature="store")
    assert collective_goals.goal_outcomes(other.class_id, [lineage]) == {}
    assert collective_goals.goal_outcomes(classroom.class_id, [lineage]) == {lineage: {"MET"}}


@pytest.mark.parametrize("statement", [
    "UPDATE collective_goal_events SET event_type = 'EXPIRED'", "DELETE FROM collective_goal_events",
])
def test_DOM_STORE_001__outcomes_are_append_only(app, classroom, statement):
    _goal(classroom, classroom.students[:2])
    with pytest.raises(sa.exc.DBAPIError, match="immutable"):
        db.session.execute(sa.text(statement))
    db.session.rollback()


@pytest.mark.parametrize("recorded, second", [
    ("MET", "EXPIRED"), ("EXPIRED", "MET"), ("REDEEMED", "REVERSED"), ("REVERSED", "REDEEMED"),
])
def test_DOM_STORE_001__contradictory_outcomes_are_refused_by_the_database(app, classroom, recorded, second):
    with pytest.raises(sa.exc.IntegrityError):
        with FEATContext("FEAT-TEST-SETUP", idempotency_key="goal:contradiction"):
            collective_goals.record_goal_outcome(classroom.class_id, "lineage", recorded)
            collective_goals.record_goal_outcome(classroom.class_id, "lineage", second)
    db.session.rollback()


def test_INV_CORE_000__destroying_the_class_destroys_its_outcomes(client, app, classroom):
    from app.routes.admin import _destroy_class_scope_rows
    class_id, context = classroom.class_id, _teacher(classroom)
    lineage, _p = _goal(classroom, classroom.students[:2])
    _redeem(classroom, lineage)
    with FEATContext("FEAT-IDEN-007", idempotency_key="goal:destroy-class"):
        _destroy_class_scope_rows(class_id=class_id, canonical_context=context)
    db.session.commit()
    assert db.session.get(ClassEconomy, class_id) is None
    assert CollectiveGoalEvent.query.filter_by(class_id=class_id).count() == 0


# ---- real concurrency ------------------------------------------------------

def _race(app, *commands):
    """Run each command in its own thread and session; return 'ok' or the refusal."""
    db.session.commit()
    db.session.remove()
    barrier = Barrier(len(commands))

    def run(command):
        with app.app_context():
            try:
                barrier.wait(timeout=10)
                outcome = command()
                db.session.commit()
                return "refused" if getattr(outcome, "success", True) is False else "ok"
            except (ValueError, store_service.StoreServiceError):
                db.session.rollback()
                return "refused"
            finally:
                db.session.remove()

    with ThreadPoolExecutor(max_workers=len(commands)) as pool:
        return list(pool.map(run, commands))


def _commands(room, lineage):
    from app.feats.collective_goal_expiry_feat import expire_lapsed_collective_goal
    from app.feats.entitlement_lifecycle_feat import execute_goal_redemption
    class_id, teacher, policy = room.class_id, _teacher(room), _version(lineage).policy_uuid

    def buyer(student):
        context = CanonicalContext(user_id=student.user_id, class_id=class_id,
                                   seat_id=student.seat_id, actor_role="student")
        return lambda: execute_store_purchase(canonical_context=context, policy_uuid=policy, quantity=1)

    return dict(
        redeem=lambda: execute_goal_redemption(
            class_id=class_id, product_lineage_uuid=lineage, ctx=teacher, idempotency_key="race:redeem"),
        reverse=lambda: execute_goal_class_reversal(
            class_id=class_id, product_lineage_uuid=lineage, actor_seat_id=teacher.seat_id,
            correlation_id="race-reverse", idempotency_key="race:reverse"),
        expire=lambda: expire_lapsed_collective_goal(
            product=_version(lineage), class_id=class_id, actor_seat_id=teacher.seat_id,
            idempotency_key="race:expire"),
        buyer=buyer,
    )


@pytest.mark.parametrize("attempt", range(3))
def test_DOM_STORE_001__concurrent_redemption_and_reversal_have_one_winner(app, classroom, attempt):
    buyers = classroom.students[:2]
    lineage, _p = _goal(classroom, buyers)
    commands = _commands(classroom, lineage)
    results = _race(app, commands["redeem"], commands["reverse"])
    assert sorted(results) == ["ok", "refused"]
    won = "redeem" if results[0] == "ok" else "reverse"
    assert _outcomes(classroom, lineage) == RECORDED[won]
    assert _goal_events(classroom, lineage, ENDED[won]) == 2
    paid = Decimal("100.00") if REFUNDED[won] else Decimal("95.00")
    assert _balances(classroom, buyers) == [paid, paid]


@pytest.mark.parametrize("attempt", range(3))
def test_DOM_STORE_001__concurrent_final_contributions_take_only_one(app, classroom, attempt):
    first, *rivals = classroom.students[:3]
    lineage, _p = _goal(classroom, [first])
    for student in rivals:
        _fund(classroom, student)
    buyer = _commands(classroom, lineage)["buyer"]
    assert sorted(_race(app, *(buyer(s) for s in rivals))) == ["ok", "refused"]
    assert _goal_events(classroom, lineage, "GRANTED") == 2
    assert _outcomes(classroom, lineage) == ["MET"]


@pytest.mark.parametrize("attempt", range(3))
def test_DOM_STORE_001__a_final_contribution_racing_the_deadline_is_all_met_or_all_refunded(
    app, classroom, monkeypatch, attempt,
):
    early, late = classroom.students[:2]
    lineage, _p = _goal(classroom, [early])
    _fund(classroom, late)
    commands = _commands(classroom, lineage)
    # The buyer is accepted an instant before the deadline; the job starts an instant after.
    monkeypatch.setattr(collective_goals, "goal_has_lapsed", lambda product, now=None: now is None)
    results = _race(app, commands["buyer"](late), commands["expire"])
    monkeypatch.undo()
    if _outcomes(classroom, lineage) == ["MET"]:
        assert results[0] == "ok"
        assert _balances(classroom, [early, late]) == [Decimal("95.00")] * 2
    else:
        assert _outcomes(classroom, lineage) == ["EXPIRED"]
        assert _balances(classroom, [early, late]) == [Decimal("100.00")] * 2


@pytest.mark.parametrize("attempt", range(3))
@pytest.mark.parametrize("action", ["redeem", "reverse"])
def test_DOM_IDEN_002__unclaim_racing_a_class_decision_never_loses_a_settlement(
    app, classroom, action, attempt,
):
    from app.feats.identity_feat import unclaim_student_seat
    buyers = classroom.students[:2]
    lineage, _p = _goal(classroom, buyers)
    leaver, teacher = buyers[1], _teacher(classroom)
    generation = db.session.get(Seat, leaver.seat_id).claim_generation

    results = _race(app, _commands(classroom, lineage)[action], lambda: unclaim_student_seat(
        canonical_context=teacher, seat_id=leaver.seat_id, expected_generation=generation,
        first_name="Former", last_name="Holder", correlation_id="race", idempotency_key="race:unclaim"))

    assert results[1] == "ok"
    if results[0] == "refused":  # it saw the roster move under it and changed nothing
        assert _outcomes(classroom, lineage) == ["MET"]
        _decide(classroom, lineage, action)
    _reclaim(classroom, leaver)
    run_collective_goal_expiry_job()
    assert _outcomes(classroom, lineage) == RECORDED[action]
    assert _goal_events(classroom, lineage, ENDED[action]) == 2
    assert get_available_balance(leaver.seat_id, classroom.class_id, "checking") == (
        Decimal("100.00") if REFUNDED[action] else Decimal("95.00"))


def test_DOM_IDEN_002__an_unclaimed_students_old_request_does_not_block_the_class_refund(client, app, classroom):
    from app.feats.entitlement_lifecycle_feat import execute_use_item_request
    from app.services.redemption_query_service import get_pending_redemption_count
    leaver, stayer = classroom.students[:2]
    lineage, _p = _goal(classroom, [leaver, stayer])
    grant = EntitlementEvent.query.filter_by(target_seat_id=leaver.seat_id, event_type="GRANTED").one()
    execute_use_item_request(
        class_id=classroom.class_id, seat_id=leaver.seat_id, entitlement_id=grant.entitlement_id,
        action_payload={"action": "REQUEST"}, idempotency_key="goal:unclaimed-request")
    db.session.commit()
    _unclaim(client, leaver)
    _decide(classroom, lineage, "reverse")
    assert _balances(classroom, [stayer]) == [Decimal("100.00")]
    _reclaim(classroom, leaver)
    run_collective_goal_expiry_job()
    assert _balances(classroom, [leaver]) == [Decimal("100.00")]
    assert get_pending_redemption_count(classroom.class_id) == 0


@pytest.mark.parametrize("holdout_first", [True, False])
def test_DOM_STORE_001__bulk_deletion_judges_the_goal_by_the_class_it_leaves(
    client, app, classroom, holdout_first,
):
    """Removing the holdout first must not make the goal met on the way to an empty class."""
    by_seat = sorted(classroom.students, key=lambda s: s.seat_id)
    holdout, payer = (by_seat[0], by_seat[1]) if holdout_first else (by_seat[1], by_seat[0])
    lineage, _p = _goal(classroom, [payer], collective_goal_type="whole_class")
    for other in by_seat[2:]:
        _unclaim(client, other)
    response = class_request(client, classroom.class_id).post("/admin/students/bulk-delete", json=dict(
        student_ids=[holdout.seat_id, payer.seat_id], gate_phrase="DELETE STUDENTS",
        gate_countdown_seconds=30, gate_hold_seconds=10))
    assert response.status_code == 200, response.get_data(as_text=True)
    assert _outcomes(classroom, lineage) == []


def test_DOM_STORE_001__resolving_an_old_request_locks_the_seat_before_the_request(app, classroom):
    """Settling a goal takes seat then request; the opposite order here could deadlock with it."""
    from app.feats.entitlement_lifecycle_feat import execute_return_redemption, execute_use_item_request
    from app.models import PendingAction
    buyer = classroom.students[0]
    lineage, _p = _goal(classroom, [buyer])
    grant = EntitlementEvent.query.filter_by(target_seat_id=buyer.seat_id, event_type="GRANTED").one()
    execute_use_item_request(
        class_id=classroom.class_id, seat_id=buyer.seat_id, entitlement_id=grant.entitlement_id,
        action_payload={"action": "REQUEST"}, idempotency_key="goal:return-order")
    db.session.commit()
    locked = []

    def record(_conn, _cursor, statement, *_rest):
        if "FOR UPDATE" in statement:
            locked.append("request" if "FROM pending_actions" in statement else
                          "seat" if "FROM seats" in statement else "other")

    engine = db.engine
    sa.event.listen(engine, "before_cursor_execute", record)
    try:
        execute_return_redemption(
            entitlement=grant,
            pending_action=PendingAction.query.filter_by(entitlement_id=grant.entitlement_id).one(),
            ctx=_teacher(classroom), idempotency_key="goal:return")
    finally:
        sa.event.remove(engine, "before_cursor_execute", record)
    db.session.commit()
    assert "seat" in locked and locked.index("seat") < locked.index("request")


def _elsewhere(app, command):
    """Run a command to commit in its own session while this one keeps its state."""
    def run():
        with app.app_context():
            try:
                command()
                db.session.commit()
            finally:
                db.session.remove()
    with ThreadPoolExecutor(1) as pool:
        pool.submit(run).result(timeout=30)


@pytest.mark.parametrize("action", ["redeem", "reverse"])
def test_DOM_STORE_001__repricing_cannot_revive_a_goal_settled_meanwhile(app, classroom, action):
    lineage, _p = _goal(classroom, classroom.students[:2])
    settle = _commands(classroom, lineage)[action]
    current = store_service.get_current_version(classroom.class_id, lineage)
    definition = {f: getattr(current, f) for f in store_service._DEFINITION_FIELDS}
    definition["price"] = Decimal("9.00")

    _elsewhere(app, settle)

    with pytest.raises(store_service.StoreServiceError):
        with FEATContext("FEAT-SETTINGS-001", idempotency_key="goal:late-reprice"):
            store_service.supersede_product(
                current=current, definition=definition, actor_seat_id=classroom.teacher_seat_id)
    db.session.rollback()
    assert store_service.get_current_version(classroom.class_id, lineage) is None


@pytest.mark.parametrize("batch", [False, True])
def test_INV_LED_015__a_reversal_takes_every_seat_before_the_class(app, classroom, batch):
    """Its writes reference the teacher's seat, which a settlement locks first."""
    from app.feats.transaction_void_feat import execute_void_transaction, execute_void_transactions
    lineage, purchases = _goal(classroom, classroom.students[:1])
    transaction_id, teacher = purchases[0].id, classroom.teacher_seat_id
    class_id = classroom.class_id
    db.session.commit()
    db.session.remove()

    def reverse():
        with app.app_context():
            try:
                tx = db.session.get(Transaction, transaction_id)
                args = dict(actor_seat_id=teacher, correlation_id="lock-order", idempotency_key="lock:order")
                if batch:
                    execute_void_transactions([tx], **args)
                else:
                    execute_void_transaction(tx, **args)
                db.session.commit()
            finally:
                db.session.remove()

    waiting = sa.text("SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                      "AND wait_event_type = 'Lock'")
    with ThreadPoolExecutor(1) as pool, db.engine.connect() as settlement, db.engine.connect() as watcher:
        settlement.execute(sa.text("SELECT id FROM seats WHERE id = :s FOR UPDATE"), {"s": teacher})
        reversal = pool.submit(reverse)
        for _ in range(200):
            if watcher.execute(waiting).scalar():
                break
            watcher.rollback()
            watcher.execute(sa.text("SELECT pg_sleep(0.05)"))
        else:
            pytest.fail("the reversal never waited for the teacher's seat")
        try:
            settlement.execute(
                sa.text("SELECT 1 FROM classes WHERE class_id = :c FOR UPDATE NOWAIT"), {"c": class_id})
        finally:
            settlement.rollback()
        reversal.result(timeout=30)
    assert _goal_events(classroom, lineage, "REVOKED") == 1


@pytest.mark.parametrize("action", ["redeem", "reverse", "deadline"])
def test_DOM_STORE_001__a_historical_multi_unit_purchase_settles_once(client, app, classroom, action):
    """Before 2026-10-07 one purchase could buy several units under one charge."""
    buyers = classroom.students[:2]
    lineage, _p = _goal(classroom, buyers, collective_goal_target=3 if action == "deadline" else 2)
    grant = EntitlementEvent.query.filter_by(
        product_id=lineage, target_seat_id=buyers[0].seat_id, event_type="GRANTED").one()
    with FEATContext("FEAT-TEST-SETUP", idempotency_key="goal:second-unit"):
        # Written directly: every command now refuses to create this historical state.
        db.session.add(EntitlementEvent(
            entitlement_id="second-unit", event_type="GRANTED", **{c: getattr(grant, c) for c in (
                "class_id", "target_seat_id", "actor_seat_id", "product_id", "entitlement_type",
                "acquisition_type", "correlation_id", "payload")}))
    db.session.commit()

    _decide(classroom, lineage, action)

    assert _outcomes(classroom, lineage) == RECORDED[action]
    assert _goal_events(classroom, lineage, ENDED[action]) == 3
    paid = Decimal("100.00") if REFUNDED[action] else Decimal("95.00")
    assert _balances(classroom, buyers) == [paid, paid]


# ---- migration b4d9e2f7a1c6 ------------------------------------------------

MIGRATION = importlib.import_module("migrations.versions.b4d9e2f7a1c6_create_collective_goal_events")


def _migrate(monkeypatch, *before):
    """Rebuild the table from history inside one rolled-back transaction."""
    db.session.commit()
    with db.engine.connect() as conn:
        transaction = conn.begin()
        try:
            conn.execute(sa.text("DROP TABLE collective_goal_events"))
            for statement, params in before:
                conn.execute(sa.text(statement), params)
            monkeypatch.setattr(MIGRATION, "op", Operations(MigrationContext.configure(conn)))
            MIGRATION.upgrade()
            MIGRATION.upgrade()
            rows = conn.execute(sa.text(
                "SELECT product_lineage_uuid, event_type, correlation_id FROM collective_goal_events")).all()
            for statement in ("UPDATE collective_goal_events SET event_type='MET'",
                              "DELETE FROM collective_goal_events"):
                if rows:
                    with pytest.raises(sa.exc.DBAPIError, match="immutable"), conn.begin_nested():
                        conn.execute(sa.text(statement))
            if rows:
                with pytest.raises(RuntimeError, match="cannot be rederived"):
                    MIGRATION.downgrade()
            else:
                MIGRATION.downgrade()
                assert not MIGRATION.table_exists(MIGRATION.TABLE)
            return {(r.product_lineage_uuid, r.event_type) for r in rows}
        finally:
            transaction.rollback()


def test_SOP_DB_003__migration_records_each_provable_outcome(app, classroom, monkeypatch):
    a, b, c = classroom.students[:3]
    met, _p = _goal(classroom, [a, b])
    redeemed, _p = _goal(classroom, [a, b])
    expired, _p = _goal(classroom, [a])
    _redeem(classroom, redeemed)
    with _after_deadline(classroom):
        run_collective_goal_expiry_job()
    still_open, _p = _goal(classroom, [c])
    counts = (EntitlementEvent.query.count(), Transaction.query.count())

    assert _migrate(monkeypatch) == {
        (met, "MET"), (redeemed, "MET"), (redeemed, "REDEEMED"), (expired, "EXPIRED")}
    assert still_open not in {lineage for lineage, _event in _migrate(monkeypatch)}
    assert (EntitlementEvent.query.count(), Transaction.query.count()) == counts


def test_SOP_DB_003__migration_sees_when_a_goal_was_an_ordinary_item(app, classroom, monkeypatch):
    """Its first deadline passed while it was not a goal, and before anyone had contributed."""
    lineage, _p = _goal(classroom, [])
    _edit(classroom, lineage, **ORDINARY)
    with _after_deadline(classroom):
        _edit(classroom, lineage, **_goal_again(20))
        assert _try_buy(classroom, classroom.students[0], lineage).success
        assert _migrate(monkeypatch) == {(lineage, "MET")}


def test_SOP_DB_003__migration_withdraws_a_finished_goal_still_on_sale(app, classroom, monkeypatch):
    """Redeeming each student one by one, as before, never took the goal off the Store."""
    a, b = classroom.students[:2]
    redeemed, _p = _goal(classroom, [a, b])
    met, _p = _goal(classroom, [a, b])
    _redeem(classroom, redeemed)
    relist = ("UPDATE store_products SET availability_state = 'IN_USE', retired_at = NULL "
              "WHERE product_lineage_uuid = :l", {"l": redeemed})
    states = {}
    real = MIGRATION.downgrade

    def look_then_downgrade():
        states.update(MIGRATION.op.get_bind().execute(sa.text(
            "SELECT product_lineage_uuid, availability_state || (retired_at IS NOT NULL)::text "
            "FROM store_products")).all())
        real()

    monkeypatch.setattr(MIGRATION, "downgrade", look_then_downgrade)
    _migrate(monkeypatch, relist)
    assert states[redeemed] == "RETIREDtrue"
    assert states[met] == "IN_USEfalse"


def test_SOP_DB_003__migration_stops_before_any_change_on_an_ambiguous_goal(app, classroom, monkeypatch):
    lineage, _p = _goal(classroom, classroom.students[:2])
    partly = ("DELETE FROM entitlement_events WHERE event_type = 'CONSUMED' AND target_seat_id = :s",
              {"s": classroom.students[0].seat_id})
    _redeem(classroom, lineage)
    with pytest.raises(RuntimeError, match=f"1 collective goal.*{lineage}.*only part"):
        _migrate(monkeypatch, partly)
    assert _outcomes(classroom, lineage) == ["MET", "REDEEMED"], "the rehearsal rolled back"


def _grant(at, ended_by=None, ended_at=None, claimed=True, purchases=1, refunded=False, seat=None,
           claimed_at=1):
    return dict(seat_id=seat or f"seat-{at}", granted_at=at, ended_by=ended_by, ended_at=ended_at, claimed=claimed,
                claimed_at=claimed_at,
                purchases=purchases, refunded=refunded)


def _goal_version(target=2, kind="fixed", deadline=100, state="IN_USE", created=0, superseded=None):
    return dict(created_at=created, target=target, kind=kind, deadline=deadline, availability_state=state,
                superseded_at=superseded)


@pytest.mark.parametrize("versions, grants, claims, expected", [
    # whole class paid, then a student joined: the roster at the time is not provable
    ([_goal_version(None, "whole_class")], [_grant(5), _grant(6)], [1, 1, 9], "AMBIGUOUS"),
    # met, then one contribution was reversed on its own under the old rules
    ([_goal_version()], [_grant(5), _grant(6, "REVOKED", 7)], [1, 1], "AMBIGUOUS"),
    # reversed before the target was ever reached
    ([_goal_version()], [_grant(5, "REVOKED", 6), _grant(7)], [1, 1], "UNDECIDED"),
    # a contributor became unclaimed after completion
    ([_goal_version()], [_grant(5), _grant(6, claimed=False)], [1], "AMBIGUOUS"),
    # the target was raised after it had been reached
    ([_goal_version(1), _goal_version(5, created=6)], [_grant(5)], [1], "AMBIGUOUS"),
    # two paid while three were needed; the target became two after one had left
    ([_goal_version(3), _goal_version(2, created=8)], [_grant(5), _grant(6, "REVOKED", 7)], [1, 1], "UNDECIDED"),
    # the lower target was in force while both were still in
    ([_goal_version(3), _goal_version(2, created=7)], [_grant(5), _grant(6, "REVOKED", 8)], [1, 1], "AMBIGUOUS"),
    # money already returned while the contribution was kept
    ([_goal_version()], [_grant(5), _grant(6, refunded=True)], [1, 1], "AMBIGUOUS"),
    ([_goal_version()], [_grant(5), _grant(6, purchases=0)], [1, 1], "AMBIGUOUS"),
    # redeemed below target
    ([_goal_version(3)], [_grant(5, "CONSUMED", 8)], [1], "AMBIGUOUS"),
    # students could once redeem before the goal was met; lowering the target afterwards proves nothing
    ([_goal_version(3), _goal_version(2, created=9)],
     [_grant(5, "CONSUMED", 7), _grant(6, "CONSUMED", 8)], [1, 1], "AMBIGUOUS"),
    # redeemed after the deadline: judged by the terms and contributors before it
    ([_goal_version(3, deadline=10), _goal_version(2, deadline=10, created=12)],
     [_grant(5, "CONSUMED", 14), _grant(6, "CONSUMED", 15)], [1, 1], "AMBIGUOUS"),
    ([_goal_version(deadline=10)], [_grant(5, "CONSUMED", 14), _grant(6, "CONSUMED", 15)], [1, 1], "REDEEMED"),
    ([_goal_version()], [_grant(5, "CONSUMED", 7), _grant(6, "CONSUMED", 8)], [1, 1], "REDEEMED"),
    # the second contributor paid only after the first had already redeemed
    ([_goal_version()], [_grant(5, "CONSUMED", 6), _grant(7, "CONSUMED", 8)], [1, 1], "AMBIGUOUS"),
    # the class at the time is not on record
    ([_goal_version(None, "whole_class")], [_grant(5, "CONSUMED", 7), _grant(6, "CONSUMED", 8)],
     [1, 1], "AMBIGUOUS"),
    # an unresolved refund: one expired, one still held
    ([_goal_version(3, deadline=10)], [_grant(5, "EXPIRED", 11), _grant(6)], [1, 1], "AMBIGUOUS"),
    # past the deadline with money still in it: a deleted contributor would have left no trace
    ([_goal_version(3, deadline=10, state="RETIRED")], [_grant(5)], [1], "AMBIGUOUS"),
    ([_goal_version(3, deadline=10)], [_grant(5)], [1], "AMBIGUOUS"),
    ([_goal_version(3, deadline=10)], [_grant(5, "REVOKED", 7)], [1], "UNDECIDED"),
    # met, then withdrawn: whether the class got its reward is not recorded anywhere
    ([_goal_version(state="RETIRED")], [_grant(5), _grant(6)], [1, 1], "AMBIGUOUS"),
    # two units held by one student are one contributor: now, earlier, and when redeemed
    ([_goal_version()], [_grant(5, seat="a"), _grant(5, seat="a")], [1, 1], "UNDECIDED"),
    ([_goal_version()], [_grant(5, "REVOKED", 7, seat="a"), _grant(5, "REVOKED", 7, seat="a")],
     [1, 1], "UNDECIDED"),
    ([_goal_version()], [_grant(5, "CONSUMED", 8, seat="a"), _grant(5, "CONSUMED", 8, seat="a")],
     [1, 1], "AMBIGUOUS"),
    ([_goal_version()], [_grant(5, seat="a"), _grant(5, seat="a"), _grant(6, seat="b")], [1, 1], "MET"),
    # past the deadline, a fixed goal whose contributors all counted by then was met
    ([_goal_version(deadline=10)], [_grant(5), _grant(6)], [1, 1], "MET"),
    ([_goal_version(deadline=10), _goal_version(deadline=10, created=12)], [_grant(5), _grant(6)], [1, 1], "MET"),
    # the class may have shrunk after the deadline; the target was lowered, or a contributor returned, after it
    ([_goal_version(None, "whole_class", deadline=10)], [_grant(5), _grant(6)], [1, 1], "AMBIGUOUS"),
    ([_goal_version(3, deadline=10), _goal_version(2, deadline=10, created=12)], [_grant(5), _grant(6)],
     [1, 1], "AMBIGUOUS"),
    ([_goal_version(deadline=10)], [_grant(5), _grant(6, claimed_at=12)], [1, 12], "AMBIGUOUS"),
    # at the very instant of the deadline is too late, for the terms, a payment and a claim alike
    ([_goal_version(3, deadline=10), _goal_version(2, deadline=10, created=10)], [_grant(5), _grant(6)],
     [1, 1], "AMBIGUOUS"),
    ([_goal_version(deadline=10)], [_grant(5), _grant(10)], [1, 1], "AMBIGUOUS"),
    ([_goal_version(deadline=10)], [_grant(5), _grant(6, claimed_at=10)], [1, 10], "AMBIGUOUS"),
    # the deadline was extended after it had passed: the first one decided it, met, unmet or redeemed
    ([_goal_version(3, deadline=10), _goal_version(2, created=12)], [_grant(5), _grant(6)], [1, 1], "AMBIGUOUS"),
    ([_goal_version(3, deadline=10), _goal_version(3, created=12)], [_grant(5)], [1], "AMBIGUOUS"),
    ([_goal_version(3, deadline=10), _goal_version(2, created=12)],
     [_grant(5, "CONSUMED", 14), _grant(6, "CONSUMED", 15)], [1, 1], "AMBIGUOUS"),
    ([_goal_version(2, deadline=10), _goal_version(2, created=12)], [_grant(5), _grant(6)], [1, 1], "MET"),
    # extended in time, it is still open
    ([_goal_version(3, deadline=10), _goal_version(2, created=9)], [_grant(5), _grant(6)], [1, 1], "MET"),
    ([_goal_version(3, deadline=10), _goal_version(3, created=9)], [_grant(5)], [1], "UNDECIDED"),
    # an ordinary item when the old deadline passed: it decides only for money already in the goal
    ([_goal_version(deadline=10, superseded=8), _goal_version(created=12)], [_grant(15), _grant(16)], [1, 1], "MET"),
    ([_goal_version(3, deadline=10, superseded=8), _goal_version(2, created=12)], [_grant(5), _grant(16)],
     [1, 1], "AMBIGUOUS"),
    # that money counts if it was refunded only after the deadline, not if it had left before
    ([_goal_version(3, deadline=10, superseded=8), _goal_version(2, created=12)],
     [_grant(5, "REVOKED", 11), _grant(15), _grant(16)], [1, 1, 1], "AMBIGUOUS"),
    ([_goal_version(3, deadline=10, superseded=8), _goal_version(2, created=12)],
     [_grant(5, "REVOKED", 7), _grant(15), _grant(16)], [1, 1, 1], "MET"),
    # refunded, then put back on sale with a new deadline
    ([_goal_version(deadline=10), _goal_version(created=12)], [_grant(5, "EXPIRED", 11)], [1], "AMBIGUOUS"),
    ([], [_grant(5)], [1], "AMBIGUOUS"),
    ([_goal_version(None)], [_grant(5)], [1], "UNDECIDED"),
    ([_goal_version()], [], [1], "UNDECIDED"),
])
def test_SOP_DB_003__classification_guesses_nothing(versions, grants, claims, expected):
    assert MIGRATION._classify(versions, grants, claims, now=50)[0] == expected


def test_SOP_DB_003__reconciliation_reports_the_same_and_cannot_write(app, classroom):
    from scripts.reconcile_collective_goals import reconcile
    lineage, _p = _goal(classroom, classroom.students[:2])
    db.session.commit()
    with db.engine.connect() as conn:
        assert [row[1:3] for row in reconcile(conn)] == [(lineage, "MET")]
        with pytest.raises(sa.exc.DBAPIError, match="read-only"):
            conn.execute(sa.text("DELETE FROM pending_actions"))
        conn.rollback()
