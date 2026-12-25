"""Hall pass verification under row-level security (RLS plan section 3.5, Tim's §4).

The capability token is teacher-scoped, and so is the class dropdown. Student
matching and the hall pass lookup are class-scoped: they run inside the one class
the verifier picks, after the server checks that it belongs to the token's teacher.
The page enters no system scope and needs no hall-pass-specific policy.

Classes (canonical identities): teacher_alice owns chemistry_p1 and ap_csp_p3,
teacher_brian owns biology_block_a. Ava Chen is on all three rosters.
"""
from __future__ import annotations

from datetime import timedelta

import pytest

from app import rls
from app.extensions import db
from app.feats.base import FEATContext
from tests.dom.attendance.test_hall_pass_verify import (
    _current_utc,
    _issue_hall_pass,
    _mark_left,
    _seed_hall_pass_settings,
    _set_verify_token,
)
from tests.helpers.classroom_initializer import initialize
from tests.helpers import temporal
from datetime import datetime, timezone


@pytest.fixture(autouse=True)
def _class_midday():
    with temporal.pinned_clock(datetime(2026, 11, 4, 20, 0, tzinfo=timezone.utc)):
        yield


def _prepare(classroom, key):
    with rls.class_context(db.session, classroom.class_id):
        with FEATContext("FEAT-IDEN-001", idempotency_key=f"rls-hall-pass:settings:{key}"):
            _seed_hall_pass_settings(classroom)


@pytest.fixture
def rooms(client):
    chemistry = initialize("chemistry_p1", client.application)
    csp = initialize("ap_csp_p3", client.application)
    biology = initialize("biology_block_a", client.application)
    for key, room in (("chem", chemistry), ("csp", csp), ("bio", biology)):
        _prepare(room, key)
    with rls.class_context(db.session, chemistry.class_id):
        token = _set_verify_token(chemistry)
    # Each classroom's join code, read inside its own class (plain strings survive commits).
    codes = {}
    for key, room in (("chem", chemistry), ("csp", csp), ("bio", biology)):
        with rls.class_context(db.session, room.class_id):
            codes[key] = room.economy.join_code
    return {"chem": chemistry, "csp": csp, "bio": biology, "token": token, "codes": codes}


def _verify(client, token, join_code, first_name="Ava", last_name="Chen"):
    return client.post(f"/verify/hallpass/{token}",
                       data={"join_code": join_code, "first_name": first_name, "last_name": last_name})


def _ava(room):
    return next(i for i, s in enumerate(room.students)
                if (s.first_name, s.last_name) == ("Ava", "Chen"))


def test_existing_token_resolves_to_its_teacher_and_lists_only_that_teachers_classes(client, rooms):
    assert rooms["chem"].teacher_user.id == rooms["csp"].teacher_user.id
    html = client.get(f"/verify/hallpass/{rooms['token']}").data.decode()
    assert rooms["codes"]["chem"] in html
    assert rooms["codes"]["csp"] in html
    assert rooms["codes"]["bio"] not in html


def test_a_class_of_another_teacher_is_rejected(client, rooms):
    bio = rooms["bio"]
    with rls.class_context(db.session, bio.class_id):
        log = _issue_hall_pass(bio, student_index=_ava(bio), hall_pass_id="HP-RLS-BIO")
        _mark_left(bio, log, student_index=_ava(bio))
        db.session.commit()
    response = _verify(client, rooms["token"], rooms["codes"]["bio"])
    assert response.status_code == 200
    html = response.data.decode()
    assert "No hall pass record found" in html
    assert "Bathroom" not in html


def test_same_name_in_other_classes_matches_only_inside_the_chosen_class(client, rooms):
    csp = rooms["csp"]
    now = _current_utc()
    with rls.class_context(db.session, csp.class_id):
        log = _issue_hall_pass(csp, student_index=_ava(csp), hall_pass_id="HP-RLS-CSP",
                               issued_at=now - timedelta(minutes=10))
        _mark_left(csp, log, student_index=_ava(csp), at_time=now - timedelta(minutes=5))
        db.session.commit()

    # Ava Chen is also on chemistry_p1 (same teacher) and biology_block_a (another
    # teacher). Only the class picked on the form is searched, so this is a clean
    # match, not "ambiguous", and the chemistry form finds nothing.
    in_csp = _verify(client, rooms["token"], rooms["codes"]["csp"]).data.decode()
    assert "Bathroom" in in_csp
    assert "Unable to uniquely verify" not in in_csp

    in_chem = _verify(client, rooms["token"], rooms["codes"]["chem"]).data.decode()
    assert "No hall pass record found" in in_chem
    assert "Bathroom" not in in_chem


def test_the_page_enters_no_system_scope(client, rooms, monkeypatch):
    entered = []
    original = rls.system_scope

    def spy(session, operation):
        entered.append(operation)
        return original(session, operation)

    monkeypatch.setattr(rls, "system_scope", spy)
    client.get(f"/verify/hallpass/{rooms['token']}")
    _verify(client, rooms["token"], rooms["codes"]["chem"])
    assert entered == []


def test_existing_link_and_qr_code_keep_working(client, rooms):
    """The QR code encodes url_for('main.verify_hall_pass', token); RLS changes neither
    the token nor the route, so links and printed codes made before keep working."""
    from flask import url_for

    with client.application.test_request_context():
        link = url_for("main.verify_hall_pass", teacher_public_token=rooms["token"], _external=True)
    assert link.endswith(f"/verify/hallpass/{rooms['token']}")
    response = client.get(f"/verify/hallpass/{rooms['token']}")
    assert response.status_code == 200
    assert rooms["codes"]["chem"] in response.data.decode()
