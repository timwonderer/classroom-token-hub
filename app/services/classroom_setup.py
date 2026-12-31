"""Canonical classroom setup service.

Single authoritative path for creating teachers, classes, and students.
Both production routes and tests call these functions — there is no
separate test-only fixture assembly.

Canonical creation order for a class:
  1. user_id (Teacher User) + generated class_id (UUID) → ClassEconomy
     join_code is a user-facing alias bound at creation time; it is ingress/display metadata only.
     display_name / section are display metadata only, never identity anchors.
  2. Seat (seat_id generated, user_id + class_id bound, role='teacher')
  3. optional class-scoped teacher IdentityProfile
  4. User.last_active_class_id = class_id, User.last_active_seat_id = seat_id

All functions flush but do NOT commit. Callers own the transaction boundary.
"""

import secrets
import uuid

import pytz

from app.extensions import db
from app.models import ClassEconomy, IdentityProfile, Seat, User, UserRole
from app.utils.auth_username import build_hashed_username_fields
from app.utils.canonical_temporal_resolver import SYSTEM_LEVEL_EVALUATION, canonical_temporal_resolver


def canonicalize_class_timezone(class_timezone: str | None) -> str:
    """Validate and canonicalize a class timezone at creation.

    Enforces the class-creation invariant: a class is never born
    timezone-less. There is no silent UTC default — a blank/missing value
    fails closed so that a missing timezone cannot acquire authority through
    fallback. An explicit UTC selection is canonicalized to 'Etc/UTC'; any
    other value must be a valid IANA name and persists exactly as given.

    Raises:
        ValueError: if the timezone is blank/missing or not a valid IANA name.
    """
    normalized = (class_timezone or "").strip()
    if not normalized:
        raise ValueError(
            "class_timezone is required: a class cannot be created without a "
            "confirmed timezone"
        )
    if normalized == "UTC":
        normalized = "Etc/UTC"
    if normalized not in pytz.all_timezones_set:
        raise ValueError(f"'{class_timezone}' is not a valid IANA timezone")
    return normalized


# ---------------------------------------------------------------------------
# Teacher
# ---------------------------------------------------------------------------

def create_teacher(username: str, *, totp_secret: str | None = None) -> User:
    """Create a canonical teacher User (role=TEACHER).

    Teacher signup never attaches to an existing account. Username availability
    is checked at the signup boundary and a uniqueness failure is surfaced as
    unavailable rather than converted into account retrieval.

    Returns the flushed User instance. Does NOT create a class or seat —
    call create_class() next to complete the teacher identity.
    """
    from sqlalchemy.exc import IntegrityError
    from app.utils.encryption import normalize_totp_for_storage

    _salt, u_hash, u_lookup = build_hashed_username_fields(username)
    user = User(
        user_role=UserRole.TEACHER,
        username_hash=u_hash,
        username_lookup_hash=u_lookup,
        totp_secret_encrypted=normalize_totp_for_storage(totp_secret) if totp_secret else None,
    )
    try:
        with db.session.begin_nested():
            db.session.add(user)
            db.session.flush()
    except IntegrityError as exc:
        raise ValueError("Username is not available") from exc
    return user


# ---------------------------------------------------------------------------
# Class
# ---------------------------------------------------------------------------

