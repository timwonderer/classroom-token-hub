"""
Canonical Class Context Resolver for the v2 architecture. (Read Specification at DOM-IDEN-006)

This service establishes a strict context object anchored only on
user_id, class_id, and seat_id. It raises exceptions on failure
and never infers or reconstructs context.
"""

import logging
from dataclasses import dataclass

from flask import g, has_request_context, request, session
from app.extensions import db
from app.models import Seat, User, UserRole

# These conditions are identity-resolution failures: a seat pointer that does not
# match its class, a seat that does not belong to the authenticated user. They
# were emitted to stdout, which reaches Loki as unstructured text -- stripped of
# the correlation id, actor and class context the app's logging attaches, and of
# level filtering, on precisely the events where a correlated line is most useful.
# Only internal identifiers are recorded; no PII.
logger = logging.getLogger(__name__)


class ContextResolutionError(Exception):
    """Base class for all context resolution errors."""
    pass


class ContextNotEstablished(ContextResolutionError):
    """Raised when the requested context cannot be established (e.g. missing session keys)."""
    pass


class ContextForbidden(ContextResolutionError):
    """Raised when the actor is explicitly forbidden from holding class context (e.g. sysadmins)."""
    pass


class ContextMismatch(ContextResolutionError):
    """Raised when the requested context conflicts with the actor's authorized scope."""
    pass


class ContextInvariantViolation(ContextResolutionError):
    """Raised when canonical context is missing and no explicit exception applies."""
    pass


@dataclass(frozen=True)
class CanonicalContext:
    user_id: str
    class_id: str
    seat_id: int
    actor_role: str

    def __getattr__(self, name):
        forbidden_attrs = {"join_code", "teacher_id", "block", "section", "student_id"}
        if name in forbidden_attrs:
            raise AttributeError(f"Strict context invariant violation: cannot access {name}")
        raise AttributeError(f"'{type(self).__name__}' object has no attribute '{name}'")


@dataclass(frozen=True)
class BoundaryContext:
    user_id: str
    actor_role: str  # "teacher" or "sysadmin"

    def __getattr__(self, name):
        if name in {"class_id", "seat_id"}:
            raise AttributeError(
                "BoundaryContext has no class scope — resolve class selection first"
            )
        forbidden = {"join_code", "teacher_id", "block", "section", "student_id"}
        if name in forbidden:
            raise AttributeError(f"Strict context invariant violation: cannot access {name}")
        raise AttributeError(f"'{type(self).__name__}' object has no attribute '{name}'")


@dataclass(frozen=True)
class PrincipalContext:
    """Who the request authenticated as, with or without a class (DOM-IDEN-006 §VII).

    A distinct context for authentication and credential maintenance, not a partial
    ``CanonicalContext``: it carries no class or seat and confers no class authority.
    ``class_pointer_present`` records that the sign-in cookie or the principal's row
    holds a class or seat pointer, which request correlation needs to notice a system
    administrator carrying one.
    """
    user_id: str
    actor_role: str  # "student", "teacher" or "sysadmin"
    session_nonce: str | None = None
    class_pointer: str | None = None
    class_pointer_present: bool = False


def _principal() -> PrincipalContext | None:
    from app.utils.user_ids import parse_user_id
    user_id = parse_user_id(session.get("user_id"))
    user = db.session.get(User, user_id) if user_id is not None else None
    if user is None:
        return None
    # Either carrier counts: the class the cookie names, or the pointer on the row.
    pointer = session.get("class_id") or getattr(user, "last_active_class_id", None)
    return PrincipalContext(
        user_id=user_id,
        actor_role=getattr(user.user_role, "value", user.user_role),
        session_nonce=session.get("current_session_nonce"),
        class_pointer=str(pointer) if pointer else None,
        class_pointer_present=bool(pointer or getattr(user, "last_active_seat_id", None)),
    )


