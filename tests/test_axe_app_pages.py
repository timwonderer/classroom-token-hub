"""Real WCAG 2.1 A/AA audit of live application pages via axe-core + Playwright.

``test_accessibility.py`` checks a hand-rolled subset of INV-ARC-020's
requirements (labels, alt text, unique IDs, one h1) against server-rendered
HTML with BeautifulSoup -- it cannot see computed CSS, so it has nothing to
say about color contrast, focus visibility, or ARIA validity against actual
roles. ``test_axe_compliance.py`` runs the real axe-core engine, but only
against the 4 static marketing pages in github-pages/, not the application
itself.

This file runs the same axe-core engine against real, authenticated,
server-rendered application pages, provisioned fresh per run via the
hermetic ``app``/``client`` fixtures (SPEC-TEST-001). The shared
browser/session machinery lives in ``tests/helpers/axe_wcag.py`` -- also used
by ``tests/simulated/`` for pages that need a real pre-existing domain row
(a claim, an issue, a recovery-flow row) rather than one built fresh here.

Page coverage is organized into the groups a full audit of every real page
template (`docs/ops/audits/` mapping, 2026-09-23) sorted them into. This file
covers Groups A, B, C, E, F, G, H, K -- the pages reachable with no more than
a freshly-provisioned classroom (Group B needs `enable_class_feature` too).
Groups D/I/J/L (a real claim/issue/policy/recovery-code row, and a few dead
templates) are covered from the persistent simulated-world database instead
-- see tests/simulated/.
"""

from __future__ import annotations

import pytest

from app.feats.base import FEATContext
from app.models import Issue, IssueCategory
from app.utils.opaque_refs import make_opaque_ref
from tests.helpers.axe_wcag import (
    assert_no_violations,
    authenticated_page,
    axe_violations,
    skip_or_fail_without_browser,
    sync_playwright,
    sysadmin_session,
    teacher_session as _build_teacher_session,
    student_session as _build_student_session,
    wcag_live_server,  # noqa: F401 -- fixture, used via pytest injection
)
from tests.helpers.class_domain import enable_class_feature
from tests.helpers.canonical_classroom import login_teacher
from tests.helpers.classroom_initializer import initialize_as_student, initialize_as_teacher
from tests.helpers.support_domain import initialize_support_student, seed_support_issue_categories
from tests.helpers.store_products import publish_store_product
from tests.helpers.browser import launch_chromium


@pytest.mark.skipif(sync_playwright is None, reason="Playwright Python package is unavailable")
def test_no_axe_violations_across_pages_needing_no_domain_setup(app, client, wcag_live_server):
    """WCAG 2.1 A/AA audit of every page reachable with no more than a
    freshly-provisioned classroom -- Groups A, E, F, G, H, K of the template
    mapping. Runs every page under one browser/session per role rather than
    one test per page (each page needs a real browser+server round trip);
    collects every violation before asserting, so one broken page doesn't
    hide the rest.
    """
    classroom = initialize_as_teacher("chemistry_p1", client, app)
    teacher_session = _build_teacher_session(
        client, user_id=classroom.teacher_user.id, class_id=classroom.class_id,
        seat_id=classroom.teacher_seat.id,
    )

    # Group G: mint a real hall-pass verification token while the test
    # client's own session is still the teacher's (the route is
    # admin_required) -- must happen before any later *_session() call
    # overwrites that same client's session cookie for a different role.
    rotate = client.post("/api/hall-pass/verify-token/rotate")
    assert rotate.status_code == 200, rotate.data
    hall_pass_token = rotate.get_json()["token"]

    student_classroom, student = initialize_as_student("ap_csp_p3", client, app)
    student_session = _build_student_session(
        client, user_id=student.user.id, class_id=student_classroom.class_id,
        seat_id=student.seat.id,
    )

    admin_session = sysadmin_session("axe_sweep_sysadmin")

    # (url, session_dict) -- None means genuinely unauthenticated.
    pages: list[tuple[str, dict | None]] = [
        # Group A -- teacher, no extra setup
        ("/admin/account-delete", teacher_session),
        ("/admin/interpretation/", teacher_session),
        ("/admin/class-delete", teacher_session),
        ("/admin/customizations", teacher_session),
        ("/admin/", teacher_session),
        ("/admin/economic-engine", teacher_session),
        ("/admin/feature-settings", teacher_session),
        ("/admin/issues", teacher_session),
        ("/admin/passkey/settings", teacher_session),
        ("/admin/payroll", teacher_session),
        ("/admin/payroll-history", teacher_session),
        ("/admin/select-class-context", teacher_session),
        ("/admin/setup-recovery", teacher_session),
        ("/admin/students", teacher_session),
        ("/admin/help-support", teacher_session),
        ("/admin/banking", teacher_session),
        ("/admin/attendance-log", teacher_session),
        ("/admin/announcements", teacher_session),
        ("/admin/announcements/create", teacher_session),
        ("/admin/create-class", teacher_session),
        # Group C -- feature-disabled fallback, reached with zero extra setup
        ("/admin/store", teacher_session),
        # Group E -- student, no extra setup
        ("/student/dashboard", student_session),
        ("/student/payroll", student_session),
        ("/student/transfer", student_session),
        ("/student/add-class", student_session),
        ("/student/select-class-context", student_session),
        ("/student/setup-complete", student_session),
        # Signed in, so this renders the "sign out first" refusal (DOM-IDEN-005 §VII).
        ("/student/claim-account", student_session),
        ("/student/help-support", student_session),
        ("/student/help-support/submit-issue", student_session),
        # Group F -- public, no auth, no setup
        ("/admin/signup", None),
        ("/admin/login", None),
        ("/admin/recover", None),
        ("/admin/resume-credentials", None),
        ("/student/login", None),
        ("/student/claim-account", None),
        ("/sysadmin/login", None),
        ("/docs/", None),
        ("/docs/search", None),
        ("/docs/user-guides/teacher_manual", None),
        # A guide with a table of contents and related articles
        ("/docs/user-guides/features/teacher/classroom/class-setup", None),
        ("/offline", None),
        ("/recovery/lookup", None),
        # Group G -- public, needs a real minted token
        (f"/verify/hallpass/{hall_pass_token}", None),
        # Group H -- sysadmin, no extra setup
        ("/sysadmin/dashboard", admin_session),
        ("/sysadmin/support", admin_session),
        ("/sysadmin/passkey/settings", admin_session),
    ]

    with sync_playwright() as playwright:
        try:
            browser = launch_chromium(playwright)
        except Exception as exc:  # pragma: no cover - browser installation varies
            skip_or_fail_without_browser(exc)

        with browser:
            failures: dict[str, list] = {}
            for path, session_dict in pages:
                page = authenticated_page(browser, wcag_live_server, session_dict)
                violations = axe_violations(page, f"{wcag_live_server}{path}")
                if violations:
                    failures[path] = violations
                page.context.close()

            assert_no_violations(failures)


