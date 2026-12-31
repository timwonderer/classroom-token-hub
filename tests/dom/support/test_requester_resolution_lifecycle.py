"""Requester publication and terminality through the production routes."""

import pytest

from app.extensions import db
from app.feats.support_lifecycle import latest_transition_id
from app.models import ClassEconomy, Issue, IssueStatusHistory, TicketCorrelationPack
from app.utils.opaque_refs import make_opaque_ref
from tests.helpers.destruction import manual_proof
from tests.dom.interpretation.helpers import create_sysadmin, login_sysadmin
from tests.helpers.canonical_classroom import login_student, login_teacher
from tests.helpers.support_domain import initialize_support_student, seed_support_issue_categories

from tests.dom.support.test_sysadmin_escalation_boundary import _student_submits, _teacher_submits
from tests.helpers.class_request import class_request
from tests.helpers.class_request import public_class_id


def _post(client, path, issue, page_class_id=None, **data):
    data.setdefault("transition_id", str(latest_transition_id(issue)))
    response = class_request(client, page_class_id or ClassEconomy.query.filter_by(class_public_id=issue.class_public_id).one().class_id).post(path, data=data)
    db.session.expire_all()
    return response


def _operator(app):
    operator = app.test_client()
    user = create_sysadmin(username="lifecycle_operator")
    login_sysadmin(operator, "lifecycle_operator", user.id)
    return operator


def test_direct_teacher_can_return_then_accept_only_the_current_proposal(client):
    classroom, _ = initialize_support_student("chemistry_p1", client, client.application)
    login_teacher(client, classroom)
    seed_support_issue_categories()
    issue = _teacher_submits(class_request(client, classroom.class_id), title="Direct ticket lifecycle")
    ref = make_opaque_ref("issue", issue.id)
    operator = _operator(client.application)
    resolve = f"/sysadmin/issues/{ref}/resolve"
    view = f"/admin/help-support/tickets/{ref}"
    decision = f"{view}/decision"

    first_work_id = str(latest_transition_id(issue))
    assert _post(operator, resolve, issue, resolution_note="First proposal").status_code == 302
    first_proposal = str(latest_transition_id(issue))
    detail = client.get(view).data
    assert b"First proposal" in detail
    assert b'id="adminContextualHelp"' in detail
    assert b"awaiting your review" in client.get(view).data
    assert _post(client, decision, issue, decision="return", justification=" ").status_code == 400
    assert _post(client, decision, issue, decision="return", justification="Investigate again").status_code == 302
    assert issue.developer_requester_resolution is None
    assert b"First proposal" not in client.get(view).data
    assert b"Investigate again" in client.get(f"{view}/review").data
    assert issue.escalated_at is None
    assert b"Direct ticket lifecycle" in operator.get("/sysadmin/support").data
    assert _post(operator, resolve, issue, resolution_note="Stale proposal", transition_id=first_work_id).status_code == 409

    assert _post(operator, resolve, issue, resolution_note="<script>second proposal</script>").status_code == 302
    assert _post(client, decision, issue, decision="close", transition_id=first_proposal).status_code == 409
    assert _post(client, decision, issue, decision="close").status_code == 302
    assert issue.status == Issue.STATUS_CLOSED
    assert issue.closed_by_type == "teacher" and issue.closed_at
    body = client.get(view).data
    assert b"&lt;script&gt;second proposal&lt;/script&gt;" in body
    assert b"Investigate again" not in body
    assert _post(client, decision, issue, decision="return", justification="Reopen").status_code == 409
    assert _post(operator, resolve, issue, resolution_note="Override").status_code == 404
    assert b"Record Technical Resolution" not in operator.get(f"/sysadmin/issues/{ref}").data
    assert b"Direct ticket lifecycle" not in operator.get("/sysadmin/support").data
    assert b"Direct ticket lifecycle" in operator.get("/sysadmin/support?status=closed").data


