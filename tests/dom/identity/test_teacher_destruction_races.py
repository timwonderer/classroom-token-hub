"""FEAT-IDEN-007 concurrency. Each barrier observes a real PostgreSQL wait.

The first command stops *after* its own locking SELECT. Its connection polls
pg_blocking_pids for the other backend. It then runs to completion, including
any remaining locks. An inverted edge thus fails as a database error, and a
missing lock fails the wait assertion. Never treat either as domain denial.
"""
from concurrent.futures import ThreadPoolExecutor
from threading import Event, local
from time import monotonic, sleep
from uuid import uuid4

import pytest
from sqlalchemy import event
from sqlalchemy.exc import NoResultFound

from app import db, rls
from app.feats import identity_feat as identity
from app.feats.base import FEATContext, generate_correlation_id
from app.feats.credential_operations_feat import (
    confirm_totp_replacement, expire_credential_operations,
)
from app.feats.prod import record_attendance_session
from app.feats.teacher_recovery_feat import issue_confirmation
from app.models import (
    AttendanceSession, ClassEconomy, CredentialOperation, PasskeyCredential, Seat, User,
)
from app.services.context_resolver import CanonicalContext
from app.services.credential_lifecycle import CredentialOperationRefused
from app.services.ledger_settlement_service import settle_balances
from app.services.teacher_lifecycle import destroy_stale_teacher
from tests.dom.identity.helpers import (
    prepared_credential_attempt, valid_destruction_gate,
)
from tests.dom.identity.test_teacher_recovery_completion import recovery, rows  # noqa: F401
from tests.dom.identity.test_totp_replacement_routes import _start as start_replacement
from tests.helpers import temporal
from tests.helpers.canonical_classroom import login_student
from tests.helpers.classroom_initializer import initialize, initialize_as_teacher
from tests.helpers.passkey import (
    finish_sign_in, give_totp_seed, record_passkey, start_sign_in, totp_code,
)
from tests.helpers.class_request import class_request
from tests.helpers.destruction import account_gate_phrase


@pytest.fixture(autouse=True)
def pinned():
    with temporal.pinned_clock(temporal.now().replace(microsecond=0)) as now:
        yield now


both_orders = pytest.mark.parametrize("reverse", [False, True], ids=["left-first", "right-first"])


def _race(app, left, right, reverse):
    """Actions are (table whose row lock to pause after, callable)."""
    first, second = (right, left) if reverse else (left, right)
    engine = db.engine
    assert engine.dialect.name == "postgresql"
    db.session.remove()
    ready = Event()
    done = Event()
    worker = local()
    pids = {}
    errors = []
    waited = Event()

    def begin(conn):
        if not hasattr(worker, "index"):
            return
        with conn.connection.cursor() as probe:
            probe.execute("SET LOCAL statement_timeout = '15s'")
            probe.execute("SELECT pg_backend_pid()")
            pids[worker.index] = probe.fetchone()[0]

    def observe(conn, cursor, statement, params, context, many):
        if getattr(worker, "index", None) != 0 or ready.is_set():
            return
        sql = " " + " ".join(statement.lower().replace('"', '').split()) + " "
        table = first[0]
        if isinstance(table, tuple):
            table, target = table
            if isinstance(target, int):
                # A row id: match the bound value itself, not a digit inside a uuid.
                if target not in (params.values() if isinstance(params, dict) else ()):
                    return
            elif str(target).replace("-", "") not in str(params).replace("-", ""):
                return
        locked = " for update " in sql or " for share " in sql or sql.startswith(" delete from ")
        if not locked or f" from {table} " not in sql:
            return
        ready.set()
        until = monotonic() + 10
        with conn.connection.cursor() as probe:
            while monotonic() < until and not done.is_set():
                if 1 in pids:
                    probe.execute("SELECT %s = ANY(pg_blocking_pids(%s))", (pids[0], pids[1]))
                    if probe.fetchone()[0]:
                        waited.set()
                        return
                sleep(0.01)

    def capture_error(ctx):
        error = ctx.original_exception
        errors.append(getattr(error, "sqlstate", None) or getattr(error, "pgcode", "unknown"))

    def run(index, action):
        worker.index = index
        with app.app_context():
            try:
                return action()
            finally:
                if index == 1:
                    done.set()
                db.session.remove()

    listeners = [("begin", begin), ("after_cursor_execute", observe), ("handle_error", capture_error)]
    for name, listener in listeners:
        event.listen(engine, name, listener)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            a = pool.submit(run, 0, first[1])
            if not ready.wait(12):
                a.result(timeout=16)
                pytest.fail(f"first command never locked {first[0]}")
            b = pool.submit(run, 1, second[1])
            results = a.result(timeout=30), b.result(timeout=30)
        assert not errors, f"database errors (SQLSTATE): {errors}"
        assert waited.is_set(), "second backend did not wait for the first command"
        return results[::-1] if reverse else results
    finally:
        for name, listener in listeners:
            event.remove(engine, name, listener)