@pytest.mark.skipif(sync_playwright is None, reason="Playwright Python package is unavailable")
def test_no_axe_violations_across_feature_gated_pages(app, client, wcag_live_server):
    """WCAG 2.1 A/AA audit of Group B: pages gated behind a class feature
    that starts OFF by default (hall_pass, insurance, rent, store), plus the
    two admin_edit_* pages that also need a real domain row to reach 200.
    """
    classroom = initialize_as_teacher("chemistry_p1", client, app)
    for feature in ("hall_pass", "insurance", "rent", "store"):
        enable_class_feature(class_id=classroom.class_id, feature=feature)

    with FEATContext(
        "FEAT-SETTINGS-001",
        idempotency_key=f"axe-sweep:store-item:{classroom.class_id}",
    ):
        product = publish_store_product(
            class_id=classroom.class_id,
            entitlement_type="IMMEDIATE_USE",
            name="Axe Sweep Test Item",
            description="Fixture product for the accessibility sweep.",
            price="5.00",
        )

    teacher_session = _build_teacher_session(
        client, user_id=classroom.teacher_user.id, class_id=classroom.class_id,
        seat_id=classroom.teacher_seat.id,
    )

    pages: list[tuple[str, dict | None]] = [
        ("/admin/hall-pass", teacher_session),
        ("/admin/insurance", teacher_session),
        ("/admin/rent-settings", teacher_session),
        ("/admin/store", teacher_session),
        ("/admin/insurance/new", teacher_session),
        (f"/admin/store/edit/{product.product_lineage_uuid}", teacher_session),
    ]

    with sync_playwright() as playwright:
        try:
            browser = launch_chromium(playwright)
        except Exception as exc:  # pragma: no cover - browser installation varies
            skip_or_fail_without_browser(exc)

        with browser:
            failures: dict[str, list] = {}
            for path, session_dict in pages:
                page = authenticated_page(browser, wcag_live_server, session_dict)
                violations = axe_violations(page, f"{wcag_live_server}{path}")
                if violations:
                    failures[path] = violations
                page.context.close()

            assert_no_violations(failures)