@pytest.mark.parametrize("publication, expected", [
    ("none", None),
    ("developer", b"&lt;b&gt;Current proposal&lt;/b&gt;"),
    ("teacher", b"&lt;em&gt;Teacher explanation&lt;/em&gt;"),
])
def test_student_sees_only_the_teachers_final_publication(client, publication, expected):
    classroom, student = initialize_support_student("chemistry_p1", client, client.application)
    issue = _student_submits(client, explanation="Original student submission")
    ref = make_opaque_ref("issue", issue.id)
    student_view = f"/student/help-support/tickets/{ref}"
    teacher_path = f"/admin/issues/{ref}"
    operator = _operator(client.application)
    resolve = f"/sysadmin/issues/{ref}/resolve"
    login_teacher(client, classroom)
    assert _post(client, f"{teacher_path}/escalate", issue, escalation_reason="Private escalation").status_code == 302
    assert _post(operator, resolve, issue, resolution_note="Intermediate proposal").status_code == 302
    assert _post(client, f"{teacher_path}/return", issue, justification="Private return").status_code == 302
    assert issue.status == Issue.STATUS_ESCALATED_TO_DEV
    assert _post(operator, resolve, issue, resolution_note="<b>Current proposal</b>").status_code == 302

    login_student(client, student)
    under_review = client.get(student_view)
    assert under_review.status_code == 200
    assert b"Under review" in under_review.data
    assert b"Current proposal" not in under_review.data

    login_teacher(client, classroom)
    assert _post(client, f"{teacher_path}/resolve", issue, action_type="manual_adjustment", teacher_notes="Internal resolution notes").status_code == 302
    assert _post(client, f"{teacher_path}/return", issue, justification="Too late").status_code == 409
    if publication != "teacher":
        response = _post(
            client, f"{teacher_path}/close", issue, publication=publication,
            resolution_summary="Internal closure summary", student_resolution="Do not discard this draft",
        )
        assert response.headers["Location"].startswith("/admin/issues/")
        assert issue.status == Issue.STATUS_TEACHER_FINAL_REVIEW
        assert issue.closed_at is None and issue.student_facing_resolution is None
    assert _post(
        client, f"{teacher_path}/close", issue, publication=publication,
        resolution_summary="Internal closure summary",
        student_resolution="<em>Teacher explanation</em>" if publication == "teacher" else "",
    ).status_code == 302
    for action in ("resolve", "escalate", "close", "return"):
        assert _post(client, f"{teacher_path}/{action}", issue).status_code in (404, 409)
    login_student(client, student)
    result = client.get(student_view)
    assert result.status_code == 200
    assert b"Original student submission" in result.data
    assert b"/docs/user-guides/features/student/support/report-issues" in result.data
    assert b"Closed" in result.data
    if expected:
        assert expected in result.data
    else:
        assert b"No requester-facing resolution" in result.data
    for private in (b"Intermediate proposal", b"Private escalation", b"Private return",
                    b"Internal resolution notes", b"Internal closure summary"):
        assert private not in result.data
    if publication != "developer":
        assert b"Current proposal" not in result.data
    if publication != "teacher":
        assert b"Teacher explanation" not in result.data


def test_requester_ticket_scope_requires_the_exact_seat_and_class(client):
    classroom, student = initialize_support_student("chemistry_p1", client, client.application)
    issue = _student_submits(client, explanation="Class-scoped report")
    ref = make_opaque_ref("issue", issue.id)
    student_path = f"/student/help-support/tickets/{ref}"
    assert client.get(student_path).status_code == 200
    login_student(client, classroom.students[1])
    assert client.get(student_path).status_code == 404

    sibling, _ = initialize_support_student("ap_csp_p3", client, client.application)
    assert client.get(student_path).status_code == 404
    login_teacher(client, sibling)
    assert _post(client, f"/admin/issues/{ref}/return", issue, justification="Foreign class", page_class_id=sibling.class_id).status_code == 404
    assert _post(client, f"/admin/issues/{ref}/close", issue, resolution_summary="Foreign class", page_class_id=sibling.class_id).status_code == 404

    login_teacher(client, classroom)
    direct = _teacher_submits(class_request(client, classroom.class_id), title="Scoped teacher report")
    direct_ref = make_opaque_ref("issue", direct.id)
    teacher_path = f"/admin/help-support/tickets/{direct_ref}"
    assert client.get(teacher_path).status_code == 200
    login_teacher(client, sibling)
    assert client.get(teacher_path).status_code == 404
    assert client.get(f"{teacher_path}/review").status_code == 404
    assert _post(client, f"{teacher_path}/decision", direct, decision="close", page_class_id=sibling.class_id).status_code == 404
    login_student(client, student)
    assert client.get(f"/student/help-support/tickets/{direct_ref}").status_code == 404


