"""
Identity Domain FEAT Implementations

FEAT-IDEN-001: Unauthenticated Student Seat Claim (verification + binding)
FEAT-IDEN-002: Student Credential Setup (activate credentials on pre-provisioned user)
FEAT-IDEN-003: Teacher Reset Code Generation
FEAT-IDEN-004: Student Recovery Code Validation (consume code and authorize this session)
FEAT-IDEN-005: Authenticated Class Binding (logged-in student adds a new class)
FEAT-IDEN-006: Provision Student Seat in Existing Class

All mutations are atomic per FEAT-CORE-000. Routes call these functions
instead of performing inline domain operations.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
from dataclasses import dataclass
from typing import Optional

from sqlalchemy.exc import IntegrityError

from app.extensions import db
from app.feats.job_evidence import signed_seat_destruction
from app.hash_utils import hash_claim_name, hash_roster_fingerprint, normalize_lookup_text
from app.models import Seat, User, ClassEconomy, IdentityProfile
from app.services.class_configuration_query_service import get_class_economy
from app.services.classroom_setup import create_student_seat_with_profile, delete_seat_with_profile
from app.services.store.collective_goals import record_goals_met
from app.services.context_resolver import CanonicalContext
from app.services.identity_service import interactive_session_is_current, lock_principal
from app.feats.base import requires_feat_context
from app.utils.canonical_temporal_resolver import SYSTEM_LEVEL_EVALUATION, canonical_temporal_resolver

logger = logging.getLogger(__name__)


def _lock_membership(ctx, *, target_id=None, names=(), principal=None):
    """Lock the complete known set once. Abort if discovery changed during the wait."""
    if not ctx or ctx.actor_role != "teacher" or not ctx.class_id or not ctx.seat_id:
        return {}
    from flask import has_request_context
    teacher = lock_principal(ctx.user_id, "teacher")
    if (teacher is None or (has_request_context() and
            (teacher.last_active_seat_id != ctx.seat_id or teacher.last_active_class_id != ctx.class_id))):
        return {}
    ids = {ctx.seat_id}
    if target_id is not None:
        ids.add(target_id)
    scoped = Seat.query.filter_by(class_id=ctx.class_id)
    if names:
        from sqlalchemy import tuple_
        namesakes = scoped.filter(
            Seat.role == "student", Seat.user_id.is_(None),
            tuple_(Seat.claim_first_name_hash, Seat.claim_last_name_hash).in_(names),
        ).with_entities(Seat.id)
        ids.update(row.id for row in namesakes)
    seats = {seat.id: seat for seat in scoped.filter(Seat.id.in_(ids)).order_by(Seat.id)
             .populate_existing().with_for_update().all()}
    classroom = (ClassEconomy.query.filter_by(class_id=ctx.class_id)
                 .populate_existing().with_for_update().one_or_none())
    actor = seats.get(ctx.seat_id)
    if (not actor or actor.role != "teacher" or actor.user_id != ctx.user_id
            or not classroom or classroom.teacher_user_id != ctx.user_id
            or not interactive_session_is_current(teacher, principal)
            or (names and any(row.id not in seats for row in namesakes))):
        return {}
    return seats


@requires_feat_context("FEAT-IDEN-006")
def remove_pending_student_seat(
    *,
    canonical_context: CanonicalContext,
    seat_id: int,
    correlation_id: str,
    idempotency_key: str, principal=None,
) -> str:
    """Delete an unclaimed roster seat and its class-scoped identity profile."""
    seat = _lock_membership(canonical_context, target_id=seat_id, principal=principal).get(seat_id)
    if not seat or seat.class_id != canonical_context.class_id:
        return "NOT_FOUND"
    if seat.role != "student" or seat.claimed_at is not None or seat.user_id is not None:
        return "CLAIMED"
    from app.services.student_setup import forget_owner
    forget_owner(f"seat:{seat.id}")
    with signed_seat_destruction(seat.class_id, seat.id):
        delete_seat_with_profile(seat)
    db.session.flush()
    return "REMOVED"



# ---------------------------------------------------------------------------
# Result types
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class SeatClaimResult:
    """Result of FEAT-IDEN-001 seat claim verification."""
    success: bool
    seat_id: Optional[int] = None
    claim_generation: Optional[int] = None
    error_code: Optional[str] = None
    error_message: Optional[str] = None


@dataclass(frozen=True)
class CredentialSetupResult:
    """Result of FEAT-IDEN-002 credential activation."""
    success: bool
    user_id: Optional[int] = None
    error_code: Optional[str] = None
    error_message: Optional[str] = None


@dataclass(frozen=True)
class ResetCodeResult:
    """Result of FEAT-IDEN-003 reset code generation."""
    success: bool
    code: Optional[str] = None
    display_name: Optional[str] = None
    error_code: Optional[str] = None
    error_message: Optional[str] = None


@dataclass(frozen=True)
class RecoveryLookupResult:
    """Result of FEAT-IDEN-004 recovery code validation."""
    success: bool
    user_id: Optional[int] = None
    setup_authorization: Optional[str] = None
    error_code: Optional[str] = None
    error_message: Optional[str] = None


@dataclass(frozen=True)
class ClassBindingResult:
    """Result of FEAT-IDEN-005 authenticated class binding."""
    success: bool
    seat_id: Optional[int] = None
    error_code: Optional[str] = None
    error_message: Optional[str] = None


@dataclass(frozen=True)
class ProvisionStudentSeatResult:
    """Result of FEAT-IDEN-006 student-seat provisioning."""
    success: bool
    correlation_id: str
    seat_id: Optional[int] = None
    error_code: Optional[str] = None
    error_message: Optional[str] = None


@requires_feat_context("FEAT-IDEN-006")
def execute_provision_student_seat(
    *,
    canonical_context: CanonicalContext,
    class_id: str,
    first_name: str,
    last_name: str,
    notes: str | None = None,
    dedupe_code: str,
    has_received_rent_exemption: bool,
    correlation_id: str,
    idempotency_key: str, principal=None,
) -> ProvisionStudentSeatResult:
    """Provision an unclaimed student seat and identity profile in a class."""
    corr_id = correlation_id

    if not canonical_context or not canonical_context.seat_id or not canonical_context.class_id:
        return ProvisionStudentSeatResult(False, corr_id, error_code="INVALID_CONTEXT", error_message="Missing canonical context (class_id, seat_id)")
    if class_id != canonical_context.class_id:
        return ProvisionStudentSeatResult(False, corr_id, error_code="CLASS_SCOPE_MISMATCH", error_message=f"Class ID in context ({canonical_context.class_id}) does not match provided class_id ({class_id})")
    if getattr(canonical_context, "actor_role", None) != "teacher":
        return ProvisionStudentSeatResult(False, corr_id, error_code="UNAUTHORIZED", error_message="Only teachers can provision student seats")

    teacher_seat = _lock_membership(canonical_context, principal=principal).get(canonical_context.seat_id)
    if not teacher_seat or teacher_seat.class_id != class_id or teacher_seat.role != "teacher" or teacher_seat.user_id != canonical_context.user_id:
        return ProvisionStudentSeatResult(False, corr_id, error_code="TEACHER_SEAT_NOT_FOUND", error_message="Teacher seat not found or not in class scope")
    if not get_class_economy(class_id):
        return ProvisionStudentSeatResult(False, corr_id, error_code="CLASS_NOT_FOUND", error_message=f"Class {class_id} not found")
    if not isinstance(first_name, str) or not first_name.strip() or not isinstance(last_name, str) or not last_name.strip():
        return ProvisionStudentSeatResult(False, corr_id, error_code="INVALID_NAME", error_message="first_name and last_name must be non-empty strings")
    if not isinstance(dedupe_code, str) or len(dedupe_code) > 8:
        return ProvisionStudentSeatResult(False, corr_id, error_code="INVALID_DEDUPE_CODE", error_message="dedupe_code must be at most 8 characters")

    new_seat = create_student_seat_with_profile(class_id=class_id, first_name=first_name.strip(), last_name=last_name.strip(), notes=notes)
    new_seat.dedupe_code = dedupe_code
    new_seat.has_received_rent_exemption = has_received_rent_exemption
    return ProvisionStudentSeatResult(True, corr_id, seat_id=new_seat.id)


# ---------------------------------------------------------------------------
# FEAT-IDEN-001: Unauthenticated Student Seat Claim (Verification Phase)
# ---------------------------------------------------------------------------

def resolve_seat_claim(
    *,
    join_code: str,
    first_name: str,
    last_name: str,
    dedupe_code: str = "",
) -> SeatClaimResult:
    """
    FEAT-IDEN-001 verification phase: resolve join code + name credentials
    to a single unclaimed seat.

    This is read-only — no DB writes. Returns the matched seat_id for the
    route to store in session before proceeding to credential setup.

    Per DOM-IDEN-005 §VII: unauthenticated claim SHALL NOT search for or
    infer existing User identities.
    """
    from app.services.class_configuration_query_service import get_class_economy_by_join_code

    # Step 1: Resolve class
    class_row = get_class_economy_by_join_code(join_code)
    if not class_row:
        return SeatClaimResult(
            success=False,
            error_code="INVALID_JOIN_CODE",
            error_message="Invalid join code or all seats already claimed. Check with your teacher.",
        )

    class_id = class_row.class_id

    # Step 2: Find unclaimed seats
    unclaimed_seats = (
        Seat.query
        .filter(Seat.class_id == class_id, Seat.user_id.is_(None))
        .all()
    )
    if not unclaimed_seats:
        return SeatClaimResult(
            success=False,
            error_code="NO_UNCLAIMED_SEATS",
            error_message="Invalid join code or all seats already claimed. Check with your teacher.",
        )

    # Step 3: Match by name hashes
    claim_first_hash = hash_claim_name(first_name, class_id=class_row.class_id, field="first")
    claim_last_hash = hash_claim_name(last_name, class_id=class_row.class_id, field="last")

    matched_seats = [
        s for s in unclaimed_seats
        if s.claim_first_name_hash == claim_first_hash
        and s.claim_last_name_hash == claim_last_hash
    ]

    if not matched_seats:
        logger.warning(
            "Claim attempt failed for join_code=%s: no matching seat found.",
            join_code,
        )
        return SeatClaimResult(
            success=False,
            error_code="INVALID_CREDENTIALS",
            error_message="No matching account found. Please check your join code and credentials.",
        )

    # Step 4: Deduplication
    if len(matched_seats) == 1:
        return SeatClaimResult(success=True, seat_id=matched_seats[0].id, claim_generation=matched_seats[0].claim_generation)

    if not dedupe_code:
        return SeatClaimResult(
            success=False,
            error_code="AMBIGUOUS_IDENTITY",
            error_message="Multiple students in this class share that name. Enter your deduplication code from your teacher.",
        )

    dedupe_matches = [s for s in matched_seats if s.dedupe_code == dedupe_code]
    if len(dedupe_matches) != 1:
        return SeatClaimResult(
            success=False,
            error_code="INVALID_DEDUPE_CODE",
            error_message="Invalid deduplication code. Check with your teacher.",
        )

    return SeatClaimResult(success=True, seat_id=dedupe_matches[0].id, claim_generation=dedupe_matches[0].claim_generation)


# ---------------------------------------------------------------------------
# FEAT-IDEN-002: Student Credential Setup
# ---------------------------------------------------------------------------

def _recovery_nonce_hash(nonce: str) -> str:
    """Verifier for a 256-bit random session capability (SPEC-SEC-001 V.4)."""
    return hashlib.sha256(b"student-recovery-session:v1\0" + nonce.encode()).hexdigest()


def recovery_setup_is_valid(user: Optional[User], authorization: Optional[str]) -> bool:
    if (not user or user.user_role != "student"
            or not isinstance(authorization, str) or len(authorization) != 43
            or not user.recovery_setup_nonce_hash or not user.recovery_setup_expires_at
            or not canonical_temporal_resolver(
                SYSTEM_LEVEL_EVALUATION, primitive="later_than",
                candidate=user.recovery_setup_expires_at,
                reference=canonical_temporal_resolver(
                    SYSTEM_LEVEL_EVALUATION, primitive="current_time").canonical_now_utc,
            ).is_later):
        return False
    return hmac.compare_digest(user.recovery_setup_nonce_hash, _recovery_nonce_hash(authorization))


def recovery_setup_user(authorization: Optional[str]) -> Optional[User]:
    """The one student this session authorization currently names, else None."""
    if not isinstance(authorization, str):
        return None
    matches = (User.query.filter_by(recovery_setup_nonce_hash=_recovery_nonce_hash(authorization),
                                    user_role="student")
               .populate_existing().limit(2).all())
    if len(matches) != 1 or not recovery_setup_is_valid(matches[0], authorization):
        return None
    return matches[0]


def _pin_is_well_formed(pin: str) -> bool:
    """FEAT-IDEN-002 §Step 4.2: 4-6 digits, not all one digit, not sequential.

    The client-side check in ``student_pin_setup.html`` enforces only the
    length/digit shape (``/^\\d{4,6}$/``); a crafted submission bypasses it
    entirely (audit S8). This is the one place every setup/recovery path
    funnels through before hashing, so it is the only place that needs to
    enforce the rest of the contract.
    """
    # str.isdigit() accepts Unicode digit-shaped characters (e.g. '²') that
    # int() then rejects with ValueError — a PIN like "²³⁴⁵" would otherwise
    # pass this check and crash below instead of returning INVALID_PIN
    # (Copilot/CodeRabbit review on PR #1536). isascii() closes that gap.
    if not isinstance(pin, str) or not (4 <= len(pin) <= 6) or not pin.isascii() or not pin.isdigit():
        return False
    if len(set(pin)) == 1:
        return False
    digits = [int(ch) for ch in pin]
    ascending = all(b - a == 1 for a, b in zip(digits, digits[1:]))
    descending = all(b - a == -1 for a, b in zip(digits, digits[1:]))
    return not (ascending or descending)


@requires_feat_context("FEAT-IDEN-002")
def activate_student_credentials(
    *,
    setup_token: str,
    setup_generation: str,
    seat_id: Optional[int],
    user_id: Optional[int],
    username: str,
    pin: str,
    passphrase: str,
    correlation_id: str,
    idempotency_key: str,
    recovery_authorization: Optional[str] = None,
    claim_generation: Optional[int] = None,
) -> CredentialSetupResult:
    """
    FEAT-IDEN-002: Activate login credentials on a student User.

    Handles two paths:
    1. New claim: user_id is None → creates User via create_student_user_for_seat()
    2. Recovery: user_id is set → updates existing User credentials in place

    All mutations are atomic. A duplicate username returns an error result
    without consuming recovery-session authority.
    """
    from app.hash_utils import hash_password
    from app.services import student_setup
    from app.services.classroom_setup import create_student_user_for_seat

    if not _pin_is_well_formed(pin):
        return CredentialSetupResult(
            success=False, error_code="INVALID_PIN",
            error_message="PIN must be 4-6 digits, not all the same or sequential.",
        )

    if user_id is not None:
        # Hash before holding the principal lock. Recheck TTL after acquiring it.
        pin_hash = hash_password(pin)
        passphrase_hash = hash_password(passphrase)
        user = (User.query.filter_by(id=user_id).populate_existing()
                .with_for_update().one_or_none())
        if seat_id is not None or not recovery_setup_is_valid(user, recovery_authorization):
            return CredentialSetupResult(
                success=False, error_code="INVALID_RECOVERY_STATE",
                error_message="Invalid or expired recovery code.",
            )
        _, binding = student_setup.scope(None, user, recovery_authorization=recovery_authorization)
        if not student_setup.completion_is_valid(setup_token, binding, setup_generation, username):
            return CredentialSetupResult(success=False, error_code="INVALID_SETUP_STATE",
                                         error_message="Your setup session expired. Please start again.")
        # The row lock serializes completion and code reissuance. Consumption,
        # credential replacement, and revoking old sessions commit together.
        savepoint = db.session.begin_nested()
        try:
            from app.utils.auth_username import build_hashed_username_fields
            _, user.username_hash, user.username_lookup_hash = build_hashed_username_fields(username)
            user.pin_hash = pin_hash
            user.passphrase_hash = passphrase_hash
            user.reset_code = None
            user.reset_code_generated_at = None
            user.reset_code_expires_at = None
            user.recovery_setup_nonce_hash = None
            user.recovery_setup_expires_at = None
            user.current_session_nonce = secrets.token_hex(32)
            db.session.flush()
            savepoint.commit()
        except IntegrityError:
            savepoint.rollback()
            return CredentialSetupResult(
                success=False, error_code="USERNAME_TAKEN",
                error_message="That username is already taken. Please go back and choose another word.",
            )

    else:
        from app.services.identity_service import lock_claim_target
        # FEAT-IDEN-002 §II.2. Resolve the immutable class from the onboarding
        # reference only. The scoped locked read supplies all claim authority.
        located = db.session.get(Seat, seat_id) if seat_id is not None else None
        seat = lock_claim_target(seat_id, claim_generation, class_id=located.class_id) if located else None
        if seat is None:
            return CredentialSetupResult(
                success=False, error_code="INVALID_SEAT_STATE",
                error_message="Invalid setup state. Please start over.",
            )
        _, binding = student_setup.scope(seat, None)
        if not student_setup.completion_is_valid(setup_token, binding, setup_generation, username):
            return CredentialSetupResult(success=False, error_code="INVALID_SETUP_STATE",
                                         error_message="Your setup session expired. Please start again.")
        # New claim path: create User and bind seat atomically.
        # Use savepoint so IntegrityError doesn't poison the FEATContext transaction.
        savepoint = db.session.begin_nested()
        try:
            user = create_student_user_for_seat(
                seat, username=username, pin=pin, passphrase=passphrase,
            )
            savepoint.commit()
        except IntegrityError:
            savepoint.rollback()
            return CredentialSetupResult(
                success=False,
                error_code="USERNAME_TAKEN",
                error_message="That username is already taken. Please go back and choose another word.",
            )

    db.session.flush()
    if user_id is None:
        record_goals_met(seat.class_id)  # a returning contributor counts again
    from app.services.student_setup import forget_owner
    forget_owner(f'user:{user.id}' if user_id is not None else f'seat:{seat_id}')
    return CredentialSetupResult(success=True, user_id=user.id)


# ---------------------------------------------------------------------------
# FEAT-IDEN-003: Teacher Reset Code Generation
# ---------------------------------------------------------------------------

@requires_feat_context("FEAT-IDEN-003")
def generate_teacher_reset_code(
    *,
    canonical_context: CanonicalContext,
    seat_id: int,
    correlation_id: str,
    idempotency_key: str, principal=None,
) -> ResetCodeResult:
    """
    FEAT-IDEN-003: a teacher issues a reset code for a claimed student seat.

    The seat must belong to the request's active class (INV-ARC-004 §V.1), and
    the actor must hold the teacher seat in that class and own it
    (DOM-IDEN-002 §IX Step 1, FEAT-IDEN-003 §III.A). Recovery itself stays
    user-owned: the code is issued on the student's ``users`` row by the
    Identity command ``issue_student_recovery_code``, which overwrites any
    earlier code (single active code). This is the only issuance path; roster
    editing (FEAT-IDEN-006) no longer issues codes.

    Error messages do not reveal whether a seat outside the active class exists.
    """
    ctx = canonical_context
    if not ctx or ctx.actor_role != "teacher" or not ctx.class_id or not ctx.seat_id:
        return ResetCodeResult(
            success=False, error_code="UNAUTHORIZED",
            error_message="You do not have permission to recover accounts in this class.",
        )

    # §III.A Step 1: a claimed student seat in the active class. A seat in any
    # other class, including another class this teacher owns, reads as absent.
    seat = Seat.query.filter_by(id=seat_id, class_id=ctx.class_id, role="student").first()
    if seat is None:
        return ResetCodeResult(
            success=False, error_code="STUDENT_SEAT_NOT_FOUND",
            error_message="Student seat not found.",
        )
    # Claimed means both halves of DOM-IDEN-002's claimed state.
    if seat.claimed_at is None or seat.user_id is None:
        return ResetCodeResult(
            success=False, error_code="INVALID_SEAT_STATE",
            error_message="This student has not completed account setup yet.",
        )

    # §III.A Step 3: the actor's own teacher seat in this class, on a class the
    # actor owns.
    teacher_seat = Seat.query.filter_by(
        id=ctx.seat_id, user_id=ctx.user_id, class_id=ctx.class_id, role="teacher",
    ).first()
    classroom = get_class_economy(ctx.class_id)
    if teacher_seat is None or classroom is None or classroom.teacher_user_id != ctx.user_id:
        return ResetCodeResult(
            success=False, error_code="UNAUTHORIZED",
            error_message="You do not have permission to recover accounts in this class.",
        )

    # §III.A Step 2 is enforced by the issuer, which locks and loads only a
    # users row whose role is student.
    from app.services.student_recovery import issue_student_recovery_code
    original = (seat.user_id, seat.claim_generation)
    locked = _lock_membership(ctx, target_id=seat_id, principal=principal)
    seat = locked.get(seat_id)
    student = lock_principal(original[0], "student") if seat else None
    if (not seat or seat.role != "student" or not seat.claimed_at
            or original != (seat.user_id, seat.claim_generation)
            or not interactive_session_is_current(db.session.get(User, ctx.user_id), principal)):
        return ResetCodeResult(False, error_code="UNAUTHORIZED",
                               error_message="You do not have permission to recover accounts in this class.")
    code = issue_student_recovery_code(student.id) if student else None
    if code is None:
        return ResetCodeResult(
            success=False, error_code="STUDENT_USER_NOT_FOUND",
            error_message="Student account not found.",
        )

    # Never log the code itself (FEAT-IDEN-003 §III.B Step 3).
    logger.info(
        "Reset code generated for seat %s by teacher seat %s",
        seat.public_id, teacher_seat.public_id,
    )

    display_name = seat.identity_profile.full_name if seat.identity_profile else None
    return ResetCodeResult(success=True, code=code, display_name=display_name)



# ---------------------------------------------------------------------------
# FEAT-IDEN-004: Student Recovery Code Validation
# ---------------------------------------------------------------------------

@requires_feat_context("FEAT-IDEN-004")
def validate_recovery_code(
    *,
    reset_code: str,
    correlation_id: str,
    idempotency_key: str,
) -> RecoveryLookupResult:
    """Consume the code once and bind reset authority to the accepting session."""
    matches = (User.query.filter_by(reset_code=reset_code, user_role="student")
               .order_by(User.id).populate_existing().limit(2).with_for_update().all())
    user = matches[0] if len(matches) == 1 else None
    if (not reset_code or not user or not user.reset_code_expires_at
            or not canonical_temporal_resolver(
                SYSTEM_LEVEL_EVALUATION, primitive="later_than",
                candidate=user.reset_code_expires_at,
                reference=canonical_temporal_resolver(
                    SYSTEM_LEVEL_EVALUATION, primitive="current_time").canonical_now_utc,
            ).is_later):
        return RecoveryLookupResult(
            success=False, error_code="INVALID_OR_EXPIRED",
            error_message="Invalid or expired recovery code.",
        )
    nonce = secrets.token_urlsafe(32)
    user.recovery_setup_nonce_hash = _recovery_nonce_hash(nonce)
    # Carry the original ten-minute deadline forward; validation cannot extend it.
    user.recovery_setup_expires_at = user.reset_code_expires_at
    user.reset_code = None
    user.reset_code_generated_at = None
    user.reset_code_expires_at = None
    db.session.flush()
    return RecoveryLookupResult(
        success=True, user_id=user.id, setup_authorization=nonce,
    )


# ---------------------------------------------------------------------------
# FEAT-IDEN-005: Authenticated Class Binding
# ---------------------------------------------------------------------------

@requires_feat_context("FEAT-IDEN-005")
def bind_authenticated_student_to_class(
    *,
    user_id: int,
    join_code: str,
    first_name: str,
    last_name: str,
    dedupe_code: str = "",
    correlation_id: str,
    idempotency_key: str, principal=None,
) -> ClassBindingResult:
    """
    FEAT-IDEN-005: Authenticated student adds a new class.

    Similar to FEAT-IDEN-001 verification but binds an existing User
    (already authenticated) to a new unclaimed Seat in a different class.
    No new User creation — reuses the authenticated principal.
    """
    from app.services.class_configuration_query_service import get_class_economy_by_join_code

    # Step 1: Resolve class
    class_row = get_class_economy_by_join_code(join_code)
    if not class_row:
        return ClassBindingResult(
            success=False,
            error_code="INVALID_JOIN_CODE",
            error_message="Invalid join code or all seats already claimed. Check with your teacher.",
        )

    class_id = class_row.class_id
    # Step 2: Find unclaimed seats (both user_id and claimed_at must be NULL).
    # Locked ascending, before the class row: seat-then-class (INV-LED-015,
    # DOM-LED-001 §VII). Since #1640 widened rent reconciliation's lock set to
    # every seat in the class — claimed or not — this path's seats can overlap
    # a concurrent reconciliation sweep's lock set; locking the class first
    # here (as this did before) completes the same circular wait #1640 closed,
    # with this claim as the other side instead of ledger settlement.
    unclaimed_seats = (
        Seat.query
        .filter(
            Seat.class_id == class_id,
            Seat.claimed_at.is_(None),
            Seat.user_id.is_(None),
        )
        .order_by(Seat.id.asc())
        .populate_existing().with_for_update().all()
    )
    class_row = (ClassEconomy.query.filter_by(class_id=class_id, join_code=class_row.join_code)
                 .populate_existing().with_for_update().one_or_none())
    if class_row is None:
        return ClassBindingResult(False, error_code="INVALID_JOIN_CODE", error_message="Invalid join code.")
    locked_user = lock_principal(user_id, "student")
    if not interactive_session_is_current(locked_user, principal):
        return ClassBindingResult(False, error_code="INVALID_PRINCIPAL", error_message="Sign in again before joining a class.")
    # One Seat per User per Class (DOM-IDEN-005 §VIII). Checked under the class and
    # principal locks, before any write, rather than left to uq_seats_user_class at
    # flush (INV-ARC-000: capability checks precede command execution).
    if Seat.query.filter_by(class_id=class_id, user_id=user_id).first() is not None:
        return ClassBindingResult(False, error_code="ALREADY_IN_CLASS", error_message="You're already in this class.")

    if not unclaimed_seats:
        return ClassBindingResult(
            success=False,
            error_code="NO_UNCLAIMED_SEATS",
            error_message="Invalid join code or all seats already claimed. Check with your teacher.",
        )

    # Step 3: Match by name hashes
    claim_first_hash = hash_claim_name(first_name, class_id=class_row.class_id, field="first")
    claim_last_hash = hash_claim_name(last_name, class_id=class_row.class_id, field="last")

    matched_seats = [
        s for s in unclaimed_seats
        if s.claim_first_name_hash == claim_first_hash
        and s.claim_last_name_hash == claim_last_hash
    ]

    if not matched_seats:
        return ClassBindingResult(
            success=False,
            error_code="INVALID_CREDENTIALS",
            error_message="No matching seat found. Please verify your join code and credentials with your teacher.",
        )

    # Step 4: Deduplication
    if len(matched_seats) == 1:
        matched_seat = matched_seats[0]
    elif not dedupe_code:
        return ClassBindingResult(
            success=False,
            error_code="AMBIGUOUS_IDENTITY",
            error_message="Multiple students in this class share that name. Enter your deduplication code from your teacher.",
        )
    else:
        dedupe_matches = [s for s in matched_seats if s.dedupe_code == dedupe_code]
        if len(dedupe_matches) != 1:
            return ClassBindingResult(
                success=False,
                error_code="INVALID_DEDUPE_CODE",
                error_message="Invalid deduplication code. Check with your teacher.",
            )
        matched_seat = dedupe_matches[0]

    # Step 5: Guard — seat already claimed
    if matched_seat.user_id is not None:
        return ClassBindingResult(
            success=False,
            error_code="SEAT_ALREADY_CLAIMED",
            error_message="This seat is already claimed. Contact your teacher.",
        )

    # Step 6: Bind seat to authenticated user
    matched_seat.user_id = user_id
    matched_seat.claimed_at = canonical_temporal_resolver(
        SYSTEM_LEVEL_EVALUATION, primitive="current_time",
    ).canonical_now_utc
    matched_seat.claim_first_name_hash = None
    matched_seat.claim_last_name_hash = None
    matched_seat.roster_fingerprint = None
    matched_seat.dedupe_code = None

    record_goals_met(class_id)  # a returning contributor counts again

    return ClassBindingResult(success=True, seat_id=matched_seat.id)


CLAIM_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
CLAIM_CODE_LENGTH = 4


def _generate_claim_code(used: set[str]) -> str:
    while True:
        code = "".join(secrets.choice(CLAIM_CODE_ALPHABET) for _ in range(CLAIM_CODE_LENGTH))
        if code not in used:
            used.add(code)
            return code


def _ensure_distinct_claim_codes(*, class_id, first_hash, last_hash, first_name, last_name):
    """Give every unclaimed Seat sharing a claim name its own system-generated code.

    The caller holds the class lock and has flushed the Seats it added or unclaimed.
    A lone unclaimed Seat keeps no code; existing unique codes are never changed.
    """
    seats = (
        Seat.query.filter(
            Seat.class_id == class_id, Seat.role == "student", Seat.user_id.is_(None),
            Seat.claim_first_name_hash == first_hash, Seat.claim_last_name_hash == last_hash,
        ).order_by(Seat.id).populate_existing().all()
    )
    if len(seats) < 2:
        return
    used = {seat.dedupe_code for seat in seats if seat.dedupe_code}
    seen = set()
    for seat in seats:
        if seat.dedupe_code and seat.dedupe_code not in seen:
            seen.add(seat.dedupe_code)
            continue
        seat.dedupe_code = _generate_claim_code(used)
        seen.add(seat.dedupe_code)
        seat.roster_fingerprint = hash_roster_fingerprint(
            class_id=class_id, first_name=first_name, last_name=last_name, dedupe_code=seat.dedupe_code,
        )
    db.session.flush()


#: Messages the roster import and unclaim FEATs raise as ``ValueError`` for the
#: teacher to read. Anything else a ``ValueError`` carries is internal detail.
ROSTER_ACTION_MESSAGES = frozenset({
    "Select a class before importing students.",
    "You cannot import students into this class.",
    "Provide at least one student row.",
    "Each student row must contain first and last names.",
    "Every row needs a first and last name.",
    "Notes must be text.",
    "A class-scoped teacher is required.",
    "Enter a first and last name, each at most 100 characters.",
    "The teacher does not own this class.",
    "This seat is already unclaimed. Refresh the roster.",
    "The seat's claim has changed. Refresh the roster before unclaiming it.",
    "Refresh the roster before unclaiming this seat.",
})


def roster_action_message(error, fallback):
    """Return the vetted teacher-facing message for ``error``, else ``fallback``.

    The message comes from ``ROSTER_ACTION_MESSAGES`` itself, never from the
    exception, so an unexpected ``ValueError`` cannot leak its text to a client.
    """
    text = str(error)
    for message in ROSTER_ACTION_MESSAGES:
        if message == text:
            return message
    return fallback


@requires_feat_context("FEAT-IDEN-006")
def import_student_seats(*, canonical_context, rows, correlation_id, idempotency_key, principal=None):
    """Atomically provision a new seat per row; never infer identity from names.

    Every unclaimed seat sharing a claim name must stay independently claimable,
    so the system (never the teacher) assigns distinct claim codes across the
    batch and any existing unclaimed namesakes that lack one.
    """
    from app.services.classroom_setup import create_roster_student_seat

    ctx = canonical_context
    if not ctx or ctx.actor_role != "teacher" or not ctx.class_id or not ctx.seat_id:
        raise ValueError("Select a class before importing students.")
    teacher = Seat.query.filter_by(
        id=ctx.seat_id, user_id=ctx.user_id, class_id=ctx.class_id, role="teacher"
    ).first()
    classroom = get_class_economy(ctx.class_id)
    if not teacher or not classroom or classroom.teacher_user_id != ctx.user_id:
        raise ValueError("You cannot import students into this class.")
    if not isinstance(rows, list) or not rows:
        raise ValueError("Provide at least one student row.")
    prepared = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Each student row must contain first and last names.")
        first, last, notes = row.get("first_name"), row.get("last_name"), row.get("notes")
        if (
            not isinstance(first, str) or not first.strip()
            or not isinstance(last, str) or not last.strip()
        ):
            raise ValueError("Every row needs a first and last name.")
        if notes is not None and not isinstance(notes, str):
            raise ValueError("Notes must be text.")
        first, last = first.strip(), last.strip()
        prepared.append({
            "first": first, "last": last, "notes": notes,
            "first_hash": hash_claim_name(first, class_id=ctx.class_id, field="first"),
            "last_hash": hash_claim_name(last, class_id=ctx.class_id, field="last"),
        })

    names = {(entry["first_hash"], entry["last_hash"]) for entry in prepared}
    if not _lock_membership(ctx, names=names, principal=principal):
        raise ValueError("You cannot import students into this class.")
    for entry in prepared:
        create_roster_student_seat(
            class_id=ctx.class_id, first_name=entry["first"], last_name=entry["last"],
            notes=entry["notes"], dedupe_code=None,
            claim_first_name_hash=entry["first_hash"],
            claim_last_name_hash=entry["last_hash"],
            roster_fingerprint=hash_roster_fingerprint(
                class_id=ctx.class_id, first_name=entry["first"], last_name=entry["last"],
            ),
        )
    groups = {}
    for entry in prepared:
        groups.setdefault((entry["first_hash"], entry["last_hash"]), entry)
    for (first_hash, last_hash), entry in groups.items():
        _ensure_distinct_claim_codes(class_id=ctx.class_id, first_hash=first_hash, last_hash=last_hash,
                                     first_name=entry["first"], last_name=entry["last"])
    return len(prepared)


@requires_feat_context("FEAT-IDEN-006")
def unclaim_student_seat(*, canonical_context, seat_id, expected_generation,
                         first_name, last_name, correlation_id, idempotency_key, principal=None):
    """Detach a principal; the class-owned Seat and its records survive."""
    from app.utils.student_deletion import delete_user_if_orphaned
    from app.services.recovery_service import invalidate_recovery_participation_for_seat
    ctx = canonical_context
    if not ctx or ctx.actor_role != "teacher" or not ctx.class_id or not ctx.seat_id:
        raise ValueError("A class-scoped teacher is required.")
    if (not isinstance(first_name, str) or not first_name.strip()
            or not isinstance(last_name, str) or not last_name.strip()
            or len(first_name.strip()) > 100 or len(last_name.strip()) > 100):
        raise ValueError("Enter a first and last name, each at most 100 characters.")
    first, last = first_name.strip(), last_name.strip()
    first_hash = hash_claim_name(first, class_id=ctx.class_id, field="first")
    last_hash = hash_claim_name(last, class_id=ctx.class_id, field="last")
    locked = _lock_membership(ctx, target_id=seat_id, names={(first_hash, last_hash)}, principal=principal)
    if not locked:
        raise ValueError("The teacher does not own this class.")
    seat = locked.get(seat_id)
    if seat is None or seat.role != "student":
        raise LookupError("Student seat not found in this class.")
    old_user_id = seat.user_id
    if old_user_id is None:
        raise ValueError("This seat is already unclaimed. Refresh the roster.")
    user = lock_principal(old_user_id, "student")
    if user is None or not interactive_session_is_current(db.session.get(User, ctx.user_id), principal):
        raise ValueError("Refresh the roster before unclaiming this seat.")
    if (seat.user_id != old_user_id or type(expected_generation) is not int
            or seat.claim_generation != expected_generation):
        raise ValueError("The seat's claim has changed. Refresh the roster before unclaiming it.")
    from app.services.student_setup import forget_owner
    forget_owner(f'seat:{seat.id}')
    seat.user_id = None
    seat.claimed_at = None
    seat.claim_generation += 1
    seat.claim_first_name_hash, seat.claim_last_name_hash = first_hash, last_hash
    seat.dedupe_code = None
    seat.roster_fingerprint = hash_roster_fingerprint(class_id=ctx.class_id, first_name=first, last_name=last)
    # The entered names become the display name too, in this same transaction
    # (DOM-IDEN-005 §Explicit Unclaim). An unclaimed seat's roster name and its
    # claim material must name the same person: the teacher reads the roster, the
    # student claims against the hashes, and a seat claimable only under a name
    # the teacher cannot see is unclaimable in practice. Unclaim is the one point
    # at which an unclaimed seat's name may change, and the one operation that
    # asks for names. Notes and every other Seat-owned fact are untouched.
    profile = IdentityProfile.query.filter_by(seat_id=seat.id).with_for_update().one_or_none()
    if profile is not None:
        profile.first_name = first
        profile.last_name = last
    # A previous claimant's teacher-recovery confirmation must not transfer.
    invalidate_recovery_participation_for_seat(seat.id)
    if user.last_active_seat_id == seat.id or user.last_active_class_id == ctx.class_id:
        user.last_active_seat_id = None
        user.last_active_class_id = None
    db.session.flush()
    # Same-name unclaimed seats each get a system-generated code, as on import.
    _ensure_distinct_claim_codes(class_id=ctx.class_id, first_hash=first_hash, last_hash=last_hash,
                                 first_name=first, last_name=last)
    deleted_user = delete_user_if_orphaned(old_user_id)
    record_goals_met(ctx.class_id)  # the students who remain may complete a whole-class goal
    return {"status": "success", "account_deleted": deleted_user,
            "message": "Seat unclaimed. Its records are preserved and it is ready to claim again."}
