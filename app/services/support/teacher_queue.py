"""Read-only student issue queue and navigation count for a class-owning teacher."""

from sqlalchemy import false

from app.models import ClassEconomy, Issue, Seat
from app.services.support_operator_access import student_authored_clause


PENDING_REVIEW = (Issue.STATUS_OPEN, Issue.STATUS_TEACHER_REVIEW, "submitted", "teacher_review")
FINAL_REVIEW = (
    Issue.STATUS_TEACHER_FINAL_REVIEW, Issue.STATUS_DEV_RESOLVED,
    "teacher_resolved", "developer_resolved",
)


def teacher_student_issues(context):
    """Scope both views to the active class and its canonical teacher seat."""
    if getattr(context, "actor_role", None) != "teacher" or not getattr(context, "class_id", None):
        return Issue.query.filter(false())
    return (
        Issue.query.join(ClassEconomy, ClassEconomy.class_public_id == Issue.class_public_id)
        .join(Seat, Seat.class_id == ClassEconomy.class_id)
        .filter(
            ClassEconomy.class_id == context.class_id,
            ClassEconomy.teacher_user_id == context.user_id,
            Seat.id == context.seat_id,
            Seat.user_id == context.user_id,
            Seat.role == "teacher",
            student_authored_clause(),
        )
    )
