# SPEC-TEST-001: Canonical Test Initializer

| Reference Number | Version | Effective Date | Supersedes | Authority Level     |
|------------------|---------|----------------|------------|---------------------|
| SPEC-TEST-001    | 1.5     | 2026-12-31     | 1.4        | Implementation Spec |

---

## I. Purpose

This document is the developer guide for the canonical test initializer. It covers which function to call, what the returned objects contain, how the initializer provisions a classroom, how to use it in a test, and how to migrate tests that use the superseded helpers. It also states which test instrumentation is permitted around the application under test (§XI).

For the authoritative definition of what scenarios exist and why, see [`SPEC-TEST-002`](SPEC-TEST-002_CANONICAL_TEST_IDENTITIES.md).

---

## II. Source Files

| File | Role |
| --- | --- |
| `tests/helpers/classroom_initializer.py` | Public API: the only legal entry point. Runs the self-tests on everything it returns |
| `tests/helpers/canonical_classroom.py` | Provisions a classroom by sending the requests a person's browser sends to the application's real pages: teacher signup or add-class, roster upload, seat claim, username and credential setup, sign-in. It writes no identity row and no session field |
| `tests/helpers/canonical_identities.py` | Input data (teacher usernames, classroom definitions, roster rows) |
| `tests/conftest.py` | Builds the two template databases and gives each test a clone (§IV.A) |

`tests/helpers/canonical_session.py` (`set_canonical_context`) is superseded (`SPEC-TEST-002` §X). The initializer does not use it: `login_teacher` and `login_student` sign in on the production sign-in pages. A test that still calls it is deferred remediation, not a permitted pattern.

---

## III. Choosing a Scenario

| Key | Teacher | When to use |
| --- | --- | --- |
| `chemistry_p1` | `teacher.alice` | Default. Most tests — attendance, payroll, ledger, store, obligations, feature flags. |
| `ap_csp_p3` | `teacher.alice` | When you need a second standard class owned by the same teacher. |
| `biology_block_a` | `teacher.brian` | When you need a class owned by a different teacher. |
| `duplicate_names` | `teacher.carmen` | When testing claim disambiguation (two students share a full name). |
| `unicode` | `teacher.daniel` | When testing encoding, hashing, or rendering of non-ASCII names. |

---

## IV. Choosing a Function

| Function | Session established | Use when |
| --- | --- | --- |
| `initialize_as_student(key, client, app, student_index=0)` | Student | Test makes HTTP requests as a student |
| `initialize_as_teacher(key, client, app)` | Teacher | Test makes HTTP requests as a teacher/admin |
| `initialize(key, app)` | None | Test exercises services or models directly |
| `initialize_custom(app, teacher_username=…, display_name=…, roster=…, section=None, client=None)` | Teacher, when `client` is given | Test needs a one-off teacher and class outside the canonical scenarios (§VIII) |

All four run the DB self-test. The session variants also run the nonce and context self-tests; `initialize_custom` runs them when it is given a `client`. If any check fails the test aborts via `pytest.fail()` before your first assertion runs. A custom scenario is not a second initialization authority: it is provisioned through the same pages and held to the same checks.

A session is established by signing in: the teacher on `/admin/login` with a username and a current authenticator code, the student on `/student/login` with a username and passphrase. Every test signs in afresh. Provisioned classroom data may be reused (§IV.A); an authenticated session never is.

`initialize` and `initialize_as_teacher` accept `with_payroll_settings=False` for a test that needs a class whose teacher has not yet saved payroll settings.

### IV.A The two template databases

A pytest process builds each template once and gives every test its own clone.

| Template | Holds | A test gets it |
| --- | --- | --- |
| Migrated | The schema, from the real migration chain. No classroom | By default |
| Preset | The migrated schema, plus the named canonical classrooms provisioned through the real pages, with payroll, banking, insurance, rent, hall pass and store switched on and rent and hall pass settings saved by the teacher on their pages | When marked `@pytest.mark.preset_classroom(*keys)` (default `chemistry_p1`) |

