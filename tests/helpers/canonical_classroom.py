"""
STOP! READ SPEC-TEST-001 AND SPEC-TEST-002 BEFORE USING THIS HELPER.

Canonical Classroom Setup Helper

Single authoritative path for setting up teacher + class + students in tests.
Implements TEST-IDEN-001: Canonical Test Identities.

Identity is produced by the requests a person's browser sends: teacher signup or
add-class, roster upload, seat claim, username and credential setup, and sign-in.
No identity row or session field is written by this helper.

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

from contextlib import contextmanager
from dataclasses import dataclass, field

from flask import current_app
import html
import re
import secrets

from app.auth import INTENDED_CLASS_HEADER
from app.extensions import db
from app.hash_utils import hash_username_lookup
from app.models import (
    ClassEconomy,
    IdentityProfile,
    Seat,
    User,
    ClassFeature,
    PayrollSettings,
    RentSettings,
    HallPassSettings,
)
from tests.helpers import temporal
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
    teacher_username: str = ""  # plaintext; stored here for test login use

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
      - Root EconomicEngine seeded by the ClassEconomy after_insert listener
        (single canonical root; policy/interest set later via FEAT-CLASS-005)

    No optional feature is on and no rent or hall pass settings exist, as in a class a
    teacher has just created. Tests that need those mark themselves ``preset_classroom``
    (see provision_preset_classrooms); in such a test this returns the classroom the
    test's database already holds instead of provisioning another.

    Provisioning goes through the real pages, so it is committed; a rollback does not undo
    it. Each test starts from its own database (tests/conftest.py).

    Does not touch the Flask session. Call login_teacher() or login_student()
    to establish request context.
    """
    if classroom_key in _PRESET:
        if not with_payroll_settings:
            raise AssertionError("a preset classroom has payroll settings; this test cannot be marked preset_classroom")
        return _preset_classroom(_PRESET[classroom_key])
    classroom_def = CLASSROOMS[classroom_key]
    return _provision(classroom_def, TEACHERS[classroom_def["teacher"]], with_payroll_settings)


# ---------------------------------------------------------------------------
# Preset classrooms: provisioned once per pytest process, cloned per test
# ---------------------------------------------------------------------------

PRESET_FEATURES = ("payroll", "banking", "insurance", "rent", "hall_pass", "store")
PRESET_EXPECTED_WEEKLY_HOURS = "40"

# key -> plain values describing a classroom this test's database already holds.
_PRESET: dict = {}


def start_test(preset: dict | None = None) -> None:
    """Called by the ``app`` fixture for every test: forget the last test's browser and preset."""
    _TEACHER_BROWSERS.clear()
    _PRESET.clear()
    _PRESET.update(preset or {})
    from tests.helpers.passkey import remember_seed
    for record in _PRESET.values():
        remember_seed(record["teacher_user_id"], record["totp_seed"])


def provision_preset_classrooms(classroom_keys) -> dict:
    """Provision canonical classrooms with every feature on, as their teacher would set them up.

    After the ordinary provisioning the teacher saves expected weekly hours (the economic
    engine is not ready without them), turns each feature on at /admin/feature-settings/update,
    saves rent at /admin/rent-settings and hall pass destinations at /api/hall-pass/setup.
    Returns the record conftest keeps with the database template and passes to start_test().
    """
    preset = {}
    for key in classroom_keys:
        classroom = provision_classroom(key)
        class_id = classroom.class_id
        browser = current_app.test_client()
        _sign_in_teacher(browser, classroom.teacher_username, db.session.get(User, classroom.teacher_user_id))
        response = _post(browser, "/admin/economy/update-expected-hours",
                         data={"expected_weekly_hours": PRESET_EXPECTED_WEEKLY_HOURS})
        _expect(response.status_code in (200, 302), "expected weekly hours", response)
        _land(browser, response)
        db.session.rollback()
        for feature in PRESET_FEATURES:
            if feature in ClassFeature.enabled_names_for_class(class_id):
                continue
            db.session.rollback()
            response = _post(browser, "/admin/feature-settings/update", json={"feature": feature, "enabled": True})
            _expect(response.status_code == 200, f"enabling {feature}", response)
        response = _post(browser, "/admin/rent-settings", data={"rent_amount": "50.00", "frequency_type": "weekly"})
        db.session.expire_all()
        _expect(response.status_code == 302 and RentSettings.query.filter_by(class_id=class_id).count() == 1,
                "rent settings", response)
        _land(browser, response)
        response = _post(browser, "/api/hall-pass/setup", json={
            "hall_pass_enabled": True, "max_queue_limit": 10, "pass_type_payload": PROVISIONED_HALL_PASS_TYPES})
        db.session.expire_all()
        _expect(response.status_code == 200 and HallPassSettings.query.filter_by(class_id=class_id).count() == 1,
                "hall pass setup", response)
        db.session.rollback()
        from tests.helpers.passkey import enrolled_seed
        preset[key] = {
            "key": key, "class_id": class_id, "teacher_user_id": classroom.teacher_user_id,
            "teacher_seat_id": classroom.teacher_seat_id,
            "totp_seed": enrolled_seed(classroom.teacher_user_id),
            "students": [
                {"user_id": s.user_id, "seat_id": s.seat_id, "first_name": s.first_name, "last_name": s.last_name,
                 "chosen_word": s.chosen_word, "username": s.username, "pin": s.pin, "passphrase": s.passphrase}
                for s in classroom.students],
        }
    return preset


