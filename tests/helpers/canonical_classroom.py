"""
STOP! READ SPEC-TEST-001 AND SPEC-TEST-002 BEFORE USING THIS HELPER.

Canonical Classroom Setup Helper

Single authoritative path for setting up teacher + class + students in tests.
Implements TEST-IDEN-001: Canonical Test Identities.

Every operation here is a direct call to production code in app/services/ or app/auth.py.
No identity object is constructed by this helper — all artifacts are produced by the
same code paths that production uses.

Usage:

    classroom = provision_classroom("chemistry_p1")
    # DB state is fully set; no session yet.

    login_teacher(client, classroom)
    # Teacher session is live; resolve_canonical_context() will return a valid context.

    login_student(client, classroom.students[0])
    # Student session is live.

All other helpers that construct identity or context (v2_fixtures, class_scope,
admin_context) are superseded by this module for any test that requires canonical
identity setup.
"""

from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from decimal import Decimal

import pytz

from app.extensions import db
from app.feats.base import FEATContext
from app.hash_utils import hash_username_lookup, hash_claim_name, hash_roster_fingerprint
from app.models import (
    ClassEconomy,
    IdentityProfile,
    Seat,
    User,
    PayrollSettings,
    RentSettings,
    HallPassSettings,
)
from app.services.classroom_setup import (
    create_class,
    create_student_user_for_seat,
    create_teacher,
)
from tests.helpers import temporal
from app.utils.join_code import generate_join_code
from app.utils.username_generation import build_username
from tests.helpers.canonical_identities import CLASSROOMS, TEACHERS

# The hall-pass destinations a provisioned teacher has saved. Test data only:
# the application has no built-in destination set.
PROVISIONED_HALL_PASS_TYPES = [
    {"pass_name": "Bathroom", "max_queue": 10, "consume_pass": True},
    {"pass_name": "Water Fountain", "max_queue": 10, "consume_pass": True},
    {"pass_name": "Office", "max_queue": 10, "consume_pass": True},
    {"pass_name": "Nurse", "max_queue": 10, "consume_pass": True},
    {"pass_name": "Counselor", "max_queue": 10, "consume_pass": True},
]
from tests.helpers.canonical_session import set_canonical_context


# ---------------------------------------------------------------------------
# Return types
# ---------------------------------------------------------------------------

@dataclass
class ProvisionedStudent:
    user: User
    seat: Seat
    profile: IdentityProfile
    user_id: int
    seat_id: int
    first_name: str
    last_name: str
    chosen_word: str
    username: str       # plaintext; stored here for test login use
    pin: str
    passphrase: str
    class_id: str | None = None


@dataclass
class ProvisionedClassroom:
    economy: ClassEconomy
    class_id: str
    teacher_user: User
    teacher_seat: Seat
    teacher_user_id: int
    teacher_seat_id: int
    students: list[ProvisionedStudent] = field(default_factory=list)

    @property
    def join_code(self) -> str:
        return self.economy.join_code


# ---------------------------------------------------------------------------
# Core provision
# ---------------------------------------------------------------------------