A classroom provisioned without the marker is as a teacher has just created it: no optional feature is on and no rent or hall pass settings exist. A test that needs those marks itself `preset_classroom` and names every classroom key that needs them; a marker with no key presets `chemistry_p1` only. For a named key the initializer returns the classroom the test's database already holds instead of provisioning another, and runs the same self-tests on it. A key the marker does not name is provisioned as newly created, beside the preset ones. A preset classroom always has payroll settings, so `with_payroll_settings=False` is refused for a named key.

A test that needs a feature on, or its settings saved, uses the preset or has the teacher do it on the feature's page. It does not insert the feature or settings row.

---

## V. Return Value Reference

### `ProvisionedClassroom`

Returned by all four functions.

| Attribute | Type | Description |
| --- | --- | --- |
| `class_id` | `str` | UUID — canonical class anchor |
| `join_code` | `str` | Public join code |
| `teacher_user` | `User` | Teacher's User record |
| `teacher_seat` | `Seat` | Teacher's Seat record |
| `teacher_user_id` | `int` | Teacher's `User.id`, as a plain value |
| `teacher_seat_id` | `int` | Teacher's `Seat.id`, as a plain value |
| `teacher_username` | `str` | Plaintext teacher username (for sign-in in tests; never stored in DB) |
| `economy` | `ClassEconomy` | Full ClassEconomy record |
| `students` | `list[ProvisionedStudent]` | All students in roster order |

### `ProvisionedStudent`

Returned alongside `ProvisionedClassroom` by `initialize_as_student`. Also accessible as `classroom.students[n]`.

| Attribute | Type | Description |
| --- | --- | --- |
| `user` | `User` | Student's User record |
| `seat` | `Seat` | Student's Seat record |
| `profile` | `IdentityProfile` | Student's IdentityProfile record |
| `user_id` | `int` | Student's `User.id`, as a plain value |
| `seat_id` | `int` | Student's `Seat.id`, as a plain value |
| `first_name` | `str` | Plaintext first name |
| `last_name` | `str` | Plaintext last name |
| `chosen_word` | `str` | The word used to build the username |
| `username` | `str` | Plaintext username (generated by production; never stored in DB) |
| `pin` | `str` | Plaintext PIN (for tap auth in tests) |
| `passphrase` | `str` | Plaintext passphrase (for sign-in and recovery flow tests) |

---

## VI. Usage Examples

### Student HTTP test

```python
from tests.helpers.classroom_initializer import initialize_as_student

def test_student_can_view_dashboard(client, app):
    classroom, student = initialize_as_student("chemistry_p1", client, app)
    # Session is live: it carries the sign-in nonce, from which the server resolves student.user.
    response = client.get("/student/dashboard")
    assert response.status_code == 200
```

### Teacher HTTP test

```python
from tests.helpers.classroom_initializer import initialize_as_teacher

def test_teacher_can_view_roster(client, app):
    classroom = initialize_as_teacher("chemistry_p1", client, app)
    response = client.get("/admin/students")
    assert response.status_code == 200
```

### Service or model test (no session)

```python
from tests.helpers.classroom_initializer import initialize

def test_payroll_calculates_correctly(app):
    classroom = initialize("chemistry_p1", app)
    student = classroom.students[0]
    result = calculate_payroll(seat_id=student.seat.id, class_id=classroom.class_id)
    assert result.amount > 0
```

### Accessing a second student

The session belongs to `student_index=0` by default. Other students on `classroom.students` are DB-verified but have no session; `login_student(other_client, classroom.students[n])` signs one in on a client of their own.

```python
def test_transfer_between_students(client, app):
    classroom, sender = initialize_as_student("chemistry_p1", client, app, student_index=0)
    recipient = classroom.students[1]
    response = client.post("/student/transfer", json={
        "recipient_username": recipient.username,
        "amount": "10.00",
    })
    assert response.status_code == 200
```

### Tap auth using the canonical PIN

```python
def test_tap_in_with_valid_pin(client, app):
    classroom, student = initialize_as_student("chemistry_p1", client, app)
    response = client.post("/api/tap", json={
        "action": "tap_in",
        "period": "A",
        "pin": student.pin,
    })
    assert response.status_code == 200
```

---

