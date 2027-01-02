"""Database-enforced class isolation under the actual restricted runtime role.

The canonical regression for row-level security (RLS plan, Tim's directive §6):
the Dec 11 rent waiver incident, where the waiver history query lost its class
predicate (#1752) and reached every class. The application fix (d49bc201) stays;
these tests prove that the same mistake, run in the database as the runtime role,
returns only the active class.

Three classes, built through production rent paths (tests/test_obligation_reads_class_scoped):

    A  chemistry_p1     teacher_alice
    B  ap_csp_p3        teacher_alice   (same teacher, other class)
    C  biology_block_a  teacher_brian   (other teacher)

The connection here logs in as the runtime role itself, not through SET ROLE, so
the role's own attributes and grants are what is tested.
"""
from __future__ import annotations

import os

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app import rls
from app.extensions import db
from app.models import BillCycle, ObligationAssessment
from app.utils.canonical_temporal_resolver import utc_now
from tests.helpers import runtime_role
from tests.helpers.classroom_initializer import initialize
from tests.test_obligation_reads_class_scoped import CLASSROOMS, KEYS, _populate

# The same three classrooms the class-scoped obligation reads use, with their rent settings saved.
pytestmark = pytest.mark.preset_classroom(*CLASSROOMS.values())


@pytest.fixture
def world(app):
    rooms = {k: initialize(CLASSROOMS[k], app) for k in KEYS}
    now = utc_now()
    bounds = {}
    for key in KEYS:
        # Arrange as a teacher request in that class would: inside the class.
        with rls.class_context(db.session, rooms[key].class_id):
            bounds[key] = _populate(rooms[key], now)
    yield bounds


@pytest.fixture
def runtime_engine(app):
    engine = sa.create_engine(runtime_role.runtime_login_url(os.environ["TEST_DATABASE_URL"]), poolclass=NullPool)
    yield engine
    engine.dispose()


def _incident_query(session):
    """get_rent_waiver_history_for_class as #1752 left it: no class predicate."""
    return (
        session.query(ObligationAssessment, BillCycle)
        .outerjoin(BillCycle, ObligationAssessment.bill_cycle_id == BillCycle.id)
        .filter(ObligationAssessment.obligation_type == "RENT", ObligationAssessment.event_type == "WAIVED")
        .order_by(ObligationAssessment.timestamp.desc())
        .limit(100)
    )


def _in_class(session, class_id):
    rls.set_class_context(session, class_id)


def test_the_connection_is_the_restricted_runtime_role(runtime_engine):
    with runtime_engine.connect() as conn:
        row = conn.execute(sa.text(
            "SELECT current_user, session_user, r.rolsuper, r.rolbypassrls, r.rolcreaterole "
            "FROM pg_roles r WHERE r.rolname = current_user"
        )).one()
        assert row == (runtime_role.RUNTIME_ROLE, runtime_role.RUNTIME_ROLE, False, False, False)
        owned = conn.execute(sa.text(
            "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'public' AND c.relowner = current_user::regrole"
        )).scalar()
        assert owned == 0
        member_of = conn.execute(sa.text(
            "SELECT count(*) FROM pg_auth_members WHERE member = current_user::regrole"
        )).scalar()
        assert member_of == 0


@pytest.mark.parametrize("key", KEYS)
def test_incident_query_without_its_class_filter_returns_only_the_active_class(world, runtime_engine, key):
    with Session(runtime_engine) as session:
        _in_class(session, world[key].class_id)
        rows = _incident_query(session).all()
        notes = {assessment.notes for assessment, _ in rows}
        # The authorized same-class result is present, so an empty answer cannot pass.
        assert notes == {world[key].canary}
        assert {assessment.class_id for assessment, _ in rows} == {world[key].class_id}


def test_unfiltered_student_query_in_class_a_reaches_neither_other_class(world, runtime_engine):
    with Session(runtime_engine) as session:
        _in_class(session, world["A"].class_id)
        seat_classes = {row[0] for row in session.execute(sa.text("SELECT DISTINCT class_id FROM seats"))}
        profile_classes = {row[0] for row in session.execute(sa.text("SELECT DISTINCT class_id FROM identity_profiles"))}
        assert seat_classes == {world["A"].class_id}
        assert profile_classes == {world["A"].class_id}