def _keys():
    return dict(correlation_id=generate_correlation_id(), idempotency_key=f"race:{uuid4().hex}")


def _ctx(room):
    return CanonicalContext(room.teacher_user_id, room.class_id, room.teacher_seat_id, "teacher")


def _retention(room, days=180):
    uid = room.teacher_user_id
    anchor = temporal.shifted(temporal.now(), hours=-24 * days)
    with FEATContext("FEAT-TEST-SETUP", **_keys()):
        user = db.session.get(User, uid)
        user.created_at = anchor
        user.last_signed_in_at = anchor if days == 180 else None
    return "users", lambda: destroy_stale_teacher(user_id=uid, **_keys())


def _removed(room):
    assert db.session.get(User, room.teacher_user_id) is None
    assert db.session.get(ClassEconomy, room.class_id) is None
    assert not Seat.query.filter_by(class_id=room.class_id).count()
    assert not PasskeyCredential.query.filter_by(user_id=room.teacher_user_id).count()
    assert not CredentialOperation.query.filter_by(user_id=room.teacher_user_id).count()


@both_orders
@pytest.mark.parametrize("days", [30, 180])
@pytest.mark.parametrize("method", ["totp", "passkey"])
def test_login_and_cutoff(app, client, days, method, reverse):
    room = initialize("chemistry_p1", app)
    uid = room.teacher_user_id
    give_totp_seed(uid)
    authenticator = record_passkey(uid)
    started = start_sign_in(client, "teacher.alice") if method == "passkey" else None
    purge = _retention(room, days)

    def login():
        if method == "passkey":
            response = finish_sign_in(client, authenticator, started)
        else:
            response = client.post("/admin/login", data=dict(username="teacher.alice", totp_code=totp_code()))
        assert response.status_code < 500
        with client.session_transaction() as session:
            return session.get("user_id") == uid

    signed_in, deleted = _race(app, ("users", login), purge, reverse)
    assert (signed_in, deleted) == (not reverse, reverse)
    if deleted:
        _removed(room)
    else:
        user = db.session.get(User, uid)
        assert user.current_session_nonce and user.last_signed_in_at == temporal.now()


@both_orders
@pytest.mark.parametrize("writer", ["settlement", "attendance"])
def test_later_seat_before_class(app, writer, reverse):
    room = initialize("chemistry_p1", app)
    ctx = _ctx(room)
    target = max(student.seat_id for student in room.students)

    def write():
        try:
            if writer == "settlement":
                with FEATContext("FEAT-LED-003", **_keys()):
                    settle_balances(target, room.class_id)
            else:
                record_attendance_session(ctx=ctx, status="active", target_seat_id=target,
                                          mechanism="teacher", **_keys())
        except NoResultFound:
            if writer != "settlement":
                raise
            return False
        except ValueError as error:
            if "Attendance target seat" not in str(error):
                raise
            return False
        return True

    # Destruction locks the seats one row at a time in id order (each in its class,
    # app/rls.py), so it holds the target seat's lock only once it reaches that row.
    wrote, deleted = _race(app, ("seats", write), (("seats", target), _retention(room)[1]), reverse)
    assert deleted and wrote is not reverse
    _removed(room)
    assert not AttendanceSession.query.filter_by(class_id=room.class_id).count()


def test_expiry_does_not_reenter_principal(app, client, pinned):
    room = initialize_as_teacher("chemistry_p1", client, app)
    assert client.post("/admin/totp/replace/challenge").status_code == 200
    with temporal.pinned_clock(temporal.shifted(pinned, minutes=11)):
        swept, deleted = _race(app, ("credential_operations", expire_credential_operations),
                               ("credential_operations", _retention(room)[1]), False)
    assert deleted and swept["erased"] == 1
    _removed(room)


def _clone(client):
    other = client.application.test_client()
    with client.session_transaction() as source, other.session_transaction() as target:
        target.update(source)
    return other