## VII. Migration Pattern

Existing tests use `seed_canonical_admin` + `create_class_scope` + `make_student_identity` + `set_canonical_context`. Replace the entire setup block.

### Before

```python
import pyotp
from tests.helpers.v2_fixtures import seed_canonical_admin
from tests.helpers.class_scope import create_class_scope, make_student_identity
from tests.helpers.canonical_session import set_canonical_context
from app.feats.base import FEATContext
from app.extensions import db

def test_something(client, app):
    teacher = seed_canonical_admin("some_teacher", pyotp.random_base32()).user
    with FEATContext("FEAT-IDEN-001", idempotency_key="..."):
        class_row = create_class_scope(teacher_user=teacher, join_code="JOIN-A", section="A")
        student_seat = make_student_identity(
            class_id=class_row.class_id, first_name="Test", last_name="S", pin="0000"
        )
        db.session.flush()
    with client.session_transaction() as sess:
        set_canonical_context(
            sess,
            user_id=student_seat.user_id,
            class_id=class_row.class_id,
            seat_id=student_seat.id,
            role="student",
        )
    # test body ...
```

### After

```python
from tests.helpers.classroom_initializer import initialize_as_student

def test_something(client, app):
    classroom, student = initialize_as_student("chemistry_p1", client, app)
    # test body ...
```

### Property mapping

| Before | After |
| --- | --- |
| `class_row.class_id` | `classroom.class_id` |
| `class_row.join_code` | `classroom.join_code` |
| `student_seat.id` | `student.seat.id` |
| `student_seat.user_id` | `student.user.id` |
| `"0000"` (hardcoded PIN) | `student.pin` |
| `teacher.id` | `classroom.teacher_user.id` |
| `teacher_seat.id` | `classroom.teacher_seat.id` |

### Imports to remove

After full migration, remove from the file:

```python
# Remove these
from tests.helpers.v2_fixtures import seed_canonical_admin
from tests.helpers.class_scope import create_class_scope, make_student_identity
from tests.helpers.canonical_session import set_canonical_context
from app.feats.base import FEATContext
import pyotp
```

---

## VIII. Custom Scenarios

A test that needs more than one canonical scenario provides starts from the initializer and extends the classroom through the helpers below. Each of them does what the person would do in the application, so the result is state the application itself produced. A test does not add `User`, `Seat`, `IdentityProfile` or session state by hand (`SPEC-TEST-002` §IX).

| Need | Use (`tests/helpers/canonical_classroom.py` unless noted) |
| --- | --- |
| A second canonical classroom in the same test | A second `initialize(key, app)` |
| A student enrolled in a second class | `join_another_class(student, classroom)`: the teacher adds them to the roster, the student adds the class |
| More roster rows after provisioning | `add_roster_seats(classroom, rows)`: the teacher uploads them; the seats are unclaimed |
| A student claiming one of those seats | `claim_roster_seat(join_code, seat_id, row)`: claim, then username, PIN and passphrase, page by page |
| A teacher and class outside the canonical set | `classroom_initializer.initialize_custom(...)` (§IV) |

```python
from tests.helpers.classroom_initializer import initialize
from tests.helpers.canonical_classroom import join_another_class, login_student

def test_student_in_two_classes(client, app):
    classroom_a = initialize("chemistry_p1", app)        # DB self-test runs
    classroom_b = initialize("biology_block_a", app)     # second scenario, same self-test

    student = classroom_a.students[0]
    join_another_class(student, classroom_b)             # roster row, then the student adds the class

    login_student(client, student)                       # signs in, in classroom_a
    # test body ...
```

If a test needs a relationship none of these helpers can produce, the helper gains a function that drives the real pages; the test never writes the rows inline.

---

## IX. What the Initializer Covers Automatically

When you call any initializer function, you do not need to write:

| Manual setup replaced | Handled by |
| --- | --- |
| `FEATContext("FEAT-IDEN-001", ...)` wrapper | `provision_classroom()`: the application's own commands run behind the pages it requests |
| `db.session.flush()` | `provision_classroom()`: each request commits as it does in production |
| `set_canonical_context(sess, ...)` | `login_teacher()` / `login_student()`, which sign in on `/admin/login` and `/student/login` |
| Nonce generation and DB write | The production sign-in itself |
| `resolve_canonical_context()` verification | `_assert_canonical_context()` |
| Re-querying entities to verify DB state | `_assert_db_invariants()` |
| Default payroll settings | `provision_classroom()`: the teacher saves them on `/admin/payroll/settings` (omit with `with_payroll_settings=False`) |
| Teacher credential compliance (a 160-bit authenticator seed and one activated passkey) | `provision_classroom()`: the authenticator key is the one the signup page shows the teacher, read from that page and remembered as the teacher's authenticator would; every later sign-in uses the remembered key. `ensure_credential_compliance()` records the passkey, which needs a physical authenticator no test client has |

A provisioned teacher is **credential-compliant by default**, because the credential compliance gate
(`DOM-IDEN-003` §VII.A) would otherwise refuse every teacher route. A test of the gate, or of anything that
depends on a noncompliant principal, starts from the provisioned classroom and then makes the teacher
noncompliant explicitly, with `tests/helpers/passkey.py`: `make_passkey_missing(user_id)` (the
`PASSKEY_MISSING` state) or `make_totp_noncompliant(user_id)` (an activated passkey and a seed under the
112-bit floor). A test never edits credential rows by hand to reach those states, and never turns the gate off.
`ensure_credential_compliance(user_id)` supplies *missing* credentials only: it adds a passkey or a compliant seed
where there is none, and it preserves an existing seed, including a short one the test set up. A principal made
noncompliant by `make_totp_noncompliant(user_id)` therefore stays `TOTP_NONCOMPLIANT` after
`ensure_credential_compliance(user_id)`; a test that needs that principal compliant again replaces the seed
explicitly with a compliant one.

---

### IX.A Isolation assumptions

Two things the initializer shares across the people it simulates are stated here so a test can rely on them.

- **Authenticator keys.** Each teacher has one key, learned from the enrollment page and remembered for the life of the pytest process; the preset database carries it with the classroom. The initializer never reads a key from server storage, so a page that showed a different key than the one stored would fail provisioning. A test that changes a teacher's key does so through `tests/helpers/passkey.py`, which keeps the remembered key in step.
- **Throttles.** Every simulated person shares one address and one clock, so provisioning and sign-in clear the rate limiter where a real person would have waited. Clearing can only remove throttling; no credential check is skipped. It happens only inside provisioning and sign-in, and the limiter is also cleared before and after each test. A test that asserts a throttle makes its throttled requests after provisioning.

---

## X. Time in Tests

A test obtains every temporal value from production time logic, never from its own. `tests/helpers/temporal.py` is the only time tool tests use: each of its functions is one `canonical_temporal_resolver` call (`SPEC-TIME-001`), so a test's "now", "three days later" or "09:00 class time" is the production answer.

