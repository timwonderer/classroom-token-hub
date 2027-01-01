"""The teacher's decrypted name never sits in the session cookie (audit S10).

``set_admin_display_name_cache`` once wrote the teacher's decrypted name into
the Flask session, a signed-but-unencrypted cookie, in conflict with
INV-CORE-000 section 2 and INV-ARC-018 section VII.1 (Tim's ruling, 2026-10-12).
The name is now resolved only from the seat in the canonical class context;
see ``tests/test_teacher_display_name_class_scope.py``.
"""

from __future__ import annotations

from flask import session

from app.utils.display_name_session import (
    ADMIN_DISPLAY_NAME_ID_KEY,
    ADMIN_DISPLAY_NAME_KEY,
    clear_admin_display_name_cache,
    set_admin_display_name_cache,
)
from tests.helpers.classroom_initializer import initialize_as_teacher
from tests.helpers.canonical_session import signed_in_user_id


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


def test_INV_ARC_018__dashboard_scrubs_legacy_teacher_name_from_session(app, client):
    classroom = initialize_as_teacher("chemistry_p1", client, app)
    with client.session_transaction() as sess:
        sess[ADMIN_DISPLAY_NAME_KEY] = "Stale Plaintext Name"
        sess[ADMIN_DISPLAY_NAME_ID_KEY] = classroom.teacher_user_id

    response = client.get("/admin/")
    assert response.status_code == 200
    assert b"Stale Plaintext Name" not in response.data
    with client.session_transaction() as sess:
        assert ADMIN_DISPLAY_NAME_KEY not in sess
        assert ADMIN_DISPLAY_NAME_ID_KEY not in sess
        assert signed_in_user_id(sess) == classroom.teacher_user_id