def test_failed_history_write_rolls_back_publication_and_closure(client, monkeypatch):
    from app.utils import issue_helpers

    classroom, _ = initialize_support_student("chemistry_p1", client, client.application)
    issue = _student_submits(client, explanation="Atomic closure")
    ref = make_opaque_ref("issue", issue.id)
    login_teacher(client, classroom)
    assert _post(client, f"/admin/issues/{ref}/resolve", issue, action_type="manual_adjustment").status_code == 302
    previous_transition_id = latest_transition_id(issue)
    update_status = issue_helpers.update_issue_status

    def fail_after_recording(*args, **kwargs):
        update_status(*args, **kwargs)
        db.session.flush()
        raise RuntimeError("Synthetic history persistence failure")

    monkeypatch.setattr(issue_helpers, "update_issue_status", fail_after_recording)
    assert _post(
        client, f"/admin/issues/{ref}/close", issue,
        publication="teacher", student_resolution="Should roll back", resolution_summary="Closure",
    ).status_code == 302
    assert issue.status == Issue.STATUS_TEACHER_FINAL_REVIEW
    assert issue.student_facing_resolution is None
    assert issue.closed_at is None and issue.closed_by_type is None
    assert latest_transition_id(issue) == previous_transition_id


def test_legacy_teacher_ticket_keeps_internal_resolution_private(client):
    from app.feats.base import FEATContext
    from app.utils.issue_helpers import update_issue_status

    classroom, _ = initialize_support_student("chemistry_p1", client, client.application)
    login_teacher(client, classroom)
    issue = _teacher_submits(class_request(client, classroom.class_id), title="Legacy resolved ticket")
    with FEATContext("FEAT-SUP-001", idempotency_key="support:legacy-test"):
        issue.sysadmin_notes = "Legacy internal resolution"
        update_issue_status(issue, Issue.STATUS_DEV_RESOLVED, "sysadmin", None, notes=issue.sysadmin_notes)
    ref = make_opaque_ref("issue", issue.id)
    view = f"/admin/help-support/tickets/{ref}"
    response = client.get(f"{view}/review")
    assert response.status_code == 200
    assert b"No requester-facing resolution is available" in response.data
    assert b"Legacy internal resolution" not in response.data
    assert _post(client, f"{view}/decision", issue, decision="close").status_code == 302
    assert issue.developer_requester_resolution is None


def test_concurrent_proposals_and_adjudications_have_one_winner(client):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    classroom, _ = initialize_support_student("chemistry_p1", client, client.application)
    login_teacher(client, classroom)
    issue = _teacher_submits(class_request(client, classroom.class_id), title="Concurrent review")
    ref = make_opaque_ref("issue", issue.id)
    operator = _operator(client.application)
    app = client.application

    def race(session_client, path, *forms):
        session_name = app.config["SESSION_COOKIE_NAME"]
        cookie = session_client.get_cookie(session_name).value
        transition_id = str(latest_transition_id(issue))
        barrier = Barrier(2)
        db.session.rollback()

        def submit(form):
            worker = app.test_client()
            worker.set_cookie(session_name, cookie)
            barrier.wait(timeout=10)
            return class_request(worker, classroom.class_id).post(path, data={**form, "transition_id": transition_id}).status_code

        with ThreadPoolExecutor(max_workers=2) as workers:
            results = list(workers.map(submit, forms))
        db.session.refresh(issue)
        return sorted(results)

    assert race(
        operator, f"/sysadmin/issues/{ref}/resolve",
        {"resolution_note": "Concurrent proposal A"},
        {"resolution_note": "Concurrent proposal B"},
    ) == [302, 404]
    assert issue.status_history.filter_by(new_status=Issue.STATUS_DEV_RESOLVED).count() == 1

    assert race(
        client, f"/admin/help-support/tickets/{ref}/decision",
        {"decision": "return", "justification": "Investigate again"},
        {"decision": "close"},
    ) == [302, 409]
    assert issue.status in (Issue.STATUS_CLOSED, Issue.STATUS_ESCALATED_TO_DEV)
    assert issue.status_history.filter_by(previous_status=Issue.STATUS_DEV_RESOLVED).count() == 1


