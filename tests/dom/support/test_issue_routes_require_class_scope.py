"""INV-ARC-004: the teacher issue routes require a class scope; they never widen without one.

view_issue, resolve_issue and close_issue applied the class predicate only when the
context carried a class_id, so with none they matched any student ticket in any
class of any teacher. admin_required keeps them unreachable without class context
today (none is in _CLASSLESS_ADMIN_ENDPOINTS); these tests hold the handlers
themselves to failing closed.
"""
from __future__ import annotations

import inspect
from types import SimpleNamespace

import pytest
from flask import g
from werkzeug.exceptions import Forbidden, NotFound

from app.extensions import db
from app.feats.base import FEATContext
from app.models import Issue, IssueCategory
from app.routes import admin as admin_routes
from app.utils.opaque_refs import make_opaque_ref
from tests.helpers.classroom_initializer import initialize


def _foreign_issue(app):
    """A ticket in another teacher's class, plus the first teacher's user id."""
    mine = initialize("chemistry_p1", app)
    theirs = initialize("biology_block_a", app)
    assert mine.teacher_user.id != theirs.teacher_user.id
    with FEATContext("FEAT-TEST-SETUP", idempotency_key="issue_routes_scope:seed"):
        category = IssueCategory(name="Scope Category", category_type="general", is_active=True)
        db.session.add(category)
        db.session.flush()
        issue = Issue(
            actor_public_id=theirs.students[0].seat.public_id,
            class_public_id=theirs.economy.class_public_id,
            category_id=category.id,
            issue_type="general",
            student_explanation="foreign ticket",
            status=Issue.STATUS_CLOSED,
        )
        db.session.add(issue)
        db.session.flush()
        issue_id = issue.id
    db.session.commit()
    return mine.teacher_user.id, mine.teacher_seat.id, issue_id


@pytest.mark.parametrize(
    "endpoint, method, refusal",
    [
        ("view_issue", "GET", NotFound),
        ("resolve_issue", "POST", Forbidden),
        ("close_issue", "POST", Forbidden),
    ],
)
def test_INV_ARC_004__issue_route_refuses_without_class_scope(app, endpoint, method, refusal):
    user_id, seat_id, issue_id = _foreign_issue(app)
    handler = inspect.unwrap(getattr(admin_routes, endpoint))
    ref = make_opaque_ref("issue", issue_id)

    with app.test_request_context(f"/admin/issues/{ref}", method=method):
        g.canonical_context = SimpleNamespace(
            user_id=user_id, class_id=None, seat_id=seat_id, actor_role="teacher",
        )
        with pytest.raises(refusal):
            handler(ref)