def _manual(client, room, entry, *, proof=None):
    from tests.helpers.destruction import manual_proof
    ids = [student.seat_id for student in room.students]
    proof = proof or manual_proof(class_request(client, room.class_id), entry, ids)
    if entry == "account":
        payload = dict(request_type="account", **valid_destruction_gate(account_gate_phrase(client)), **proof)

        def execute():
            response = client.post("/admin/account-delete", data=payload)
            assert response.status_code == 302
            return response.location.endswith("/admin/login")
    else:
        if entry == "class":
            path = "/admin/join-code/delete"
            phrase = f"DELETE {room.economy.display_name}".upper()
            payload = dict(**valid_destruction_gate(phrase), **proof)
        else:
            path = "/admin/students/bulk-delete"
            payload = dict(student_ids=ids, **valid_destruction_gate("DELETE TEACHER ACCOUNT"), **proof)

        def execute():
            response = class_request(client, room.class_id).post(path, json=payload)
            assert response.status_code in (200, 400, 403, 409)
            return response.status_code == 200 and response.get_json()["account_deleted"]

    return "users", execute


@both_orders
@pytest.mark.parametrize("entry", ["class", "account"])
def test_confirmed_scope_and_creation(app, client, entry, reverse):
    room = initialize_as_teacher("chemistry_p1", client, app)
    writer = _clone(client)

    def create():
        response = writer.post("/admin/create-class", data=dict(
            class_display_name="Biology", first_name="Alice", last_name="Teacher",
            section="B", class_timezone="America/Los_Angeles"))
        assert response.status_code < 500

    _, deleted = _race(app, ("users", create), _manual(client, room, entry), reverse)
    assert deleted is reverse
    if deleted:
        _removed(room)
    else:
        assert db.session.get(ClassEconomy, room.class_id)
    assert ClassEconomy.query.filter_by(teacher_user_id=room.teacher_user_id).count() == (0 if reverse else 2)


@both_orders
def test_old_manual_proof_and_totp_activation(app, client, pinned, reverse):
    room = initialize_as_teacher("chemistry_p1", client, app)
    uid = room.teacher_user_id
    authenticator = record_passkey(uid)
    staged = start_replacement(client, authenticator)
    assert staged.status_code == 200, staged.get_json()
    seed = staged.get_json()["secret"]
    binding = staged.get_json()["binding"]
    principal = db.session.get(User, uid)
    nonce, generation = principal.current_session_nonce, principal.credential_generation

    def activate():
        try:
            return confirm_totp_replacement(user_id=uid, binding=binding,
                                            session_nonce=nonce, code=totp_code(seed))
        except CredentialOperationRefused as refusal:
            assert refusal.category in {"operation_not_found", "ineligible_principal"}
            return False

    activated, deleted = _race(app, ("users", activate), _manual(client, room, "class"), reverse)
    assert (activated, deleted) == (not reverse, reverse)
    if deleted:
        _removed(room)
    else:
        assert db.session.get(User, uid).credential_generation == generation + 1


def test_duplicate_submission_has_one_success(app, client):
    room = initialize_as_teacher("chemistry_p1", client, app)
    first = _manual(client, room, "class")
    second = _manual(_clone(client), room, "class")
    before = _outcomes()
    assert _race(app, first, second, False) == (True, False)
    assert _outcomes() == before + 1
    _removed(room)


def _unclaim(room, student):
    ctx = _ctx(room)
    generation = student.seat.claim_generation

    def execute():
        try:
            # The teacher's unclaim request is in the seat's class (app/rls.py).
            with rls.class_context(db.session, room.class_id):
                return identity.unclaim_student_seat(
                    canonical_context=ctx, seat_id=student.seat_id, expected_generation=generation,
                    first_name="Fresh", last_name="Claim", **_keys())
        except (LookupError, ValueError):
            if db.session.get(Seat, student.seat_id) is not None:
                raise
            return None
    return "users", execute


def _setup_command(app, command):
    """Run a data-setup FEAT outside pytest's unrelated request context."""
    def execute():
        with app.app_context():
            return command()
    with ThreadPoolExecutor(max_workers=1) as pool:
        result = pool.submit(execute).result(timeout=20)
    db.session.expire_all()
    return result


def _second_membership(app, student, bind):
    b = initialize("biology_block_a", app)
    other = b.students[0]
    assert _setup_command(app, _unclaim(b, other)[1])
    join_code = b.join_code

    def attach():
        return identity.bind_authenticated_student_to_class(
            user_id=student.user_id, join_code=join_code, first_name="Fresh", last_name="Claim",
            **_keys()).success

    if bind:
        assert _setup_command(app, attach)
    return b, attach