def test_class_destruction_removes_published_ticket_and_history(client):
    from tests.dom.identity.helpers import admin_delete_class, valid_destruction_gate
    from tests.helpers.support_domain import initialize_support_teacher

    app = client.application
    classroom, _ = initialize_support_student("chemistry_p1", client, app)
    issue = _student_submits(client, explanation="Retained until class destruction")
    issue_id = issue.id
    ref = make_opaque_ref("issue", issue_id)
    teacher_path = f"/admin/issues/{ref}"

    sibling = initialize_support_teacher("ap_csp_p3", client, app)
    sibling_id = _teacher_submits(class_request(client, sibling.class_id), title="Sibling class issue").id
    login_teacher(client, classroom)
    assert _post(client, f"{teacher_path}/escalate", issue, escalation_reason="Investigate").status_code == 302
    operator = _operator(app)
    assert _post(
        operator, f"/sysadmin/issues/{ref}/resolve", issue, resolution_note="Reviewed outcome",
    ).status_code == 302
    assert _post(client, f"{teacher_path}/resolve", issue, action_type="manual_adjustment").status_code == 302
    assert _post(
        client, f"{teacher_path}/close", issue, publication="developer", resolution_summary="Closed after review",
    ).status_code == 302
    assert issue.student_facing_resolution == "Reviewed outcome"
    assert issue.status_history.filter_by(developer_proposal="Reviewed outcome").count() == 1
    phrase = f"DELETE {classroom.economy.display_name}".upper()
    result = admin_delete_class(class_request(client, classroom.class_id), **manual_proof(client, "class"), **valid_destruction_gate(phrase))
    assert result.status_code == 200
    db.session.expire_all()
    assert db.session.get(Issue, issue_id) is None
    assert db.session.get(TicketCorrelationPack, issue_id) is None
    assert IssueStatusHistory.query.filter_by(issue_id=issue_id).count() == 0
    assert operator.get(f"/sysadmin/issues/{ref}").status_code == 404
    assert db.session.get(Issue, sibling_id) is not None
    # The surviving session has no active class. Select through the recovery page.
    selected = client.post("/admin/select-class-context", data={"class_public_id": public_class_id(sibling.class_id)})
    assert selected.status_code == 302 and selected.location.endswith("/admin/")
    assert client.get(teacher_path).status_code == 404


def test_student_history_pagination_reopens_my_issues_and_links_to_older_ticket(client):
    from bs4 import BeautifulSoup

    initialize_support_student("chemistry_p1", client, client.application)
    _student_submits(client, explanation="Oldest retained student report")
    for index in range(20):
        _student_submits(client, explanation=f"Later student report {index}")

    first = client.get("/student/help-support?tab=issues")
    assert first.status_code == 200
    soup = BeautifulSoup(first.data, "html.parser")
    assert b"Oldest retained student report" not in first.data
    next_page = soup.find("a", string="Next tickets")["href"]
    second = client.get(next_page)
    assert second.status_code == 200
    soup = BeautifulSoup(second.data, "html.parser")
    assert soup.find(id="myissues-tab")["aria-selected"] == "true"
    oldest_row = soup.find("p", string="Oldest retained student report").find_parent(class_="list-group-item")
    detail = oldest_row.find("a")["href"]
    assert b"Oldest retained student report" in client.get(detail).data



