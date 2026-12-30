"""Who may read the text recorded on a contract (DOM-JOB-001 §X.4, §XI; INV-JOB-008)."""

from __future__ import annotations

import re
from dataclasses import replace
from pathlib import Path

import pytest
from flask import session

from app.extensions import db
from app.feats.base import FEATContext
from app.feats.identity_feat import (
    activate_student_credentials,
    bind_authenticated_student_to_class,
    resolve_seat_claim,
)
from app.feats.job_contract_reads import teacher_contract_history
from app.models import Seat
from app.services.context_resolver import ContextForbidden
from app.services.jobs.contract_history import student_contract_history
from tests.dom.identity.helpers import prepared_credential_attempt
from tests.dom.jobs.conftest import OPENED
from tests.helpers import temporal
from tests.helpers.canonical_classroom import login_teacher
from tests.helpers.canonical_session import set_canonical_context, request_principal
from tests.helpers.class_request import class_request


def _unclaim(client, room, seat_id):
    login_teacher(client, room.room)
    seat = db.session.get(Seat, seat_id)
    response = class_request(client, room.class_id).post("/admin/student/unclaim", json=dict(
        seat_id=seat_id, claim_generation=seat.claim_generation,
        first_name="Fresh", last_name="Claim", confirmation="UNCLAIM"))
    assert response.status_code == 200, response.get_json()
    db.session.expire_all()


def _claim_as_someone_new(room, _user_id):
    claim = resolve_seat_claim(join_code=room.room.join_code, first_name="Fresh", last_name="Claim")
    return activate_student_credentials(
        **prepared_credential_attempt(seat_id=claim.seat_id, username="jobs-new-account"),
        seat_id=claim.seat_id, user_id=None, claim_generation=claim.claim_generation,
        username="jobs-new-account", pin="4826", passphrase="new-passphrase7",
        correlation_id="corr_jobs_claim", idempotency_key="jobs:claim")


def _claim_as_the_same_person(room, user_id):
    other_seat = Seat.query.filter(Seat.user_id == user_id).one()
    set_canonical_context(
        session, user_id=user_id, class_id=other_seat.class_id, seat_id=other_seat.id, role="student")
    return bind_authenticated_student_to_class(
        user_id=user_id, join_code=room.room.join_code, first_name="Fresh", last_name="Claim",
        correlation_id="corr_jobs_bind", idempotency_key="jobs:bind", principal=request_principal())


@pytest.mark.parametrize("claim", [_claim_as_someone_new, _claim_as_the_same_person])
def test_INV_JOB_008__a_new_claim_hides_earlier_text_from_the_student_only(client, open_room, claim):
    room, sibling = open_room(), open_room("ap_csp_p3")
    seat = room.seats[0]
    user_id = db.session.get(Seat, seat).user_id
    with FEATContext("FEAT-TEST-SETUP", idempotency_key="jobs:second-class"):
        # This person also sits in another class, so the account outlives the unclaim.
        db.session.get(Seat, sibling.seats[0]).user_id = user_id
    db.session.commit()
    contract = room.contract(room.posting(), seat, room.at(4, 9, 1))
    room.event(contract, 1, "SUBMITTED", room.at(4, 9, 5), text="Earlier work")
    room.event(contract, 2, "RETURNED", room.at(4, 9, 6), text="Earlier explanation")

    with temporal.pinned_clock(room.at(4, 9, 10)):
        assert [e.text for e in student_contract_history(room.context(seat), room.at(4, 9, 10))[contract.id]] == [
            "Earlier work", "Earlier explanation"]
        _unclaim(client, room, seat)
        assert student_contract_history(room.context(seat), room.at(4, 9, 10)) == {}
        assert teacher_contract_history(room.context(), contract.id, room.at(4, 9, 10)) is None
    with temporal.pinned_clock(room.at(4, 9, 20)):
        result = claim(room, user_id)
        assert result.success, result.error_message
        db.session.commit()
    room.event(contract, 3, "SUBMITTED", room.at(4, 9, 30), text="Later work")
    room.event(contract, 4, "ACCEPTED", room.at(4, 9, 31), amount_cents=1000)

    student = student_contract_history(room.context(seat), room.at(5))[contract.id]
    # The outcome and its amount stay visible; the notice is the same whoever claimed.
    assert [(e.event_type, e.text, e.text_withheld, e.amount_cents) for e in student] == [
        ("SUBMITTED", None, True, None), ("RETURNED", None, True, None),
        ("SUBMITTED", "Later work", False, None), ("ACCEPTED", None, False, 1000),
    ]
    teacher = teacher_contract_history(room.context(), contract.id, room.at(5))
    assert [(e.event_type, e.text, e.text_before_claim, e.amount_cents) for e in teacher] == [
        ("SUBMITTED", "Earlier work", True, None), ("RETURNED", "Earlier explanation", True, None),
        ("SUBMITTED", "Later work", False, None), ("ACCEPTED", None, False, 1000),
    ]