@pytest.mark.parametrize("other", ("B", "C"))
def test_explicit_query_for_another_class_returns_nothing(world, runtime_engine, other):
    with Session(runtime_engine) as session:
        _in_class(session, world["A"].class_id)
        target = world[other].class_id
        for table in ("seats", "identity_profiles", "assessment_events", "ledger_transaction"):
            count = session.execute(sa.text(f"SELECT count(*) FROM {table} WHERE class_id = :c"), {"c": target}).scalar()
            assert count == 0, table


def test_cross_class_writes_change_nothing(world, runtime_engine):
    victim = world["B"].class_id

    def victim_state():
        with Session(runtime_engine) as session:
            _in_class(session, victim)
            return (
                {row[0] for row in session.execute(sa.text(
                    "SELECT notes FROM assessment_events WHERE event_type = 'WAIVED'"))},
                session.execute(sa.text("SELECT count(*) FROM identity_profiles")).scalar(),
                session.execute(sa.text("SELECT count(*) FROM class_features")).scalar(),
            )

    before = victim_state()
    assert before[0] == {world["B"].canary} and before[1] > 0
    with Session(runtime_engine) as session:
        _in_class(session, world["A"].class_id)
        updated = session.execute(sa.text(
            "UPDATE assessment_events SET notes = 'tampered' WHERE class_id = :c"), {"c": victim}).rowcount
        deleted = session.execute(sa.text(
            "DELETE FROM identity_profiles WHERE class_id = :c"), {"c": victim}).rowcount
        assert (updated, deleted) == (0, 0)
        with pytest.raises(sa.exc.ProgrammingError, match="row-level security"):
            session.execute(sa.text(
                "INSERT INTO class_features (class_id, feature, effective_at, created_at) "
                "VALUES (:c, 'store', now(), now())"), {"c": victim})
        session.rollback()
    assert victim_state() == before


@pytest.mark.parametrize("value", (None, "", "00000000-0000-0000-0000-000000000000", "not-a-class"))
def test_missing_or_invalid_context_exposes_nothing(world, runtime_engine, value):
    with Session(runtime_engine) as session:
        _in_class(session, value)
        for table in ("seats", "identity_profiles", "assessment_events", "classes", "ledger_transaction"):
            assert session.execute(sa.text(f"SELECT count(*) FROM {table}")).scalar() == 0, table


def test_a_later_transaction_inherits_no_context(world, runtime_engine):
    with runtime_engine.connect() as conn:
        with conn.begin():
            conn.execute(sa.text("SELECT set_config('app.class_id', :c, true)"), {"c": world["A"].class_id})
            assert conn.execute(sa.text("SELECT count(*) FROM seats")).scalar() > 0
        with conn.begin():
            assert conn.execute(sa.text("SELECT count(*) FROM seats")).scalar() == 0
        # A rolled-back transaction leaves nothing behind either.
        trans = conn.begin()
        conn.execute(sa.text("SELECT set_config('app.class_id', :c, true)"), {"c": world["A"].class_id})
        trans.rollback()
        with conn.begin():
            assert conn.execute(sa.text("SELECT count(*) FROM seats")).scalar() == 0


def test_the_application_session_carries_context_per_transaction(world, app):
    """The app's own session (runtime role through the harness) applies the class at
    every transaction start and forgets it at reset, as a request boundary does."""
    runtime_role.clear_default_class()
    runtime_role.disable_observer()
    with app.app_context():
        rls.reset(db.session)
        db.session.rollback()
        assert db.session.execute(sa.text("SELECT count(*) FROM seats")).scalar() == 0
        rls.set_class_context(db.session, world["A"].class_id)
        first = db.session.execute(sa.text("SELECT DISTINCT class_id FROM seats")).scalars().all()
        db.session.commit()
        second = db.session.execute(sa.text("SELECT DISTINCT class_id FROM seats")).scalars().all()
        assert first == second == [world["A"].class_id]
        rls.set_class_context(db.session, world["C"].class_id)
        assert db.session.execute(sa.text("SELECT DISTINCT class_id FROM seats")).scalars().all() == [world["C"].class_id]
        rls.reset(db.session)
        db.session.commit()
        assert db.session.execute(sa.text("SELECT count(*) FROM seats")).scalar() == 0


