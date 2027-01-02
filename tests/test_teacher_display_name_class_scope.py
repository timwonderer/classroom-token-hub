"""A teacher's display name is class-scoped (INV-ARC-019, DOM-IDEN-001).

It lives on the ``IdentityProfile`` of the teacher's ``Seat`` in one class, so
it is only meaningful inside that class's context. With no class context the
admin layout shows nothing personal: no name from another class, and no
``user_<id>`` placeholder.
"""

from __future__ import annotations

from app import db
from app.models import ClassEconomy, User
from tests.dom.identity.helpers import admin_delete_class, valid_destruction_gate
from tests.helpers.classroom_initializer import initialize, initialize_as_teacher
from tests.helpers.destruction import manual_proof
from tests.helpers.class_request import class_request
from tests.helpers.class_request import public_class_id

CLASSLESS_ADMIN_LAYOUT_PAGE = "/admin/passkey/settings"


def _set_teacher_name(client, first_name: str, last_name: str) -> None:
    response = client.post(
        "/admin/customizations", data={"first_name": first_name, "last_name": last_name}
    )
    assert response.status_code == 302, response.get_data(as_text=True)


def _delete_active_class(client, class_id: str) -> None:
    class_row = db.session.get(ClassEconomy, class_id)
    label = (class_row.display_name or "").strip() or class_row.join_code
    response = admin_delete_class(
        class_request(client, class_id), **manual_proof(client, "class"),
        **valid_destruction_gate(f"DELETE {label}".upper()),
    )
    assert response.status_code == 200, response.get_data(as_text=True)


def test_teacher_with_no_class_context_sees_nothing_personal(client, app, caplog):
    """Deleting the active class of two leaves the teacher with no class
    context; the admin layout then names nobody."""
    initialize("ap_csp_p3", app)
    classroom = initialize_as_teacher("chemistry_p1", client, app)
    user_id = classroom.teacher_user.id
    _set_teacher_name(class_request(client, classroom.class_id), "Ms.", "Rivera")

    _delete_active_class(client, classroom.class_id)
    db.session.expire_all()
    user = db.session.get(User, user_id)
    assert user.last_active_class_id is None and user.last_active_seat_id is None

    response = client.get(CLASSLESS_ADMIN_LAYOUT_PAGE)
    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert "sidebar-scope-name" not in body
    assert f"user_{user_id}" not in body.lower()
    assert "RIVERA" not in body.upper()
    # Before the fix this page was only nameless by accident: the layout looked
    # the name up by user, then lost it to a swallowed resolver error.
    assert "Could not load admin layout view" not in caplog.text


def test_no_user_keyed_teacher_name_lookup_exists():
    """Nothing resolves a teacher's name from the user alone."""
    import app.utils.display_name_session as module

    assert not hasattr(module, "get_admin_display_name_cache")


def test_teacher_name_follows_the_class_in_context(client, app):
    """Each class shows its own seat's name, never the other class's."""
    other = initialize("ap_csp_p3", app)
    classroom = initialize_as_teacher("chemistry_p1", client, app)
    _set_teacher_name(class_request(client, classroom.class_id), "Ms.", "Rivera")

    assert "MS. RIVERA" in client.get("/admin/").get_data(as_text=True)

    response = client.post("/admin/select-class-context", data={"class_public_id": public_class_id(other.class_id)})
    assert response.status_code == 302, response.get_data(as_text=True)
    body = client.get("/admin/").get_data(as_text=True)
    assert "RIVERA" not in body.upper()
    assert classroom.class_id != other.class_id