def _preset_classroom(record: dict) -> ProvisionedClassroom:
    """The classroom a preset database already holds. Its data is reused; no session is."""
    from tests.helpers.passkey import enrolled_seed, hold_seed
    teacher_user = db.session.get(User, record["teacher_user_id"])
    hold_seed(enrolled_seed(teacher_user.id))
    if teacher_user.last_active_class_id != record["class_id"]:
        # A teacher who has just made a class is in it; one with several presets picks this one.
        browser = _signed_in_browser(teacher_user)
        if browser is None:
            browser = current_app.test_client()
            _sign_in_teacher(browser, TEACHERS[CLASSROOMS[record["key"]]["teacher"]]["username"], teacher_user)
        _select_class(browser, teacher_user.id, record["class_id"])
        db.session.expire_all()
        teacher_user = db.session.get(User, record["teacher_user_id"])
    return ProvisionedClassroom(
        economy=db.session.get(ClassEconomy, record["class_id"]),
        class_id=record["class_id"],
        teacher_user=teacher_user,
        teacher_seat=_seat_in(record["class_id"], record["teacher_seat_id"]),
        teacher_user_id=teacher_user.id,
        teacher_seat_id=record["teacher_seat_id"],
        teacher_username=TEACHERS[CLASSROOMS[record["key"]]["teacher"]]["username"],
        students=[ProvisionedStudent(
            user=db.session.get(User, s["user_id"]), seat=_seat_in(record["class_id"], s["seat_id"]),
            profile=_profile_in(record["class_id"], s["seat_id"]), **s)
            for s in record["students"]],
    )


def _provision_custom_classroom(*, teacher_username: str, display_name: str, roster: list[dict],
                               section: str | None = None, class_timezone: str = "America/Los_Angeles",
                               with_payroll_settings: bool = True) -> ProvisionedClassroom:
    """Provision a one-off classroom for a teacher outside the canonical set, through the same pages.

    Called only by classroom_initializer.initialize_custom(), which runs the self-tests on the result.

    For tests that need a teacher who owns exactly one class. Roster rows carry first_name,
    last_name, chosen_word, pin and passphrase, as canonical roster rows do.
    """
    return _provision(
        {"display_name": display_name, "section": section, "class_timezone": class_timezone, "roster": roster},
        {"username": teacher_username}, with_payroll_settings)


def _provision(classroom_def: dict, teacher_def: dict, with_payroll_settings: bool) -> ProvisionedClassroom:
    economy, teacher_user, teacher_seat, teacher_client = _provision_teacher_and_class(
        classroom_def, teacher_def)
    provisioned_students = _provision_roster(teacher_client, economy, classroom_def["roster"])

    class_id = economy.class_id
    # Default settings, saved by the teacher on the pages production offers. The first
    # payday is a year out, so no provisioned class is due for automatic payroll unless
    # a test makes it so; a later save waits for that payday (DOM-CLASS-003 §VII).
    if with_payroll_settings:
        first_payday = temporal.class_date_of(
            temporal.calendar_days_later(temporal.now(), 365, class_id=class_id), class_id)
        response = _post(teacher_client, "/admin/payroll/settings", data={
            "settings_mode": "advanced", "adv_pay_amount": "0.50", "adv_time_unit": "minutes",
            "adv_pay_schedule": "biweekly", "adv_first_pay_date": first_payday.isoformat()})
        db.session.expire_all()
        _expect(response.status_code == 302 and PayrollSettings.query.filter_by(class_id=class_id).count() == 1,
                "payroll settings", response)
        _land(teacher_client, response)
    db.session.expire_all()
    economy = db.session.get(ClassEconomy, class_id)
    teacher_user = db.session.get(User, teacher_user.id)
    teacher_seat = _seat_in(class_id, teacher_seat.id)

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
        teacher_username=teacher_def["username"],
    )