def _shared_student(app, *, bind=True):
    a = initialize("chemistry_p1", app)
    b, attach = _second_membership(app, a.students[0], bind)
    return a, b, attach


@both_orders
@pytest.mark.parametrize("bind", [False, True])
def test_cross_teacher_last_seats_and_binding(app, bind, reverse):
    a, b, attach = _shared_student(app, bind=not bind)
    uid = a.students[0].user_id
    target = b.students[0].seat_id
    left = ("users", attach) if bind else _retention(b)
    # Pause on the shared student, not a disjoint teacher or class.
    right = _retention(a)
    if not bind:
        left = (("users", uid), left[1])
    right = (("users", uid), right[1])
    won, deleted = _race(app, left, right, reverse)
    assert deleted
    _removed(a)
    if bind:
        assert won is not reverse
        assert db.session.get(Seat, target).user_id == (uid if won else None)
    else:
        assert won
        _removed(b)
    assert (db.session.get(User, uid) is not None) == (bind and won)


@both_orders
def test_reset_issuance_loses_authority_after_unclaim(app, reverse):
    a, b, _ = _shared_student(app)
    student = a.students[0]
    ctx = _ctx(a)

    def reset():
        with rls.class_context(db.session, a.class_id):  # the teacher's request in class a
            return identity.generate_teacher_reset_code(
                canonical_context=ctx, seat_id=student.seat_id, **_keys()).success

    issued, detached = _race(app, ("users", reset), _unclaim(a, student), reverse)
    assert issued is not reverse
    assert detached and not detached["account_deleted"]
    assert db.session.get(Seat, b.students[0].seat_id).user_id == student.user_id
    assert bool(db.session.get(User, student.user_id).reset_code) == issued


@both_orders
@pytest.mark.parametrize("survives", [False, True])
def test_redeem_under_user_lock_and_removal(app, survives, reverse):
    room = _shared_student(app)[0] if survives else initialize("chemistry_p1", app)
    student = room.students[0]
    def issue_reset():
        with rls.class_context(db.session, room.class_id):  # the teacher's request in that class
            return identity.generate_teacher_reset_code(
                canonical_context=_ctx(room), seat_id=student.seat_id, **_keys())

    reset = _setup_command(app, issue_reset)
    assert reset.success

    def redeem():
        return identity.validate_recovery_code(reset_code=reset.code, **_keys()).success

    redeemed, deleted = _race(app, ("users", redeem),
                              (("users", student.user_id), _retention(room)[1]), reverse)
    assert deleted and redeemed == (survives or not reverse)
    _removed(room)
    user = db.session.get(User, student.user_id)
    if survives:
        assert user and user.recovery_setup_nonce_hash and not user.reset_code
    else:
        assert user is None


@both_orders
@pytest.mark.parametrize("removal", ["unclaim", "owner", "other"])
def test_teacher_recovery_code_and_unclaim(app, recovery, reverse, removal):
    room = recovery.classes[0]
    code = rows(recovery)[0]
    student = next(s for s in room.students if s.seat_id == code.seat_id)

    def issue():
        return bool(issue_confirmation(
            request_id=recovery.id, class_id=room.class_id, code_id=code.id, seat_id=student.seat_id,
            principal_id=student.user_id, passphrase=student.passphrase, **_keys()))

    if removal == "other":
        # Different teachers have independent recovery locks and converge only on the recipient.
        other, _ = _second_membership(app, student, bind=True)
        shared = ("users", student.user_id)
        issued, deleted = _race(app, (shared, issue), (shared, _retention(other)[1]), reverse)
        assert issued and deleted
        _removed(other)
        assert db.session.get(Seat, student.seat_id).user_id == student.user_id
        assert any(row.id == code.id and row.code_hash for row in rows(recovery))
        return
    action = _unclaim(room, student) if removal == "unclaim" else _retention(room)
    issued, detached = _race(app, ("student_recovery_codes", issue), action, reverse)
    assert issued is not reverse and detached
    if removal == "unclaim":
        assert db.session.get(Seat, student.seat_id).user_id is None
    else:
        from app.models import RecoveryRequest
        for owner_class in recovery.classes:
            _removed(owner_class)
        assert db.session.get(RecoveryRequest, recovery.id) is None
    assert code.id not in {item.id for item in rows(recovery)}