def provision_classroom(classroom_key: str, *, with_payroll_settings: bool = True) -> ProvisionedClassroom:
    """Provision a canonical classroom entirely through production code.

    Creates:
      - Teacher User (role=TEACHER), credential-compliant (160-bit authenticator seed plus one
        activated passkey, SPEC-TEST-001); gate tests make it noncompliant with
        tests/helpers/passkey.py make_passkey_missing / make_totp_noncompliant
      - ClassEconomy (join_code generated, display_name + section from spec)
      - Teacher Seat (role='teacher', bound to class_id)
      - Teacher last_active_class_id / last_active_seat_id set
      - One unclaimed Seat + IdentityProfile per roster row
        (claim_first_name_hash, claim_last_name_hash, roster_fingerprint set)
      - Username built via production build_username(chosen_word, roster_fingerprint)
      - One User (role=STUDENT) per roster row with preset credentials, bound to seat
      - Student last_active_class_id / last_active_seat_id set
      - Default PayrollSettings (pay_rate=$0.50/min, frequency=14 days)
      - Default RentSettings (rent_amount=$50.00, frequency=weekly)
      - Root EconomicEngine seeded by the ClassEconomy after_insert listener
        (single canonical root; policy/interest set later via FEAT-CLASS-005)
      - Default HallPassSettings (queue_enabled=True, queue_limit=10)

    Flushes but does NOT commit. Callers own the transaction boundary
    (the pytest conftest session-scoped transaction rollback handles cleanup).

    Does not touch the Flask session. Call login_teacher() or login_student()
    to establish request context.
    """
    classroom_def = CLASSROOMS[classroom_key]
    teacher_def = TEACHERS[classroom_def["teacher"]]

    join_code = generate_join_code()
    idempotency_key = f"canonical-classroom:provision:{classroom_key}:{join_code}"

    with FEATContext("FEAT-IDEN-001", idempotency_key=idempotency_key):

        # --- Teacher account ---
        # Production signup never retrieves an existing account. Test fixtures
        # may provision multiple classes for one canonical teacher, however;
        # reuse the already-created fixture principal only for that explicit
        # multi-class setup, then create the additional Class Boundary through
        # the normal production service.
        teacher_lookup = hash_username_lookup(teacher_def["username"])
        teacher_user = User.query.filter_by(
            username_lookup_hash=teacher_lookup,
            user_role="teacher",
        ).first()
        if teacher_user is None:
            teacher_user = create_teacher(teacher_def["username"])

        # --- Class (creates teacher Seat + sets last_active pointers) ---
        economy = create_class(
            teacher_user.id,
            join_code=join_code,
            display_name=classroom_def["display_name"],
            section=classroom_def.get("section"),
            # Classes are born timezone-confirmed. Fixtures supply a concrete
            # IANA zone (overridable per-definition) so provisioned classrooms
            # match the production creation invariant.
            class_timezone=classroom_def.get("class_timezone", "America/Los_Angeles"),
        )

        teacher_seat = Seat.query.filter_by(
            user_id=teacher_user.id,
            class_id=economy.class_id,
            role="teacher",
        ).first()

        # --- Roster: unclaimed seats → username generation → credentials ---
        provisioned_students = []
        for row in classroom_def["roster"]:
            seat = _provision_roster_seat(economy.class_id, row)

            # Username is built the same way the create_username route does it:
            # production build_username(chosen_word, roster_fingerprint)
            username = build_username(row["chosen_word"], seat.roster_fingerprint or "")

            student_user = create_student_user_for_seat(
                seat,
                username=username,
                pin=row["pin"],
                passphrase=row["passphrase"],
            )
            profile = IdentityProfile.query.filter_by(seat_id=seat.id).first()
            provisioned_students.append(ProvisionedStudent(
                user=student_user,
                seat=seat,
                profile=profile,
                user_id=student_user.id,
                seat_id=seat.id,
                first_name=row["first_name"],
                last_name=row["last_name"],
                chosen_word=row["chosen_word"],
                username=username,
                pin=row["pin"],
                passphrase=row["passphrase"],
                class_id=economy.class_id,
            ))

        # --- Default settings for newly created classroom ---
        # These are created by default so tests can query them.
        # In production, teachers would configure these via UI.
        # The class's first payroll setting is in force from the moment it is
        # recorded (DOM-CLASS-003 §VII). Every setting anchors a schedule, so
        # the default's first payday is a year out (class-local midnight): no
        # provisioned class is due for automatic payroll unless a test makes it
        # so. A later save on top of it waits for that payday, so a test that
        # needs a save in force at once opts out of the default
        # (``with_payroll_settings=False``) or uses
        # ``class_domain.put_payroll_setting_in_force``.
        if with_payroll_settings:
            settings_recorded_at = temporal.now()
            class_tz = pytz.timezone(economy.class_timezone)
            first_payday = class_tz.localize(datetime.combine(
                (settings_recorded_at.astimezone(class_tz) + timedelta(days=365)).date(), time.min,
            ))
            db.session.add(PayrollSettings(
                class_id=economy.class_id,
                pay_rate=Decimal('0.50'),  # $0.50 per minute
                pay_schedule_type='biweekly',
                first_pay_date=first_payday,
                created_at=settings_recorded_at,
                effective_date=settings_recorded_at,
            ))

        rent_settings = RentSettings(
            class_id=economy.class_id,
            rent_amount=Decimal('50.00'),
            frequency_type="weekly",
        )
        db.session.add(rent_settings)

        # NOTE: The root EconomicEngine is seeded automatically by the
        # ClassEconomy after_insert listener (single canonical root creator).
        # The harness must NOT create a competing root here — doing so produced
        # two previous_version_id=None roots per class and broke version-chain
        # resolution (the engine resolver returned the orphan).
        # Interest/policy values are set post-creation via FEAT-CLASS-005.

        hall_pass_settings = HallPassSettings(
            class_id=economy.class_id,
            max_queue_limit=10,
            pass_type_payload=PROVISIONED_HALL_PASS_TYPES,
        )
        db.session.add(hall_pass_settings)
        db.session.flush()

    # Canonical teachers pass the credential compliance gate (SPEC-TEST-001): a 160-bit
    # authenticator seed and one activated passkey. Gate tests start from the explicit
    # noncompliant helpers in tests/helpers/passkey.py instead.
    from tests.helpers.passkey import ensure_credential_compliance
    ensure_credential_compliance(teacher_user.id)

    # Test-body code outside requests runs in this classroom until it chooses
    # another (tests/helpers/runtime_role.py, app/rls.py).
    # The context provisioning set for itself ends with it.
    from app import rls
    from tests.helpers.runtime_role import set_default_class
    set_default_class(economy.class_id)
    rls.reset(db.session)

    return ProvisionedClassroom(
        economy=economy,
        class_id=economy.class_id,
        teacher_user=teacher_user,
        teacher_seat=teacher_seat,
        teacher_user_id=teacher_user.id,
        teacher_seat_id=teacher_seat.id,
        students=provisioned_students,
    )