# ---------------------------------------------------------------------------
# Session setup
# ---------------------------------------------------------------------------

def login_teacher(client, classroom: ProvisionedClassroom) -> None:
    """Sign the teacher in through the production sign-in page, in this class.

    POST /admin/login with the username and a current authenticator code, then, if the
    teacher's selected class is not this one, choose it as the teacher would. Always a sign-in of this client's own, unless it is already signed in:
    no session from provisioning or from another browser is carried over.
    """
    user = db.session.get(User, classroom.teacher_user_id)
    if _signed_in_browser(user) is not client:
        _sign_in_teacher(client, classroom.teacher_username, user)
        _TEACHER_BROWSERS[user.id] = client
    _select_class(client, classroom.teacher_user_id, classroom.class_id)
    db.session.expire_all()


def login_student(client, student: ProvisionedStudent) -> None:
    """Sign the student in through the production sign-in page, in this seat's class.

    POST /student/login with the username and passphrase. A student whose selected
    class is another one then switches as the class picker does.
    """
    _let_throttles_lapse()
    response = _post(client, "/student/login", data={
        "username": student.username, "passphrase": student.passphrase})
    _expect(response.status_code == 302 and "/student/login" not in response.headers["Location"],
            "student sign-in", response)
    _land(client, response)
    db.session.expire_all()
    seat = _seat_in(student.seat.class_id, student.seat_id)
    if db.session.get(User, student.user_id).last_active_seat_id != seat.id:
        public_id = db.session.get(ClassEconomy, seat.class_id).class_public_id
        response = _post(client, f"/student/switch-class/{public_id}")
        _expect(response.status_code in (200, 302), "student class selection", response)
        db.session.expire_all()


# ---------------------------------------------------------------------------
# Internal helpers: each step is the request a person's browser would send
# ---------------------------------------------------------------------------

def _seat_in(class_id: str, seat_id: int) -> Seat:
    """A seat read inside its class: classroom-local rows are never fetched by id alone."""
    return Seat.query.filter_by(id=seat_id, class_id=class_id).one()


def _profile_in(class_id: str, seat_id: int) -> IdentityProfile:
    return IdentityProfile.query.filter_by(seat_id=seat_id, class_id=class_id).one()


# Teacher requests a page sends without a class: sign-in and signup, class creation and
# class selection (DOM-IDEN-006 §X.A).
_CLASSLESS_POSTS = ("/admin/login", "/admin/signup", "/admin/create-class", "/admin/current-class",
                    "/admin/select-class-context")


def _post(client, url, *, data=None, json=None, headers=None):
    """POST as a browser does: send the class and, when protection is on, the CSRF token a page carries."""
    headers = dict(headers or {})
    if url.startswith(("/admin", "/api")) and url not in _CLASSLESS_POSTS:
        # The class the teacher's page was rendered for, read from that page. A page with no
        # class states none, and the server refuses the request.
        rendered = re.search(r'name="rendered-class-id" content="([^"]+)"',
                             _get(client, "/admin/feature-settings").get_data(as_text=True))
        if rendered:
            headers[INTENDED_CLASS_HEADER] = rendered.group(1)
    if current_app.config.get("WTF_CSRF_ENABLED", True):
        admin = url.startswith(("/admin", "/api"))
        found = None
        # A signed-in page first (the sign-in page keeps no token for a signed-in session), then the sign-in page.
        for page_url in (("/admin/create-class", "/admin/login") if admin else ("/student/dashboard", "/student/login")):
            page = _get(client, page_url)
            found = page.status_code == 200 and re.search(
                r'name="csrf[-_]token"[^>]*(?:value|content)="([^"]+)"', page.get_data(as_text=True))
            if found:
                break
        if not found:
            raise AssertionError("canonical provisioning: no page carried a CSRF token")
        headers["X-CSRFToken"] = html.unescape(found.group(1))
    with _own_request_state():
        return client.post(url, data=data, json=json, headers=headers)