def create_class(
    user_id: int,
    *,
    join_code: str,
    display_name: str | None = None,
    section: str | None = None,
    class_timezone: str | None = None,
    teacher_first_name: str | None = None,
    teacher_last_name: str | None = None, principal=None,
) -> ClassEconomy:
    """Create a class and wire the teacher's canonical context.

    Canonical order:
      1. ClassEconomy (class_id UUID generated, join_code alias bound)
      2. Teacher Seat (seat_id generated, user_id + class_id bound, role='teacher')
      3. User updated: last_active_class_id, last_active_seat_id

    Returns the ClassEconomy instance (economy.class_id is the canonical anchor).

    Raises ValueError (fail-closed) if class_timezone is blank/missing or not a
    valid IANA name — a class is never born timezone-less.
    """
    from app.feats.base import get_active_feat_name
    from app.services.identity_service import interactive_session_is_current, lock_principal

    resolved_timezone = canonicalize_class_timezone(class_timezone)
    teacher = lock_principal(user_id, "teacher")
    if teacher is None:
        raise PermissionError("Teacher authorization changed.")
    if get_active_feat_name() == "FEAT-CLASS-001":
        if not interactive_session_is_current(teacher, principal):
            raise PermissionError("Teacher authorization changed.")
        if teacher.provisioning_expires_at is not None:
            now = canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="current_time")
            if not canonical_temporal_resolver(
                SYSTEM_LEVEL_EVALUATION, primitive="earlier_than",
                candidate=now.canonical_now_utc, reference=teacher.provisioning_expires_at,
            ).is_earlier:
                raise PermissionError("Teacher provisioning expired.")

    class_id = str(uuid.uuid4())

    economy = ClassEconomy(
        class_id=class_id,
        join_code=join_code,
        teacher_user_id=user_id,
        display_name=display_name,
        section=section,
        # Born confirmed: a valid IANA timezone is required at creation.
        class_timezone=resolved_timezone,
    )
    db.session.add(economy)
    db.session.flush()

    teacher_seat = Seat(
        user_id=user_id,
        class_id=class_id,
        role="teacher",
    )
    db.session.add(teacher_seat)
    db.session.flush()

    if teacher_first_name:
        db.session.add(IdentityProfile(
            seat_id=teacher_seat.id,
            class_id=class_id,
            profile_type="teacher",
            first_name=teacher_first_name,
            last_name=teacher_last_name or "",
        ))
        db.session.flush()

    teacher.last_active_class_id = class_id
    teacher.last_active_seat_id = teacher_seat.id
    db.session.flush()

    return economy


# ---------------------------------------------------------------------------
# Student
# ---------------------------------------------------------------------------

def create_student(
    class_id: str,
    *,
    first_name: str,
    last_name: str,
    username: str | None = None,
    pin: str | None = None,
    claimed: bool = True,
) -> tuple[User, Seat, IdentityProfile]:
    """Create a canonical student identity within a class.

    Creates User (role=STUDENT) → Seat (class_id bound, role='student') →
    IdentityProfile (seat_id bound). Updates User.last_active_class_id and
    User.last_active_seat_id.

    Returns (user, seat, profile).
    """
    from app.hash_utils import hash_password

    if username:
        _salt, u_hash, u_lookup = build_hashed_username_fields(username)
    else:
        _token = secrets.token_hex(12)
        u_hash = f"prov_{_token}"
        u_lookup = None

    student = User(
        user_role=UserRole.STUDENT,
        username_hash=u_hash,
        username_lookup_hash=u_lookup,
        pin_hash=hash_password(pin) if pin else None,
    )
    db.session.add(student)
    db.session.flush()

    seat = Seat(
        user_id=student.id,
        class_id=class_id,
        role="student",
        claimed_at=canonical_temporal_resolver(
            SYSTEM_LEVEL_EVALUATION, primitive="current_time"
        ).canonical_now_utc if claimed else None,
    )
    db.session.add(seat)
    db.session.flush()

    profile = IdentityProfile(
        seat_id=seat.id,
        class_id=class_id,
        profile_type="student_claimed" if claimed else "student_unclaimed",
        first_name=first_name,
        last_name=last_name,
    )
    db.session.add(profile)
    db.session.flush()

    student.last_active_class_id = class_id
    student.last_active_seat_id = seat.id
    db.session.flush()

    return student, seat, profile


def create_student_user_for_seat(
    seat: Seat,
    *,
    username: str,
    pin: str,
    passphrase: str,
) -> User:
    """Create the canonical student User and bind it to an already-claimed seat."""
    from app.hash_utils import hash_password

    _salt, u_hash, u_lookup = build_hashed_username_fields(username)
    student = User(
        user_role=UserRole.STUDENT,
        username_hash=u_hash,
        username_lookup_hash=u_lookup,
        pin_hash=hash_password(pin),
        passphrase_hash=hash_password(passphrase),
    )
    db.session.add(student)
    db.session.flush()

    seat.user_id = student.id
    seat.claimed_at = seat.claimed_at or canonical_temporal_resolver(
        SYSTEM_LEVEL_EVALUATION, primitive="current_time"
    ).canonical_now_utc
    seat.claim_first_name_hash = None
    seat.claim_last_name_hash = None
    seat.roster_fingerprint = None
    seat.dedupe_code = None
    student.last_active_class_id = seat.class_id
    student.last_active_seat_id = seat.id
    db.session.flush()
    return student