| Need | Use |
| --- | --- |
| Pin "now" for the code under test | `temporal.pinned_clock(instant)` (patches the resolver's clock, the one seam `SPEC-TIME-001` §XIII names) |
| The current instant | `temporal.now()` |
| An instant N seconds/minutes/hours away | `temporal.shifted(instant, minutes=…)` |
| N calendar days later, keeping the local clock | `temporal.calendar_days_later(instant, days, class_id=…)` |
| A class-local wall-clock time | `temporal.class_wall_time(class_id, date, hour, minute)` |
| The class-local date of an instant | `temporal.class_date_of(instant, class_id)` |
| A class-local day's bounds | `temporal.class_day_bounds(class_id, date)` |
| Seconds between two instants | `temporal.seconds_between(start, end)` |

A test does not read the wall clock, convert timezones or do date arithmetic itself (`INV-ARC-015` §VII binds tests as well as runtime code). If a test needs something the helper does not offer, the helper gains a function that calls the resolver; the test never writes the logic inline.

## XI. Test Instrumentation

Tests may control the conditions under which the application operates. They must not substitute their own implementation of application behavior.

This section applies the two rules that govern test evidence to the tools a test puts around the application: validation inputs run through the genuine implementation, and no authentication, authorization or cryptographic verification is bypassed to produce evidence (`INV-ARC-017` §V.A.7); identity, session and authentication state are created through production code paths (`SPEC-TEST-002` §IX). It adds no way around either.

### XI.A Permitted instrumentation

| Instrumentation | Condition |
| --- | --- |
| Controlled time | Through the approved time authority only (§X). |
| Synchronization barriers, execution pauses and thread coordination | To make concurrent operations happen in a chosen order, so that a concurrency test does not depend on timing. |
| Isolated test environments and database snapshots | The snapshot is derived from compliant provisioning (§IV.A, `SPEC-TEST-002` §VIII). |
| Observation and measurement | Of what the real application did: its responses, its stored state, its locks and waits. |

### XI.B Limits

Instrumentation must not:

1. alter a business decision or substitute an expected result;
2. manufacture legitimate application state through a prohibited shortcut (`SPEC-TEST-002` §IX);
3. bypass authentication, authorization or canonical context resolution;
4. change the transaction, locking or persistence semantics being tested;
5. introduce test-only behavior into production execution.

A wrapper placed around an application function for timing returns that function's own result unchanged. A test that needs a signed-in person signs that person in; concurrent requests from one authenticated session are a legitimate application scenario and are made as requests, not by handing a command a context the test built.

Concurrency instrumentation that satisfies §XI.A and §XI.B is permitted by this section. It needs no case-by-case exemption.

### XI.C Deliberately constructed impossible state

A test of input that a legitimate interface rejects is an ordinary test and needs no authorization under this section.

Deliberately constructing impossible system state, to verify an invariant that a governing document explicitly requires, is a separate category and is not instrumentation. Each use requires explicit owner authorization. No blanket exception applies. Its justification, recorded with the test, must:

1. identify the governing obligation the test verifies;
2. explain why ordinary application workflows cannot establish the required evidence.

Where deliberately constructed impossible state does not establish a required invariant or documented behavioral contract, an exception must not be granted solely to preserve existing test coverage. The test must be reviewed for replacement or removal, and any associated production logic referred for separate architectural review.

> **Explanatory note (not normative).** The distinction is that of a controlled experiment: the investigator may control the experimental conditions but must not manufacture the phenomenon being measured. Test instrumentation controls conditions. The genuine application produces the observed behavior.

## Revision History

| Version | Date | Change |
| --- | --- | --- |
| 1.5 | 2026-12-31 | §VI: the example no longer says the session holds `user_id`; it carries the session nonce (owner handoff, 2026-12-31). |
| 1.4 | 2026-12-31 | §XI.C corrected and retitled: it governs deliberately constructing impossible system state, with per-use owner authorization and no blanket exception. Input rejected through a legitimate interface is an ordinary test (owner ruling, 2026-12-31). |
| 1.3 | 2026-12-30 | Aligned with the initializer that provisions through the application's real pages: §II (source files; `canonical_session.py` is superseded and unused), §IV (`initialize_custom`; sign-in afresh in every test; §IV.A, the migrated and preset template databases and the `preset_classroom` marker), §V (plain-value ids and the teacher username), §IX.A (isolation assumptions for authenticator keys and throttle resets), §VIII (custom scenarios go through `join_another_class`, `add_roster_seats`, `claim_roster_seat` and `initialize_custom`; no row is added by hand), §IX. §XI added: tests may control the conditions under which the application operates but must not substitute their own implementation of application behavior; permitted instrumentation, its limits, and the separate, owner-authorized category of deliberately invalid input (owner rulings, 2026-12-30). |
| 1.2 | 2026-11-28 | §IX: provisioned teachers are credential-compliant by default (160-bit seed plus one activated passkey); gate tests make a principal noncompliant with the explicit helpers in `tests/helpers/passkey.py` (owner approval, 2026-11-28). |
| 1.1 | 2026-10-24 | §X: time in tests comes from `tests/helpers/temporal.py`, thin wrappers over the production resolver (owner, 2026-10-24). §VIII's example no longer imports `utc_now` from `app.utils.time`, a module that no longer exists. |
| 1.0 | 2026-07-17 | Initial version. |
