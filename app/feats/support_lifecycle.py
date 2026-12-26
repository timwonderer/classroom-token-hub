"""Support workflow commands executed under the caller's Support FEAT."""

from flask import abort
from sqlalchemy import false, func, or_, select

from app.extensions import db
from app.models import ClassEconomy, Issue, IssueStatusHistory, Seat
from app.services.support_operator_access import escalated_clause, teacher_authored_clause
from app.utils.issue_helpers import record_status_change, update_issue_status


def requester_issues(context, role):
    """Resolve the current requester seat and class in the issue query itself."""
    if getattr(context, "actor_role", None) != role or not getattr(context, "class_id", None):
        return Issue.query.filter(false())
    return (
        Issue.query.join(ClassEconomy, ClassEconomy.class_public_id == Issue.class_public_id)
        .join(Seat, (Seat.class_id == ClassEconomy.class_id) & (Seat.public_id == Issue.actor_public_id))
        .filter(
            ClassEconomy.class_id == context.class_id,
            Seat.id == context.seat_id,
            Seat.user_id == context.user_id,
            Seat.role == role,
        )
    )


def transition_id_column():
    """Read the form token in the same statement as the displayed issue."""
    return (
        select(func.coalesce(func.max(IssueStatusHistory.id), 0))
        .where(IssueStatusHistory.issue_id == Issue.id)
        .correlate(Issue)
        .scalar_subquery()
    )


def latest_transition_id(issue):
    return db.session.query(func.max(IssueStatusHistory.id)).filter_by(issue_id=issue.id).scalar() or 0


def require_current_transition(issue, expected_id):
    if issue.status == Issue.STATUS_CLOSED or expected_id != str(latest_transition_id(issue)):
        abort(409, "This ticket has changed. Reload it before submitting a decision.")


def developer_work_clause():
    return or_(
        teacher_authored_clause() & Issue.status.in_([Issue.STATUS_OPEN, Issue.STATUS_ESCALATED_TO_DEV]),
        escalated_clause() & Issue.status.in_([Issue.STATUS_ESCALATED_TO_DEV, "elevated", "developer_review"]),
    )


def propose_resolution(issue, text):
    if not text:
        abort(400, "Enter a requester-facing resolution.")
    previous = issue.status
    issue.status = Issue.STATUS_DEV_RESOLVED
    record_status_change(
        issue, previous, issue.status, "sysadmin", None, developer_proposal=text,
    )
    issue.developer_requester_resolution = text


def return_to_developer(issue, teacher_public_id, justification):
    if issue.status != Issue.STATUS_DEV_RESOLVED:
        abort(409, "Only a developer-resolved ticket can be returned.")
    if not justification:
        abort(400, "Enter a reason for returning the ticket.")
    issue.developer_requester_resolution = None
    issue.sysadmin_resolved_at = None
    update_issue_status(issue, Issue.STATUS_ESCALATED_TO_DEV, "teacher", teacher_public_id, notes=justification)