def _get(client, url):
    with _own_request_state():
        return client.get(url)


@contextmanager
def _own_request_state():
    """Keep a helper request's per-request state out of the test's long-lived app context.

    Tests hold one app context open, so flask.g outlives each request: a cached CSRF token or a
    read-only marker left by a page the helper opened would otherwise leak into the test's own steps.
    """
    from flask import g
    before = dict(g.__dict__)
    try:
        yield
    finally:
        g.__dict__.clear()
        g.__dict__.update(before)


def _land(client, response) -> None:
    """Follow the redirect as a browser does, so the next page a test opens carries no stale notice."""
    if response.status_code == 302:
        _get(client, response.headers["Location"])


def _let_throttles_lapse() -> None:
    """Stand in for the wait between one person's visits.

    Sign-in refuses a repeated authenticator code for two minutes and the claim page
    throttles by address; every simulated person here shares one address and one clock.
    Clearing the counters is the test-time equivalent of waiting. No credential check is skipped.
    It only removes throttling and is called only inside provisioning and sign-in, so a test
    asserting a throttle makes its throttled requests after those (conftest also resets per test).
    """
    from app.extensions import limiter
    limiter.reset()


def _expect(condition: bool, step: str, response) -> None:
    if not condition:
        raise AssertionError(
            f"canonical provisioning: {step} failed ({response.status_code} "
            f"{response.headers.get('Location', '')}): {response.get_data(as_text=True)[:600]}")


# The client the current test signed each teacher in on with login_teacher(). A helper that
# acts as that teacher later in the test (a second class, more roster rows) uses it while the
# session is live, as the teacher would; a new sign-in elsewhere would end the test's session.
# Provisioning's own browsers are never kept here.
_TEACHER_BROWSERS: dict = {}


def _signed_in_browser(user: User):
    browser = _TEACHER_BROWSERS.get(user.id)
    if browser is None:
        return None
    with browser.session_transaction() as sess:
        live = bool(user.current_session_nonce) and sess.get("current_session_nonce") == user.current_session_nonce
    if live and user.current_session_expires_at is not None:
        from app.utils.canonical_temporal_resolver import TemporalResolutionError
        try:
            live = temporal.seconds_between(temporal.now(), user.current_session_expires_at) > 0
        except TemporalResolutionError:  # the resolver refuses an interval that ends before it starts: expired
            live = False
    return browser if live else None


def _select_class(client, user_id, class_id: str) -> None:
    """Put the signed-in teacher in ``class_id``, unless already there.

    A teacher in a class uses the switcher (/admin/current-class). One with no class
    selected, as after deleting it, is refused there and uses the class picker page.
    """
    db.session.expire_all()
    user = db.session.get(User, user_id)
    if user.last_active_class_id == class_id:
        return
    if user.last_active_class_id and user.last_active_seat_id:
        response = _post(client, "/admin/current-class", json={"class_id": class_id})
        _expect(response.status_code == 200, "class selection", response)
        return
    response = _post(client, "/admin/select-class-context", data={"class_id": class_id})
    db.session.expire_all()
    _expect(response.status_code == 302 and db.session.get(User, user_id).last_active_class_id == class_id,
            "class selection", response)
    _land(client, response)


def _sign_in_teacher(client, username: str, user: User) -> None:
    from tests.helpers.passkey import enrolled_seed, hold_seed, totp_code
    hold_seed(enrolled_seed(user.id))
    code = totp_code()
    _let_throttles_lapse()
    response = _post(client, "/admin/login", data={"username": username, "totp_code": code})
    _expect(response.status_code == 302 and "/admin/login" not in response.headers["Location"],
            "teacher sign-in", response)
    _land(client, response)
    _let_throttles_lapse()


