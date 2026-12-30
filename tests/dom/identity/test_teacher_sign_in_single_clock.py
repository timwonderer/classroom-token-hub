"""Teacher sign-in judges the authenticator code on one clock, the resolver's (SPEC-TIME-001)."""

from tests.helpers import temporal
from tests.helpers.canonical_classroom import login_teacher
from tests.helpers.classroom_initializer import initialize


def test_SPEC_TIME_001__teacher_signs_in_with_the_code_for_the_resolvers_instant(app):
    classroom = initialize("chemistry_p1", app)
    browser = app.test_client()

    # Ten days on, the session from provisioning has ended and the wall clock's code is long stale.
    with temporal.pinned_clock(temporal.calendar_days_later(temporal.now(), 10, class_id=classroom.class_id)):
        login_teacher(browser, classroom)
        assert browser.get("/admin/", follow_redirects=True).request.path != "/admin/login"