@pytest.mark.skipif(sync_playwright is None, reason="Playwright Python package is unavailable")
def test_no_axe_violations_on_sysadmin_pages_with_tickets(app, client, wcag_live_server):
    """WCAG 2.1 A/AA audit of the sysadmin support pages with real rows.

    The empty-state sweep above renders `/sysadmin/support` with no tickets, so
    the ticket chips, status badges, table rows and the ticket detail page are
    never in front of axe. This provisions a student ticket that the teacher
    escalates (sharing the class name, so every chip renders) and a teacher
    ticket, all through the production routes, then audits both tabs and the
    detail page. Detail view of a *teacher* ticket is not separately audited:
    it renders the same `sysadmin_view_issue.html`.
    """
    classroom, _student = initialize_support_student("chemistry_p1", client, app)
    seed_support_issue_categories()
    category = (
        IssueCategory.query.filter_by(category_type="general", is_active=True)
        .order_by(IssueCategory.id).first()
    )
    response = client.post(
        "/student/help-support/submit-issue",
        data={"category_id": category.id, "explanation": "Axe sweep student ticket.",
              "expected_outcome": "It works."},
    )
    assert response.status_code == 302, response.get_data(as_text=True)[:500]
    issue = Issue.query.filter_by(student_explanation="Axe sweep student ticket.").one()

    login_teacher(client, classroom)
    ref = make_opaque_ref("issue", issue.id)
    response = client.post(
        f"/admin/issues/{ref}/escalate",
        data={"escalation_reason": "Needs developer investigation", "share_class_name": "on"},
    )
    assert response.status_code == 302
    response = client.post("/admin/help-support", data={
        "issue_category": "bug", "title": "Axe sweep teacher ticket",
        "description": "Teacher-written report.",
    })
    assert response.status_code == 302

    admin_session = sysadmin_session("axe_sweep_sysadmin_tickets")
    pages = [
        "/sysadmin/support?tab=reports",
        "/sysadmin/support?tab=issues",
        f"/sysadmin/issues/{ref}",
    ]

    with sync_playwright() as playwright:
        try:
            browser = launch_chromium(playwright)
        except Exception as exc:  # pragma: no cover - browser installation varies
            skip_or_fail_without_browser(exc)

        with browser:
            failures: dict[str, list] = {}
            for path in pages:
                page = authenticated_page(browser, wcag_live_server, admin_session)
                violations = axe_violations(page, f"{wcag_live_server}{path}")
                # Guard against auditing an empty page: the rows must be there.
                html = page.content()
                if path.endswith("tab=reports"):
                    assert "Axe sweep teacher ticket" in html, "teacher ticket row missing"
                elif path.endswith("tab=issues"):
                    # Opaque refs are encrypted per call, so match the row, not the ref.
                    assert 'class="sysadmin-ticket"' in html, "escalated ticket row missing"
                else:
                    assert "Needs developer investigation" in html, "ticket detail missing"
                if violations:
                    failures[path] = violations
                page.context.close()

            assert_no_violations(failures)


@pytest.mark.skipif(sync_playwright is None, reason="Playwright Python package is unavailable")
def test_no_axe_violations_across_student_feature_gated_pages(app, client, wcag_live_server):
    """WCAG 2.1 A/AA audit of the student pages gated behind class features
    that start OFF (store, rent, insurance), as a student, empty states.
    Populated states are audited from tests/a11y_fixtures.
    """
    classroom, student = initialize_as_student("chemistry_p1", client, app)
    for feature in ("insurance", "rent", "store"):
        enable_class_feature(class_id=classroom.class_id, feature=feature)
    student_cookie = _build_student_session(
        client, user_id=student.user.id, class_id=classroom.class_id, seat_id=student.seat.id,
    )

    pages = ["/student/shop", "/student/rent", "/student/insurance"]

    with sync_playwright() as playwright:
        try:
            browser = launch_chromium(playwright)
        except Exception as exc:  # pragma: no cover - browser installation varies
            skip_or_fail_without_browser(exc)

        with browser:
            failures: dict[str, list] = {}
            for path in pages:
                page = authenticated_page(browser, wcag_live_server, student_cookie)
                violations = axe_violations(page, f"{wcag_live_server}{path}")
                if violations:
                    failures[path] = violations
                page.context.close()

            assert_no_violations(failures)