def create_student_seat_with_profile(
    *,
    class_id: str,
    first_name: str,
    last_name: str,
    notes: str | None = None,
    claimed_at=None,
) -> Seat:
    """Create a canonical student seat and its identity profile."""
    seat = Seat(
        class_id=class_id,
        role="student",
        claimed_at=claimed_at,
    )
    db.session.add(seat)
    db.session.flush()

    _set_claim_hashes(seat, first_name, last_name)

    profile = IdentityProfile(
        seat_id=seat.id,
        class_id=class_id,
        profile_type="student",
        first_name=first_name,
        last_name=last_name,
        notes=notes,
    )
    db.session.add(profile)
    db.session.flush()
    return seat


def _set_claim_hashes(seat: Seat, first_name: str, last_name: str) -> None:
    """Set claim lookup hashes on a seat so the claim flow can match by name."""
    from app.hash_utils import hash_claim_name

    seat.claim_first_name_hash = hash_claim_name(first_name, class_id=seat.class_id, field="first")
    seat.claim_last_name_hash = hash_claim_name(last_name, class_id=seat.class_id, field="last")


def update_or_create_roster_seat(
    *,
    class_id: str,
    first_name: str,
    last_name: str,
    notes: str | None = None,
    existing_seat: Seat | None = None,
) -> Seat:
    """Update an existing roster seat or create a new canonical student seat."""
    if existing_seat:
        profile = IdentityProfile.query.filter_by(seat_id=existing_seat.id).first()
        if profile:
            profile.first_name = first_name
            profile.last_name = last_name
            profile.notes = notes
        else:
            profile = IdentityProfile(
                seat_id=existing_seat.id,
                class_id=class_id,
                profile_type="student",
                first_name=first_name,
                last_name=last_name,
                notes=notes,
            )
            db.session.add(profile)
        db.session.flush()
        return existing_seat

    return create_student_seat_with_profile(
        class_id=class_id,
        first_name=first_name,
        last_name=last_name,
        notes=notes,
    )


def create_roster_student_seat(
    *,
    class_id: str,
    first_name: str,
    last_name: str,
    notes: str | None = None,
    dedupe_code: str | None = None,
    block: str | None = None,
    claim_first_name_hash=None,
    claim_last_name_hash=None,
    roster_fingerprint=None,
    claimed_at=None,
) -> Seat:
    """Create a canonical roster seat for import/edit flows."""
    seat = Seat(
        class_id=class_id,
        role="student",
        claim_first_name_hash=claim_first_name_hash,
        claim_last_name_hash=claim_last_name_hash,
        roster_fingerprint=roster_fingerprint,
        dedupe_code=dedupe_code,
        block=block,
        claimed_at=claimed_at,
    )
    db.session.add(seat)
    db.session.flush()

    profile = IdentityProfile(
        seat_id=seat.id,
        class_id=class_id,
        profile_type="student",
        first_name=first_name,
        last_name=last_name,
        notes=notes,
    )
    db.session.add(profile)
    db.session.flush()
    return seat


def delete_seat_with_profile(seat: Seat) -> None:
    """Delete a seat and its identity profile in canonical order.

    The FEAT wraps this call in ``signed_seat_destruction`` (DOM-OPS-002 §2.6).
    """
    from app.models import ActorRequestTrace, Issue
    from app.utils.student_deletion import lock_seats_for_deletion, prepare_seat_ledger_destruction

    # Hold the seat exclusively first: a ticket written between this cleanup and
    # the seat DELETE would have nothing left to attach to (DOM-SUP-001 §X).
    locked = lock_seats_for_deletion([seat.id], class_id=seat.class_id)
    if not locked or locked[0].role != "student":
        raise ValueError("Only a scoped student Seat may be removed")
    prepare_seat_ledger_destruction(seat.id, class_id=seat.class_id)

    # Support references a seat by public ID only (DOM-SUP-001 §X). An unclaimed
    # seat keeps the tickets and traces of its earlier claimant, so they go here.
    Issue.query.filter(Issue.actor_public_id == seat.public_id).delete(synchronize_session=False)
    ActorRequestTrace.query.filter(
        ActorRequestTrace.actor_public_id == seat.public_id
    ).delete(synchronize_session=False)
    profile = IdentityProfile.query.filter_by(seat_id=seat.id, class_id=seat.class_id).first()
    if profile:
        db.session.delete(profile)
    db.session.delete(seat)