def _provision_teacher_and_class(classroom_def: dict, teacher_def: dict):
    """Sign the teacher up with this class, or add the class to the teacher's account.

    A new teacher goes through /admin/signup (class details, username, authenticator
    code), which creates the account and its first class together. A canonical teacher
    who already exists signs in and uses /admin/create-class.
    """
    from flask import current_app
    from tests.helpers.passkey import ensure_credential_compliance, remember_seed, totp_code

    client = current_app.test_client()
    username = teacher_def["username"]
    class_form = {
        "class_display_name": classroom_def["display_name"],
        "section": classroom_def.get("section") or "",
        # Signup always records the teacher's display name: "Alice Teacher" for teacher.alice.
        "first_name": teacher_def.get("first_name", username.rsplit(".", 1)[-1].capitalize()),
        "last_name": teacher_def.get("last_name", "Teacher"),
        "class_timezone": classroom_def.get("class_timezone", "America/Los_Angeles"),
    }
    lookup = hash_username_lookup(username)
    teacher_user = User.query.filter_by(username_lookup_hash=lookup, user_role="teacher").first()
    before = {row.class_id for row in ClassEconomy.query.filter_by(
        teacher_user_id=teacher_user.id)} if teacher_user else set()

    if teacher_user is None:
        response = _post(client, "/admin/signup", data={
            **class_form, "signup_step": "class_setup", "tos_agreed": "true"})
        _expect(response.status_code == 200, "signup class step", response)
        response = _post(client, "/admin/signup", data={"username": username})
        _expect(response.status_code == 200, "signup username step", response)
        # The teacher types the key the page shows into an authenticator app, which ignores spacing and case.
        shown = re.search(r'class="manual-code">([^<]+)<', response.get_data(as_text=True))
        _expect(shown is not None, "signup authenticator step", response)
        secret = "".join(html.unescape(shown.group(1)).split()).upper()
        db.session.rollback()
        for _ in range(2):  # a code that expires as it is typed is refused; the person types the next one
            response = _post(client, "/admin/signup", data={
                "username": username, "totp_code": totp_code(secret), "tos_agreed": "true"})
            # A refused code re-renders the authenticator step (200); only a redirect onward is success.
            if response.status_code == 302 and not response.headers.get("Location", "").endswith("/admin/signup"):
                break
        _expect(response.status_code == 302, "signup completion", response)
        db.session.expire_all()
        teacher_user = User.query.filter_by(username_lookup_hash=lookup, user_role="teacher").first()
        _expect(teacher_user is not None, "signup completion", response)
        remember_seed(teacher_user.id, secret)
        # Passkey enrollment is a browser ceremony; SPEC-TEST-001 §IX names this helper for it.
        ensure_credential_compliance(teacher_user.id)
        db.session.commit()
        _sign_in_teacher(client, username, teacher_user)
    else:
        live = _signed_in_browser(teacher_user)
        if live is None:
            _sign_in_teacher(client, username, teacher_user)
        else:
            client = live
        response = _post(client, "/admin/create-class", data=class_form)
        _expect(response.status_code == 302 and "/admin/login" not in response.headers["Location"],
                "class creation", response)
        _land(client, response)

    db.session.expire_all()
    created = [row for row in ClassEconomy.query.filter_by(teacher_user_id=teacher_user.id)
               if row.class_id not in before]
    if len(created) != 1:
        raise AssertionError(f"canonical provisioning: expected one new class, found {len(created)}")
    economy = created[0]
    teacher_seat = Seat.query.filter_by(
        user_id=teacher_user.id, class_id=economy.class_id, role="teacher").one()
    return economy, teacher_user, teacher_seat, client


def _provision_roster(teacher_client, economy: ClassEconomy, roster: list[dict]) -> list[ProvisionedStudent]:
    """Upload the roster as the teacher, then have each student claim a seat and set credentials."""
    join_code = economy.join_code
    seat_ids = _upload_roster(teacher_client, economy.class_id, roster)
    return [claim_roster_seat(join_code, seat_id, row) for row, seat_id in zip(roster, seat_ids)]


def add_roster_seats(classroom: ProvisionedClassroom, rows: list[dict]) -> list[Seat]:
    """The teacher uploads more roster rows after provisioning. Returns the new, unclaimed seats.

    Rows carry first_name, last_name and optionally teacher_note. Pass a seat and its row to
    claim_roster_seat() to have a student claim it.
    """
    user = db.session.get(User, classroom.teacher_user_id)
    browser = _signed_in_browser(user)
    if browser is None:
        browser = current_app.test_client()
        _sign_in_teacher(browser, classroom.teacher_username, user)
    _select_class(browser, classroom.teacher_user_id, classroom.class_id)
    return [_seat_in(classroom.class_id, seat_id) for seat_id in _upload_roster(browser, classroom.class_id, rows)]