def test_text_from_the_instant_of_the_claim_belongs_to_the_claimant(open_room):
    room = open_room()
    contract = room.contract(room.posting(), room.seats[0], OPENED)
    claimed_at = db.session.get(Seat, room.seats[0]).claimed_at
    room.event(contract, 1, "SUBMITTED", temporal.shifted(claimed_at, seconds=-1), text="Before")
    room.event(contract, 2, "RETURNED", claimed_at, text="At the claim")
    history = student_contract_history(room.context(room.seats[0]), room.at(5))[contract.id]
    assert [e.text for e in history] == [None, "At the claim"]
    labels = [e.text_before_claim for e in teacher_contract_history(room.context(), contract.id, room.at(5))]
    assert labels == [True, False]


def test_a_claim_without_an_instant_shows_no_text(open_room):
    room = open_room()
    contract = room.contract(room.posting(), room.seats[0], OPENED)
    room.event(contract, 1, "SUBMITTED", room.at(5), text="Whose?")
    room._save(lambda: db.session.execute(db.text(
        "UPDATE seats SET claimed_at = NULL WHERE id = :seat"), {"seat": room.seats[0]}))
    (event,) = student_contract_history(room.context(room.seats[0]), room.at(6))[contract.id]
    assert (event.text, event.text_withheld) == (None, True)


def test_history_holds_what_was_recorded_by_the_instant(open_room):
    room = open_room()
    contract = room.contract(room.posting(), room.seats[0], OPENED)
    room.event(contract, 1, "SUBMITTED", room.at(5), text="Done.")
    earlier = temporal.shifted(room.at(5), seconds=-1)
    # A contract nothing has happened to is held, with an empty history.
    assert student_contract_history(room.context(room.seats[0]), earlier) == {contract.id: ()}
    assert teacher_contract_history(room.context(), contract.id, earlier) == ()
    assert len(student_contract_history(room.context(room.seats[0]), room.at(5))[contract.id]) == 1
    assert len(teacher_contract_history(room.context(), contract.id, room.at(5))) == 1


@pytest.mark.parametrize("other_key", ["ap_csp_p3", "biology_block_a"])
def test_a_student_reads_only_their_own_contracts_and_a_teacher_only_this_class(open_room, other_key):
    room, other = open_room(), open_room(other_key)
    posting = room.posting()
    mine, theirs = (room.contract(posting, seat, OPENED) for seat in room.seats[:2])
    room.event(theirs, 1, "SUBMITTED", room.at(5), text="Not yours")
    assert student_contract_history(room.context(room.seats[0]), room.at(6)) == {mine.id: ()}
    assert student_contract_history(
        replace(room.context(room.seats[1]), class_id=other.class_id), room.at(6)) == {}
    assert teacher_contract_history(other.context(), theirs.id, room.at(6)) is None


def test_printing_an_event_does_not_print_its_text(open_room):
    room = open_room()
    contract = room.contract(room.posting(), room.seats[0], OPENED)
    room.event(contract, 1, "SUBMITTED", room.at(5), text="Private words")
    assert "Private words" not in repr(student_contract_history(room.context(room.seats[0]), room.at(6)))
    assert "Private words" not in repr(teacher_contract_history(room.context(), contract.id, room.at(6)))


@pytest.mark.parametrize("who", ["the student who holds it", "another student", "another teacher", "a relabelled student"])
def test_INV_CORE_001__only_the_teacher_who_owns_the_class_reads_the_full_history(open_room, who):
    room, other = open_room(), open_room("biology_block_a")
    contract = room.contract(room.posting(), room.seats[0], OPENED)
    room.event(contract, 1, "SUBMITTED", room.at(5), text="Someone's words")
    teacher = room.context()
    assert other.context().user_id != teacher.user_id
    reader = {
        "the student who holds it": room.context(room.seats[0]),
        "another student": room.context(room.seats[1]),
        "another teacher": replace(teacher, user_id=other.context().user_id),
        "a relabelled student": replace(room.context(room.seats[1]), actor_role="teacher"),
    }[who]
    with pytest.raises(ContextForbidden):
        teacher_contract_history(reader, contract.id, room.at(6))


def _reaches_the_unchecked_read(source: str) -> bool:
    return re.search(r"\bfull_contract_history\b", source) is not None


def test_only_the_ownership_checked_read_reaches_the_full_history():
    app = Path(__file__).parents[3] / "app"
    sources = list(app.rglob("*.py"))
    assert len(sources) > 100
    assert {str(p.relative_to(app)) for p in sources if _reaches_the_unchecked_read(p.read_text())} == {
        "services/jobs/contract_history.py", "feats/job_contract_reads.py"}


@pytest.mark.parametrize("source", [
    "from app.services.jobs.contract_history import student_contract_history, full_contract_history as history",
    "contract_history.full_contract_history(ctx, 1, at)",
])
def test_mutation_proof_the_guard_reports_another_caller(source):
    assert _reaches_the_unchecked_read(source)
    assert not _reaches_the_unchecked_read(source.replace("full_", "teacher_"))
