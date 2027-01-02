from __future__ import annotations

from dataclasses import dataclass

from flask import g, session

from app.access.scope import Scope
from app.auth import _column_exists
from app.extensions import db
from app.models import ClassEconomy, Seat
from app.services.identity_service import get_context_seat
from app.utils.join_code import get_display_join_code


class AccessScopeDenied(Exception):
    def __init__(self, *, reason_code: str, message: str):
        super().__init__(message)
        self.reason_code = reason_code
        self.message = message


@dataclass(frozen=True)
class ResolvedStudentClassSwitch:
    scope: Scope
    seat_id: int


def _store_session_class_context(*, class_id: str | None, join_code: str | None) -> None:
    return None


def _scope_from_runtime_seat(*, actor, context, selected_class_id: str | None) -> Scope | None:
    if not context:
        return None
    current_seat = get_context_seat(context)
    if not current_seat:
        return None
    if selected_class_id and current_seat.class_id != selected_class_id:
        return None

    class_row = None
    if current_seat.class_id:
        class_row = ClassEconomy.query.filter_by(class_id=current_seat.class_id).first()
    if not class_row:
        return None

    _store_session_class_context(class_id=class_row.class_id, join_code=None)
    return Scope(
        class_id=class_row.class_id,
        join_code=get_display_join_code(class_row.class_id) or "",
        actor_id=actor.id,
        role="student",
        user_id=class_row.teacher_user_id,
        block=current_seat.class_economy.section if current_seat.class_economy else None,
        seat_id=current_seat.id,
    )


def resolve_student_class_switch_scope(*, actor, class_id: str) -> ResolvedStudentClassSwitch:
    """Resolve a strict claimed-class target for student class switching."""
    normalized_class_id = (class_id or "").strip()
    if not normalized_class_id:
        raise AccessScopeDenied(
            reason_code="no_class_scope",
            message="No class selected. Please select a class to continue.",
        )

    seat = (
        Seat.query.filter_by(
            user_id=actor.user_id,
            class_id=normalized_class_id,
        )
        .filter(Seat.claimed_at.isnot(None))
        .order_by(Seat.id.asc())
        .first()
    )

    if seat is None:
        raise AccessScopeDenied(
            reason_code="foreign_class_scope",
            message="You don't have access to that class.",
        )

    class_row = ClassEconomy.query.filter_by(class_id=seat.class_id).first()
    if not class_row:
        raise AccessScopeDenied(
            reason_code="foreign_class_scope",
            message="Class configuration not found.",
        )

    scope = Scope(
        class_id=class_row.class_id,
        join_code=get_display_join_code(class_row.class_id) or "",
        actor_id=actor.id,
        role="student",
        user_id=class_row.teacher_user_id,
        block=seat.class_economy.section if seat.class_economy else None,
        seat_id=seat.id,
    )
    return ResolvedStudentClassSwitch(scope=scope, seat_id=seat.id)


def _resolve_teacher_scope(*, actor, context, selected_class_id: str | None) -> Scope:
    normalized_class_id = (selected_class_id or "").strip() or None
    if not normalized_class_id:
        normalized_class_id = getattr(context, "class_id", None)
    if normalized_class_id:
        class_row = ClassEconomy.query.filter_by(
            teacher_user_id=actor.id,
            class_id=normalized_class_id,
        ).first()
        if class_row:
            _store_session_class_context(class_id=class_row.class_id, join_code=None)
            return Scope(
                class_id=class_row.class_id,
                join_code=get_display_join_code(class_row.class_id) or "",
                actor_id=actor.id,
                role="teacher",
                user_id=actor.id,
                block=class_row.section,
                seat_id=None,
            )

    class_query = (
        ClassEconomy.query
        .filter_by(teacher_user_id=actor.id)
        .order_by(ClassEconomy.display_name.asc(), ClassEconomy.class_id.asc())
    )
    class_row = None
    if normalized_class_id:
        class_row = class_query.filter(ClassEconomy.class_id == normalized_class_id).first()
    if class_row is None:
        class_row = class_query.first()

    if class_row:
        _store_session_class_context(class_id=class_row.class_id, join_code=None)
        return Scope(
            class_id=class_row.class_id,
            join_code=get_display_join_code(class_row.class_id) or "",
            actor_id=actor.id,
            role="teacher",
            user_id=actor.id,
            block=class_row.section,
            seat_id=None,
        )

    raise AccessScopeDenied(
        reason_code="no_admin_scope",
        message="No class selected. Please select a class to continue.",
    )


def resolve_scope(*, actor, context, selected_class_id: str | None = None, actor_role: str = "student") -> Scope:
    """Resolve a scope for the actor inside the class named by the context the caller received."""
    if actor is None:
        raise AccessScopeDenied(
            reason_code="missing_actor",
            message="No active actor is bound to this request.",
        )

    if actor_role == "teacher":
        return _resolve_teacher_scope(actor=actor, context=context, selected_class_id=selected_class_id)

    selected_class_id = selected_class_id or getattr(context, "class_id", None)
    scope = _scope_from_runtime_seat(actor=actor, context=context, selected_class_id=selected_class_id)
    if scope is not None:
        return scope
    # Fail closed. The removed fallback here queried every claimed seat the user
    # held and, when none matched ``selected_class_id`` — including when no class
    # was selected at all — fell through to ``claimed_seats[0]``, the
    # lowest-id seat across all of the user's classes. That silently *invented* a
    # class scope out of join order and then wrote it into the request as if it
    # had been chosen, which is precisely the shape of the P0 same-teacher
    # multi-period leak. Class scope is authority, not a default: the canonical
    # context is the only lawful source, and when it cannot answer, the correct
    # answer is denial.
    raise AccessScopeDenied(
        reason_code="no_class_scope",
        message="No class selected. Please select a class to continue.",
    )