@pytest.mark.skipif(sync_playwright is None, reason="Playwright Python package is unavailable")
def test_no_axe_violations_on_the_attendance_log_with_an_over_limit_entry(app, client, wcag_live_server):
    """The over-the-daily-limit badge is drawn client-side from /api/attendance/history, so the
    no-data sweep above never renders it. Seed a day that ran past a one-hour limit, wait for the
    badge, check its total and limit are visible without hover, then audit the page
    (DOM-PROD-001 §XIII.10)."""
    from datetime import datetime, timedelta, timezone

    from app import db
    from app.feats.prod import record_attendance_session
    from app.models import AttendanceReasonCode, PayrollSettings
    from app.services.context_resolver import CanonicalContext
    from app.services.payroll.settings import append_payroll_setting, first_payroll_setting
    from tests.helpers import temporal
    from tests.helpers.classroom_initializer import initialize

    classroom = initialize("chemistry_p1", app)
    student = classroom.students[0]
    # A real past day: the live server reads attendance as of its own clock, not a pinned one.
    day = datetime.now(timezone.utc).date() - timedelta(days=2)

    def at(hour, minute=0):
        return temporal.class_wall_time(classroom.class_id, day, hour, minute)

    with temporal.pinned_clock(at(7)):
        current = first_payroll_setting(classroom.class_id)   # provisioned now, so later than `day`
        data = {f: getattr(current, f) for f in PayrollSettings.SETTING_FIELDS}
        data.update(max_time_per_day=1, max_time_per_day_unit="hours", pay_rate=0.25)
        with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"axe-over-limit:{classroom.class_id}"):
            append_payroll_setting(class_id=classroom.class_id, settings_data=data,
                                   effective_date=at(7), created_at=at(7))
    db.session.commit()

    ctx = CanonicalContext(user_id=student.user.id, class_id=classroom.class_id,
                           seat_id=student.seat.id, actor_role="student")
    for status, when, extra in (
        ("active", at(9), {}),
        ("inactive", at(10, 30), {"reason_code": AttendanceReasonCode.DONE_FOR_DAY}),
    ):
        with temporal.pinned_clock(when):
            record_attendance_session(ctx=ctx, status=status, mechanism="self",
                                      idempotency_key=f"axe-over-limit:{status}:{when.isoformat()}", **extra)
        db.session.commit()

    login_teacher(client, classroom)
    records = client.get("/api/attendance/history?page_size=100").get_json()["records"]
    assert any(r["over_daily_limit"] for r in records), "the seeded day did not produce an over-limit entry"

    teacher_session = _build_teacher_session(
        client, user_id=classroom.teacher_user.id, class_id=classroom.class_id,
        seat_id=classroom.teacher_seat.id,
    )

    def badge_drawn(page):
        page.wait_for_selector(".visually-hidden:has-text('Over the daily limit')", state="attached",
                               timeout=15000)
        # The total and the limit are visible text, not hover-only (INV-ARC-020 §V.4, §VII.E):
        # 09:00 to 10:30 against the one-hour limit.
        page.wait_for_selector(".badge:has-text('1h 30m / 1h limit')", state="visible", timeout=15000)

    with sync_playwright() as playwright:
        try:
            browser = launch_chromium(playwright)
        except Exception as exc:  # pragma: no cover - browser installation varies
            skip_or_fail_without_browser(exc)

        with browser:
            page = authenticated_page(browser, wcag_live_server, teacher_session)
            violations = axe_violations(page, f"{wcag_live_server}/admin/attendance-log", before_axe=badge_drawn)
            page.context.close()
            assert_no_violations({"/admin/attendance-log (over-limit entry)": violations} if violations else {})


@pytest.mark.skipif(sync_playwright is None, reason="Playwright Python package is unavailable")
@pytest.mark.parametrize("level", ["update", "reminder", "heads_up", "urgent"])
def test_no_axe_violations_on_login_pages_with_both_notices(app, wcag_live_server, tmp_path, monkeypatch, level):
    """Both login pages, with the maintenance notice and a general operational
    notice of each level posted (DOM-OPS-001 §In-Application Operational
    Notices): contrast of every level's header, heading order, unique IDs."""
    import json

    maintenance = tmp_path / "login_notice.json"
    maintenance.write_text(json.dumps({
        "message": "Down for maintenance Saturday 8-10 PM.", "expires_at": "2099-01-01T00:00:00Z",
    }))
    operational = tmp_path / "operational_notice.json"
    operational.write_text(json.dumps({
        "level": level, "title": "Gradebook sync paused",
        "description": "Grades entered today will appear tomorrow morning.",
        "expires_at": "2099-01-01T00:00:00Z", "posted_at": "2026-12-22T00:00:00Z",
    }))
    monkeypatch.setitem(app.config, "LOGIN_NOTICE_PATH", str(maintenance))
    monkeypatch.setitem(app.config, "OPERATIONAL_NOTICE_PATH", str(operational))

    with sync_playwright() as playwright:
        try:
            browser = launch_chromium(playwright)
        except Exception as exc:  # pragma: no cover - browser installation varies
            skip_or_fail_without_browser(exc)

        with browser:
            failures: dict[str, list] = {}
            for path in ("/student/login", "/admin/login"):
                page = authenticated_page(browser, wcag_live_server, None)
                page.goto(f"{wcag_live_server}{path}")
                assert page.locator("#operationalNotice").count() == 1, path
                violations = axe_violations(page, f"{wcag_live_server}{path}")
                if violations:
                    failures[path] = violations
                page.context.close()

            assert_no_violations(failures)