@both_orders
@pytest.mark.parametrize("change", ["add", "import", "unclaim", "claim"])
def test_terminal_roster_revalidates_bindings(app, client, change, reverse):
    room = initialize_as_teacher("chemistry_p1", client, app)
    ctx = _ctx(room)
    target = room.students[-1]
    if change == "claim":
        assert _setup_command(app, _unclaim(room, target)[1])
        proof = prepared_credential_attempt(seat_id=target.seat_id, username="fresh-claim-account")
        generation = db.session.get(Seat, target.seat_id).claim_generation

        def mutate():
            return identity.activate_student_credentials(
                seat_id=target.seat_id, user_id=None, claim_generation=generation,
                username="fresh-claim-account", passphrase="new-passphrase7", pin="4826",
                **proof, **_keys()).success
    elif change == "unclaim":
        _, mutate = _unclaim(room, target)
    elif change == "add":
        def mutate():
            return identity.execute_provision_student_seat(
                canonical_context=ctx, class_id=ctx.class_id, first_name="Fresh", last_name="Seat",
                dedupe_code="", has_received_rent_exemption=False, **_keys()).success
    else:
        def mutate():
            try:
                return identity.import_student_seats(
                    canonical_context=ctx, rows=[dict(first_name="Fresh", last_name="Seat")], **_keys())
            except ValueError as error:
                if "cannot import students" not in str(error):
                    raise
                return False

    _, submit = _manual(client, room, "roster")
    pause = "seats" if change == "claim" else "users"
    # Destruction locks seats one row at a time in id order (app/rls.py); it holds
    # the claimed seat's lock once it reaches that row.
    submit_pause = ("seats", target.seat_id) if change == "claim" else pause
    changed, deleted = _race(app, (pause, mutate), (submit_pause, submit), reverse)
    assert bool(changed) is not reverse and deleted is reverse
    if deleted:
        _removed(room)
    else:
        assert db.session.get(User, ctx.user_id)
        roster = Seat.query.filter_by(class_id=room.class_id, role="student")
        assert roster.count() == len(room.students) + int(change in {"add", "import"})
        assert (roster.filter_by(id=target.seat_id).one().user_id is None) == (change == "unclaim")


@both_orders
@pytest.mark.parametrize("mode", ["login", "select"])
def test_student_pointer_and_unclaim(app, client, mode, reverse):
    a, b, _ = _shared_student(app)
    student = a.students[0]
    target = b.students[0]
    if mode == "select":
        login_student(client, student)
    else:
        with FEATContext("FEAT-TEST-SETUP", **_keys()):
            student.user.last_active_class_id = b.class_id
            student.user.last_active_seat_id = target.seat_id

    def select():
        if mode == "select":
            response = client.post("/student/select-class-context", data=dict(class_id=b.class_id))
            assert response.status_code in (302, 403)
            return response.status_code == 302 and response.location.endswith("/student/dashboard")
        response = client.post("/student/login", data=dict(
            username=student.username, passphrase=student.passphrase))
        assert response.status_code < 500
        with client.session_transaction() as session:
            return session.get("user_id") == student.user_id

    _, detach = _unclaim(b, target)
    selected, detached = _race(app, ("seats", select), ("seats", detach), reverse)
    assert selected is not reverse and detached and not detached["account_deleted"]
    user = db.session.get(User, student.user_id)
    assert user.last_active_class_id != b.class_id and user.last_active_seat_id != target.seat_id
    assert db.session.get(Seat, student.seat_id).user_id == student.user_id


def _outcomes():
    """Successful destructions only; failure audits are counted separately."""
    from tests.helpers.destruction import destruction_outcomes
    return sum(kind == "success" for kind, _mode, _category in destruction_outcomes())


@both_orders
def test_independent_teardowns_serialize_only_at_audit_head(app, reverse):
    from app.services.audit_service import LineageState, emit_audit_event, verify_chain
    first = initialize("chemistry_p1", app)
    second = initialize("biology_block_a", app)
    # Do not assume the test database has already bootstrapped a system head.
    with FEATContext("FEAT-TEST-SETUP", **_keys()):
        emit_audit_event("test_probe", uuid4().hex, "INSERT", {"test": True}, actor_type="system")
    before = _outcomes()
    # Each class's own chain is signed first (DOM-OPS-002 §2.6); only the system head is shared.
    left = (("chain_heads", "system"), _retention(first)[1])
    right = (("chain_heads", "system"), _retention(second)[1])
    assert _race(app, left, right, reverse) == (True, True)
    _removed(first)
    _removed(second)
    assert _outcomes() == before + 2
    assert verify_chain("system").state == LineageState.VERIFIED