def test_leaving_system_scope_restores_the_database_setting_in_the_same_transaction(world, app):
    with app.app_context():
        rls.reset(db.session)
        rls.set_class_context(db.session, world["A"].class_id)
        db.session.execute(sa.text("SELECT 1"))  # open the transaction
        with rls.system_scope(db.session, rls.SystemOperation.AUDIT_VERIFICATION):
            spanning = set(db.session.execute(sa.text("SELECT DISTINCT class_id FROM seats")).scalars())
            assert spanning == {world[k].class_id for k in KEYS}
        assert db.session.execute(sa.text("SELECT current_setting('app.rls_scope', true)")).scalar() == ""
        after = set(db.session.execute(sa.text("SELECT DISTINCT class_id FROM seats")).scalars())
        assert after == {world["A"].class_id}
        db.session.rollback()
        rls.reset(db.session)


def test_system_scope_never_widens_writes(world, app):
    with app.app_context():
        rls.reset(db.session)
        rls.set_class_context(db.session, world["A"].class_id)
        with rls.system_scope(db.session, rls.SystemOperation.AUDIT_VERIFICATION):
            updated = db.session.execute(sa.text(
                "UPDATE assessment_events SET notes = 'tampered' WHERE class_id = :c"),
                {"c": world["B"].class_id}).rowcount
            assert updated == 0
            with pytest.raises(sa.exc.ProgrammingError, match="row-level security"):
                db.session.execute(sa.text(
                    "INSERT INTO class_features (class_id, feature, effective_at, created_at) "
                    "VALUES (:c, 'store', now(), now())"), {"c": world["B"].class_id})
            db.session.rollback()
        rls.reset(db.session)


def test_a_scope_left_under_another_savepoint_is_refused(world, app):
    with app.app_context():
        rls.reset(db.session)
        rls.set_class_context(db.session, world["A"].class_id)
        db.session.execute(sa.text("SELECT 1"))
        scope = rls.system_scope(db.session, rls.SystemOperation.AUDIT_VERIFICATION)
        scope.__enter__()
        db.session.begin_nested()
        with pytest.raises(rls.RLSContextError):
            scope.__exit__(None, None, None)
        db.session.rollback()
        rls.reset(db.session)
        db.session.rollback()


def test_a_block_that_cannot_start_leaves_the_previous_class(world, app):
    """On an aborted transaction, entering a class block fails at once and the session
    keeps the class it had; nothing of the other class is left in memory."""
    with app.app_context():
        rls.reset(db.session)
        rls.set_class_context(db.session, world["A"].class_id)
        with pytest.raises(sa.exc.DBAPIError):
            db.session.execute(sa.text("SELECT 1/0"))
        with pytest.raises(sa.exc.DBAPIError), rls.class_context(db.session, world["B"].class_id):
            pass  # never reached
        assert rls.current(db.session, rls.CLASS_ID) == world["A"].class_id
        db.session.rollback()
        seen = set(db.session.execute(sa.text("SELECT DISTINCT class_id FROM seats")).scalars())
        assert seen == {world["A"].class_id}
        db.session.rollback()
        rls.reset(db.session)


def test_the_public_id_lookup_returns_only_a_class_id(world, runtime_engine):
    """Account setup finds its class again from the class public id with no class
    active. The lookup answers the id and nothing more: no class row becomes visible."""
    from app.models import ClassEconomy

    with rls.class_context(db.session, world["A"].class_id):
        public_id = db.session.get(ClassEconomy, world["A"].class_id).class_public_id
    with Session(runtime_engine) as session:
        _in_class(session, None)
        assert rls.class_id_for_public_id(session, public_id) == world["A"].class_id
        assert rls.class_id_for_public_id(session, "no-such-class") is None
        for table in ("classes", "seats", "identity_profiles"):
            assert session.execute(sa.text(f"SELECT count(*) FROM {table}")).scalar() == 0, table