def _resolve(require_class: bool = False) -> CanonicalContext | BoundaryContext:
    """
    Resolve the canonical context for the current actor. Private: only
    ``establish_request_context`` calls it, once per request.
    
    Args:
        require_class: If True, demands a full class context. If False, allows returning
            a BoundaryContext for actors (teachers/sysadmins) without an active class.
            
    Raises:
        ContextForbidden: If the actor is a system administrator and require_class=True.
        ContextNotEstablished: If no valid class_id or seat_id is found (when require_class=True).
        ContextMismatch: If the user does not own the seat.
    """
    raw_user_id = session.get("user_id")
    if not raw_user_id:
        raise ContextNotEstablished("Missing user_id in session.")

    from app.utils.user_ids import parse_user_id
    user_id = parse_user_id(raw_user_id)
    if user_id is None:
        raise ContextNotEstablished("Invalid format for user_id.")

    user = db.session.get(User, user_id)
    if not user:
        raise ContextNotEstablished("User not found.")

    role = getattr(user.user_role, "value", user.user_role)

    if role == UserRole.SYSADMIN.value:
        if require_class:
            raise ContextForbidden("System administrators cannot possess Class Context.")
        return BoundaryContext(user_id=user_id, actor_role="sysadmin")

    is_teacher = role == UserRole.TEACHER.value
    if is_teacher and not require_class and not getattr(user, "last_active_class_id", None):
        return BoundaryContext(user_id=user_id, actor_role="teacher")  # nothing selected: not a fault
    try:
        context = _class_context(user, user_id)
        if is_teacher and context.actor_role != UserRole.TEACHER.value:
            # Open owner question (seat pointer retirement plan §11 question 1): tamper signal?
            logger.warning("Canonical seat pointer names a non-teacher seat: seat_id=%s", context.seat_id)
            raise ContextInvariantViolation("Teacher selection names a non-teacher seat.")
    except (ContextInvariantViolation, ContextMismatch):
        # A teacher whose stored selection yields no membership stays signed in with
        # no class authority, and is sent to class selection (DOM-IDEN-006 §VII).
        if require_class or not is_teacher:
            raise
        return BoundaryContext(user_id=user_id, actor_role="teacher")
    return context


def _class_context(user: User, user_id: str) -> CanonicalContext:
    """The membership the principal's stored class and seat pointer name, or an error."""
    class_id = getattr(user, "last_active_class_id", None)
    if not class_id:
        logger.warning("Canonical context missing class_id")
        raise ContextInvariantViolation("Missing canonical class_id in user context.")

    seat_id = getattr(user, "last_active_seat_id", None)
    seat = None
    if seat_id:
        try:
            seat_id = int(seat_id)
        except (ValueError, TypeError):
            logger.warning("Invalid canonical seat pointer")
            raise ContextInvariantViolation("Invalid canonical seat pointer.")
        # DOM-IDEN-006 §VIII.5: the seat is read inside the candidate class, so a
        # pointer into another class is indistinguishable from one to no seat.
        seat = db.session.query(Seat).filter(Seat.id == seat_id, Seat.class_id == class_id).first()
        if not seat:
            logger.warning("Canonical seat pointer names no seat in the active class")
            raise ContextInvariantViolation("Missing or deleted last_active_seat_id.")
        if seat.user_id != user_id:
            # Open owner question (seat pointer retirement plan §11 question 1): tamper signal?
            logger.warning("Canonical seat pointer belongs to another user: seat=%s", seat.public_id)
            raise ContextMismatch("last_active_seat_id does not belong to authenticated user.")
    else:
        from app.services.tlcp import class_log_ref
        logger.warning("Canonical context missing last_active_seat_id: class=%s", class_log_ref(class_id))
        raise ContextInvariantViolation("Missing canonical last_active_seat_id.")

    if getattr(seat, "role", None) == "student" and getattr(seat, "claimed_at", None) is None:
        logger.warning(
            "Canonical context resolves to an unclaimed student seat: seat=%s",
            getattr(seat, "public_id", None),
        )
        raise ContextInvariantViolation("Student seat is not claimed.")

    return CanonicalContext(
        user_id=user_id,
        class_id=class_id,
        seat_id=seat.id,
        actor_role=seat.role,
    )


_REQUEST_OUTCOME = "cth.canonical_context"


def establish_request_context() -> CanonicalContext | BoundaryContext | None:
    """Resolve once at the request boundary and keep the outcome (DOM-IDEN-006 §IX).

    The only caller of the resolution itself. Kept on the request, not ``g``, so it
    can never carry over to another request.
    """
    try:
        outcome = _resolve()
    except ContextResolutionError as exc:
        outcome = exc
    request.environ[_REQUEST_OUTCOME] = outcome
    g.principal_context = _principal()
    g.canonical_context = outcome if isinstance(outcome, CanonicalContext) else None
    return g.canonical_context


def resolve_canonical_context(require_class: bool = True) -> CanonicalContext | BoundaryContext:
    """The context this request carries. Consumes the boundary's outcome; never resolves.

    A request the boundary did not establish carries no context and fails closed.
    """
    outcome = request.environ.get(_REQUEST_OUTCOME) if has_request_context() else None
    if outcome is None:
        raise ContextNotEstablished("No canonical context was established for this request.")
    if isinstance(outcome, ContextResolutionError):
        raise outcome
    if require_class and isinstance(outcome, BoundaryContext):
        if outcome.actor_role == "sysadmin":
            raise ContextForbidden("System administrators cannot possess Class Context.")
        raise ContextInvariantViolation("Missing canonical class_id in user context.")
    return outcome