# ---------------------------------------------------------------------------
# Session setup
# ---------------------------------------------------------------------------

def login_teacher(client, classroom: ProvisionedClassroom) -> None:
    """Establish a canonical teacher session identical to production admin login.

    Mirrors app/routes/admin.py login():
      - session["user_id"], session["role"] = "admin"
      - session["current_session_nonce"] (validated by before_request)
      - session["login_time"], session["last_activity"]
      - session["admin_auth_username"]
      - user.current_session_nonce, user.last_active_class_id, user.last_active_seat_id (DB)
    """
    # Test-body code after a login works in the logged-in class (runtime_role).
    from app import rls
    from tests.helpers.runtime_role import set_default_class
    set_default_class(classroom.class_id)
    rls.reset(db.session)
    teacher_def = TEACHERS[_teacher_key_for(classroom)]
    user = classroom.teacher_user
    seat = classroom.teacher_seat

    with client.session_transaction() as sess:
        set_canonical_context(
            sess,
            user_id=user.id,
            class_id=classroom.class_id,
            seat_id=seat.id,
            role="teacher",
        )
        sess["role"] = "admin"
        sess["admin_auth_username"] = teacher_def["username"]


def login_student(client, student: ProvisionedStudent) -> None:
    """Establish a canonical student session identical to production student login.

    Mirrors app/routes/student.py login():
      - session["user_id"], session["role"] = "student"
      - session["current_session_nonce"] (validated by before_request)
      - session["login_time"], session["last_activity"]
      - user.current_session_nonce, user.last_active_class_id, user.last_active_seat_id (DB)
    """
    from app import rls
    from tests.helpers.runtime_role import set_default_class
    if student.class_id:
        set_default_class(student.class_id)
        rls.reset(db.session)
    with client.session_transaction() as sess:
        set_canonical_context(
            sess,
            user_id=student.user.id,
            class_id=student.seat.class_id,
            seat_id=student.seat.id,
            role="student",
        )
        sess["role"] = "student"


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _provision_roster_seat(class_id: str, row: dict) -> Seat:
    """Create one unclaimed roster seat with claim hashes and roster_fingerprint set.

    Mirrors the production upload_students route:
      - claim_first_name_hash / claim_last_name_hash enable name-based seat matching
      - roster_fingerprint is used by build_username() to derive the fingerprint_suffix
    """
    first_name = row["first_name"]
    last_name = row["last_name"]

    seat = Seat(
        class_id=class_id,
        role="student",
        claimed_at=None,
        claim_first_name_hash=hash_claim_name(first_name.lower(), class_id=class_id, field="first"),
        claim_last_name_hash=hash_claim_name(last_name.lower(), class_id=class_id, field="last"),
        roster_fingerprint=hash_roster_fingerprint(class_id=class_id, first_name=first_name, last_name=last_name),
        dedupe_code=row.get("dedupe_code"),
    )
    db.session.add(seat)
    db.session.flush()

    profile = IdentityProfile(
        seat_id=seat.id,
        class_id=class_id,
        profile_type="student",
        first_name=first_name,
        last_name=last_name,
        notes=row.get("teacher_note"),
    )
    db.session.add(profile)
    db.session.flush()

    return seat


def _teacher_key_for(classroom: ProvisionedClassroom) -> str:
    """Resolve the TEACHERS key for a provisioned classroom by matching username_lookup_hash."""
    from app.utils.auth_username import build_hashed_username_fields
    for key, teacher_def in TEACHERS.items():
        _, _, lookup_hash = build_hashed_username_fields(teacher_def["username"])
        if classroom.teacher_user.username_lookup_hash == lookup_hash:
            return key
    raise ValueError(f"Could not resolve teacher key for user_id={classroom.teacher_user.id}")