def test_teacher_denies_a_developer_resolved_ticket_using_rendered_form(client):
    from bs4 import BeautifulSoup

    classroom, _ = initialize_support_student("chemistry_p1", client, client.application)
    issue = _student_submits(client, explanation="Report awaiting a classroom decision")
    ref = make_opaque_ref("issue", issue.id)
    teacher_path = f"/admin/issues/{ref}"
    login_teacher(client, classroom)
    assert _post(client, f"{teacher_path}/escalate", issue, escalation_reason="Investigate").status_code == 302
    operator = _operator(client.application)
    assert _post(
        operator, f"/sysadmin/issues/{ref}/resolve", issue, resolution_note="Working as configured",
    ).status_code == 302

    response = client.get(teacher_path)
    assert response.status_code == 200
    page = BeautifulSoup(response.data, "html.parser")
    form = page.find("form", id="resolveForm")
    assert form.find("textarea", attrs={"name": "denial_reason"})
    assert page.find("script", string=lambda text: text and "denialReasonDiv" in text)
    assert page.find(id="escalateModal") is None
    payload = {field["name"]: field["value"] for field in form.select('input[type="hidden"]')}
    payload.update(action_type="deny_issue", teacher_notes="Internal review notes", denial_reason=" ")
    refused = client.post(form["action"], data=payload, follow_redirects=True)
    assert b"Enter a reason for denying the issue." in refused.data
    db.session.refresh(issue)
    assert issue.status == Issue.STATUS_DEV_RESOLVED
    assert issue.resolution_actions.count() == 0

    payload["denial_reason"] = "The charge matches classroom policy"
    assert client.post(form["action"], data=payload).status_code == 302
    db.session.refresh(issue)
    assert issue.status == Issue.STATUS_TEACHER_FINAL_REVIEW
    assert issue.teacher_notes == "Internal review notes"
    action = issue.resolution_actions.one()
    assert action.action_description == "The charge matches classroom policy"


def test_teacher_navigation_counts_only_active_class_student_issues_awaiting_teacher(client):
    from bs4 import BeautifulSoup
    from tests.helpers.support_domain import initialize_support_teacher

    classroom, _ = initialize_support_student("chemistry_p1", client, client.application)
    issue = _student_submits(client, explanation="New issue in Chemistry")
    ref = make_opaque_ref("issue", issue.id)
    issue_path = f"/admin/issues/{ref}"
    login_teacher(client, classroom)
    _teacher_submits(class_request(client, classroom.class_id), title="Direct report excluded from student work")

    def dashboard_badges():
        response = client.get("/admin/")
        assert response.status_code == 200
        soup = BeautifulSoup(response.data, "html.parser")
        classroom_menu = soup.find(id="admin-classroom-menu")
        issue_link = soup.find(id="admin-classroom-links").find("a", href="/admin/issues")
        return [item.select_one(".badge") for item in (classroom_menu, issue_link)]

    assert [badge.get_text(strip=True) for badge in dashboard_badges()] == ["1", "1"]
    initialize_support_teacher("ap_csp_p3", client, client.application)
    assert dashboard_badges() == [None, None]

    login_teacher(client, classroom)
    assert _post(client, f"{issue_path}/escalate", issue, escalation_reason="Needs investigation").status_code == 302
    assert dashboard_badges() == [None, None]
    operator = _operator(client.application)
    assert _post(
        operator, f"/sysadmin/issues/{ref}/resolve", issue, resolution_note="Proposed outcome",
    ).status_code == 302
    assert [badge.get_text(strip=True) for badge in dashboard_badges()] == ["1", "1"]
    assert _post(client, f"{issue_path}/resolve", issue, action_type="manual_adjustment").status_code == 302
    assert [badge.get_text(strip=True) for badge in dashboard_badges()] == ["1", "1"]
    assert _post(client, f"{issue_path}/close", issue, resolution_summary="Reviewed").status_code == 302
    assert dashboard_badges() == [None, None]
