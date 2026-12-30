"""Teacher display-name resolution outside class context (audit S10).

Before this change: ``set_admin_display_name_cache`` wrote the teacher's
decrypted name into the Flask session, and ``get_admin_display_name_cache``
read it back from there. The session is a signed-but-unencrypted cookie, so
that name sat in plaintext at rest on the user's own browser -- in conflict
with INV-CORE-000 section 2 and INV-ARC-018 section VII.1. Tim's ruling
(2026-10-12): resolve it fresh from the database on every call instead.
"""

from __future__ import annotations

from flask import session

from app.models import IdentityProfile
from app.utils.display_name_session import (
    ADMIN_DISPLAY_NAME_ID_KEY,
    ADMIN_DISPLAY_NAME_KEY,
    clear_admin_display_name_cache,
    get_admin_display_name_cache,
    set_admin_display_name_cache,
)
from tests.helpers.classroom_initializer import initialize_as_teacher


def _recorded_name(classroom) -> str:
    """The name the teacher gave at signup, read from their profile inside the class."""
    profile = IdentityProfile.query.filter_by(
        seat_id=classroom.teacher_seat_id, class_id=classroom.class_id).one()
    return f"{profile.first_name} {profile.last_name}"


def test_admin_display_name_resolves_from_the_database_without_priming(app, client):
    """No prior ``set_admin_display_name_cache`` call is needed: the name
    comes straight from the profile on the teacher's last active seat, which
    signup always records. (The ``user_<id>`` placeholder for a teacher with
    no profile is not reachable through signup, so it is not arranged here.)
    """
    classroom = initialize_as_teacher("chemistry_p1", client, app)

    with app.test_request_context():
        name = get_admin_display_name_cache(user_id=classroom.teacher_user.id)

    assert name == _recorded_name(classroom) == "Alice Teacher"


def test_set_admin_display_name_cache_does_not_touch_the_session(app, client):
    with app.test_request_context():
        assert ADMIN_DISPLAY_NAME_KEY not in session
        set_admin_display_name_cache(user_id=1, display_name="Someone Decrypted")
        assert ADMIN_DISPLAY_NAME_KEY not in session
        assert ADMIN_DISPLAY_NAME_ID_KEY not in session


def test_set_admin_display_name_cache_purges_a_legacy_session_cookie(app, client):
    """A login that still carries a pre-fix cookie must not re-send that
    stale plaintext name forward in its own response, rather than leaving it
    to whatever later request happens to call the getter.
    """
    with app.test_request_context():
        session[ADMIN_DISPLAY_NAME_ID_KEY] = 1
        session[ADMIN_DISPLAY_NAME_KEY] = "Stale Plaintext Name"

        set_admin_display_name_cache(user_id=1, display_name="Someone Decrypted")

        assert ADMIN_DISPLAY_NAME_KEY not in session
        assert ADMIN_DISPLAY_NAME_ID_KEY not in session


def test_get_admin_display_name_cache_purges_a_legacy_session_cookie(app, client):
    """A browser that still carries a pre-fix cookie gets it scrubbed on the
    very next read, rather than it sitting there indefinitely.
    """
    classroom = initialize_as_teacher("chemistry_p1", client, app)

    with app.test_request_context():
        session[ADMIN_DISPLAY_NAME_ID_KEY] = classroom.teacher_user.id
        session[ADMIN_DISPLAY_NAME_KEY] = "Stale Plaintext Name"

        name = get_admin_display_name_cache(user_id=classroom.teacher_user.id)

        assert name == _recorded_name(classroom)
        assert ADMIN_DISPLAY_NAME_KEY not in session
        assert ADMIN_DISPLAY_NAME_ID_KEY not in session


def test_clear_admin_display_name_cache_purges_a_legacy_session_cookie(app, client):
    with app.test_request_context():
        session[ADMIN_DISPLAY_NAME_ID_KEY] = 1
        session[ADMIN_DISPLAY_NAME_KEY] = "Stale Plaintext Name"

        clear_admin_display_name_cache()

        assert ADMIN_DISPLAY_NAME_KEY not in session
        assert ADMIN_DISPLAY_NAME_ID_KEY not in session


def test_admin_dashboard_never_carries_the_teacher_name_in_the_cookie(app, client):
    """End-to-end: after a real teacher session is established, the signed
    session cookie itself never holds the decrypted name.
    """
    initialize_as_teacher("chemistry_p1", client, app)

    response = client.get("/admin/")
    assert response.status_code == 200

    with client.session_transaction() as sess:
        assert ADMIN_DISPLAY_NAME_KEY not in sess
        assert ADMIN_DISPLAY_NAME_ID_KEY not in sess