def join_another_class(student: ProvisionedStudent, classroom: ProvisionedClassroom) -> Seat:
    """An existing student joins a second class: the teacher adds them to the roster, they add the class.

    Returns the student's seat in ``classroom``. The student's selected class may move to it,
    as it does in the application; login_student() returns them to the seat it is given.
    """
    seat = add_roster_seats(classroom, [{"first_name": student.first_name, "last_name": student.last_name}])[0]
    seat_id, claim_code, join_code = seat.id, seat.dedupe_code or "", classroom.join_code
    db.session.rollback()
    browser = current_app.test_client()
    login_student(browser, student)
    response = _post(browser, "/student/add-class", data={
        "join_code": join_code, "first_name": student.first_name,
        "last_name": student.last_name, "dedupe_code": claim_code})
    db.session.expire_all()
    seat = _seat_in(classroom.class_id, seat_id)
    _expect(response.status_code == 302 and seat.user_id == student.user_id, "joining another class", response)
    return seat


def _upload_roster(teacher_client, class_id: str, roster: list[dict]) -> list[int]:
    """POST the roster to /admin/upload-students; return the new seat ids in row order."""
    before = {seat.id for seat in Seat.query.filter_by(class_id=class_id, role="student")}
    db.session.rollback()
    response = _post(teacher_client, "/admin/upload-students", json={"students": [
        {"first_name": row["first_name"], "last_name": row["last_name"], "notes": row.get("teacher_note")}
        for row in roster]})
    _expect(response.status_code == 200 and response.get_json().get("created") == len(roster),
            "roster upload", response)
    db.session.expire_all()
    seat_ids = [seat.id for seat in Seat.query.filter_by(class_id=class_id, role="student").order_by(Seat.id)
                if seat.id not in before]
    db.session.rollback()
    if len(seat_ids) != len(roster):
        raise AssertionError("canonical provisioning: roster upload created an unexpected seat count")
    return seat_ids


def claim_roster_seat(join_code: str, seat_id: int, row: dict) -> ProvisionedStudent:
    """A student claims the seat and sets a username, PIN and passphrase, page by page.

    Namesakes are told apart by the claim code the application assigned at upload,
    which the teacher reads off the roster page and hands to the student.
    """
    # The join code names the class, as it does for the student; every read below stays inside it.
    class_id = ClassEconomy.query.filter_by(join_code=join_code).one().class_id
    claim_code = _seat_in(class_id, seat_id).dedupe_code or ""
    db.session.rollback()
    _let_throttles_lapse()
    browser = current_app.test_client()
    response = _post(browser, "/student/claim-account", data={
        "join_code": join_code, "first_name": row["first_name"],
        "last_name": row["last_name"], "dedupe_code": claim_code})
    _expect(response.status_code == 302 and "create-username" in response.headers["Location"],
            "seat claim", response)
    response = _post(browser, "/student/create-username", data={"write_in_word": row["chosen_word"]})
    _expect(response.status_code == 302 and "setup-pin-passphrase" in response.headers["Location"],
            "username creation", response)
    # The student copies the username the setup page shows, then types it back.
    page = _get(browser, "/student/setup-pin-passphrase")
    shown = re.search(r'data-generated-username>([^<]+)<', page.get_data(as_text=True))
    _expect(shown is not None, "username display", page)
    username = html.unescape(shown.group(1)).strip()
    page_token = secrets.token_urlsafe(32)
    response = _post(browser, "/student/verify-username", headers={"Accept": "application/json"}, data={
        "retention_page_token": page_token, "saved_username": username})
    _expect(response.status_code == 200 and (response.get_json() or {}).get("verified") is True,
            "username check", response)
    response = _post(browser, "/student/setup-pin-passphrase", data={
        "retention_page_token": page_token, "pin": row["pin"], "passphrase": row["passphrase"]})
    _expect(response.status_code == 302 and "setup-complete" in response.headers["Location"],
            "credential setup", response)
    db.session.expire_all()
    seat = _seat_in(class_id, seat_id)
    student_user = db.session.get(User, seat.user_id)
    _expect(student_user is not None and student_user.last_active_seat_id == seat.id, "seat ownership", response)
    profile = _profile_in(class_id, seat_id)
    return ProvisionedStudent(
        user=student_user, seat=seat, profile=profile, user_id=student_user.id, seat_id=seat.id,
        first_name=row["first_name"], last_name=row["last_name"], chosen_word=row["chosen_word"],
        username=username, pin=row["pin"], passphrase=row["passphrase"],
    )
