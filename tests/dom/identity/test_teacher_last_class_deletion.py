"""Deleting a teacher's final class destroys the teacher principal with it.

DOM-IDEN-005 §V.6 and §VI: class teardown destroys the class's seats, including
the administrative one, and a ``users`` row holding no seat anywhere is an
invariant violation — "No constitutional exceptions exist for teacher
identities." So removing the final administrative seat removes the principal.

Before this fix ``/admin/join-code/delete`` ran FEAT-CLASS-001 unconditionally
and the confirmation surface asserted the account survives "even if this is the
only class you own", which left a seatless teacher ``users`` row behind.
"""

from __future__ import annotations

from app import db
from app.models import ClassEconomy, Seat, User
from tests.helpers.destruction import manual_proof
from tests.dom.identity.helpers import admin_delete_class, valid_destruction_gate
from tests.helpers.classroom_initializer import initialize, initialize_as_teacher
from tests.helpers.class_request import class_request


def _class_delete_phrase(class_id: str) -> str:
    class_row = db.session.get(ClassEconomy, class_id)
    label = (class_row.display_name or "").strip() or class_row.join_code
    return f"DELETE {label}".upper()


def test_deleting_the_only_class_destroys_the_teacher_principal(client, app):
    """The last administrative seat takes the principal with it."""
    classroom = initialize_as_teacher("chemistry_p1", client, app)
    teacher_user_id = classroom.teacher_user.id

    response = admin_delete_class(
        class_request(client, classroom.class_id), **manual_proof(client, "class"), **valid_destruction_gate(_class_delete_phrase(classroom.class_id))
    )
    assert response.status_code == 200, response.get_data(as_text=True)
    assert response.get_json().get("account_deleted") is True

    db.session.expire_all()
    assert db.session.get(ClassEconomy, classroom.class_id) is None
    assert db.session.get(User, teacher_user_id) is None
    assert Seat.query.filter_by(user_id=teacher_user_id).count() == 0


def test_deleting_one_of_several_classes_preserves_the_teacher_principal(client, app):
    """A teacher still seated in another class keeps their account."""
    surviving = initialize("ap_csp_p3", app)
    classroom = initialize_as_teacher("chemistry_p1", client, app)
    teacher_user_id = classroom.teacher_user.id
    assert surviving.teacher_user.id == teacher_user_id

    response = admin_delete_class(
        class_request(client, classroom.class_id), **manual_proof(client, "class"), **valid_destruction_gate(_class_delete_phrase(classroom.class_id))
    )
    assert response.status_code == 200, response.get_data(as_text=True)
    assert response.get_json().get("account_deleted") is None

    db.session.expire_all()
    assert db.session.get(ClassEconomy, classroom.class_id) is None
    assert db.session.get(User, teacher_user_id) is not None
    assert Seat.query.filter_by(
        user_id=teacher_user_id, class_id=surviving.class_id
    ).count() == 1


def test_final_class_delete_surface_warns_the_account_goes_too(client, app):
    """The confirmation page must not promise a survival it cannot deliver."""
    initialize_as_teacher("chemistry_p1", client, app)

    body = client.get("/admin/class-delete").get_data(as_text=True)
    assert "your teacher account is not deleted by this" not in body.lower()
    assert "only class" in body.lower()


def test_non_final_class_delete_surface_says_the_account_survives(client, app):
    """With another class in hand the original assurance is the true one."""
    initialize("ap_csp_p3", app)
    initialize_as_teacher("chemistry_p1", client, app)

    body = client.get("/admin/class-delete").get_data(as_text=True)
    assert "Your teacher account is not deleted by this." in body


def test_the_class_delete_page_posts_to_a_url_that_accepts_its_post(client, app):
    """Follow the URL the page renders, not one the test hardcodes.

    2026-10-20: the endpoint also carried a DELETE-only rule `/admin/join-code`,
    registered first, so `url_for` built that one. The page POSTed there and got
    405, and Delete Class did nothing. Every other test POSTed to the literal
    `/admin/join-code/delete` and so never saw it.
    """
    import re

    surviving = initialize("ap_csp_p3", app)
    classroom = initialize_as_teacher("chemistry_p1", client, app)
    assert surviving.teacher_user.id == classroom.teacher_user.id

    body = client.get("/admin/class-delete").get_data(as_text=True)
    target = re.search(r"[Ff]etch\('([^']+)'", body).group(1)

    response = class_request(client, classroom.class_id).post(target, json={**manual_proof(client, "class"),
                                         **valid_destruction_gate(_class_delete_phrase(classroom.class_id))})

    assert response.status_code == 200, (target, response.status_code)
    db.session.expire_all()
    assert db.session.get(ClassEconomy, classroom.class_id) is None