@pytest.mark.parametrize("expire", [False, True], ids=["still-valid", "expired-proof"])
def test_waiter_independently_authorizes_after_first_audit_failure(app, client, monkeypatch, expire, pinned):
    from app.services import audit_service
    room = initialize_as_teacher("chemistry_p1", client, app)
    before = _outcomes()
    original = audit_service.emit_audit_event
    injected = Event()

    def fail_once(table_name, *args, **kwargs):
        result = original(table_name, *args, **kwargs)
        if table_name == "credential_lifecycle_outcome" and not injected.is_set():
            injected.set()
            if expire:
                clock.now = temporal.shifted(pinned, minutes=3)
                # TOTP values can repeat. Ensure the previously issued proof is actually stale.
                from app.services.credential_lifecycle import evaluate_totp_code
                while evaluate_totp_code(original_user, original_code):
                    clock.now = temporal.shifted(clock.now, minutes=1)
            raise RuntimeError("injected mandatory audit failure")
        return result

    monkeypatch.setattr(audit_service, "emit_audit_event", fail_once)
    from tests.helpers.destruction import manual_proof
    proof = manual_proof(client)
    first = _manual(client, room, "account", proof=proof)
    second = _manual(_clone(client), room, "account", proof=proof)
    original_user = room.teacher_user
    original_code = totp_code()
    nonce = original_user.current_session_nonce
    generation = original_user.credential_generation
    encrypted_seed = original_user.totp_secret_encrypted
    from tests.helpers.destruction import destruction_outcomes
    recorded = len(destruction_outcomes())
    with temporal.movable_clock(pinned) as clock:
        assert _race(app, first, second, False) == (False, not expire)
    assert injected.is_set() and _outcomes() == before + int(not expire)
    # The rolled-back first attempt leaves exactly one separate failure record.
    added = destruction_outcomes()[recorded:]
    assert added.count(("failure", "interactive", "internal")) == 1
    assert len(added) == 1 + int(not expire)
    if expire:
        user = db.session.get(User, room.teacher_user_id)
        assert (user.current_session_nonce, user.credential_generation) == (nonce, generation)
        assert user.totp_secret_encrypted == encrypted_seed
        assert db.session.get(ClassEconomy, room.class_id)
        assert Seat.query.filter_by(class_id=room.class_id).count() == len(room.students) + 1
    else:
        _removed(room)


@both_orders
def test_two_surviving_class_commands_cannot_orphan_the_teacher(app, client, reverse):
    from app.routes.admin import _DeletionScopeChanged, _hard_delete_class_scope
    from app.services.context_resolver import PrincipalContext
    from tests.helpers.destruction import manual_proof

    a = initialize("chemistry_p1", app)
    b = initialize_as_teacher("ap_csp_p3", client, app)
    assert a.teacher_user_id == b.teacher_user_id
    with client.session_transaction() as signed_in:
        principal = PrincipalContext(b.teacher_user_id, "teacher", signed_in["current_session_nonce"])

    def close(room):
        ctx = _ctx(room)
        selected = client.post("/admin/select-class-context", data={"class_id": ctx.class_id})
        assert selected.status_code == 302
        data = {**manual_proof(client, "class"),
                **valid_destruction_gate(f"DELETE {room.economy.display_name}".upper())}

        def execute():
            try:
                with rls.class_context(db.session, room.class_id):  # each request in its own class
                    _hard_delete_class_scope(class_id=ctx.class_id, canonical_context=ctx, **_keys(),
                                             principal=principal, data=data)
            except _DeletionScopeChanged:
                return False
            return True
        return "users", execute

    # The first transaction holds the current selection. The waiting command
    # was confirmed earlier, when its target was still a non-final class.
    if reverse:
        left, right = close(a), close(b)
    else:
        right, left = close(b), close(a)
    assert _race(app, left, right, reverse) == (not reverse, reverse)
    retained = a if reverse else b
    assert db.session.get(User, retained.teacher_user_id)
    assert db.session.get(Seat, retained.teacher_seat_id).user_id == retained.teacher_user_id
    assert ClassEconomy.query.filter_by(teacher_user_id=retained.teacher_user_id).count() == 1
    assert not _outcomes()
