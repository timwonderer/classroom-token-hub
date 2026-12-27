"""Migration c3f8a1d6b920 goes down and up again, and refuses to erase a Jobs fact.

Each test runs the revision on the real schema inside a transaction that is
rolled back, so the shared test database is untouched.
"""

import importlib.util
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from app.extensions import db
from app.feats.base import FEATContext
from tests.helpers.classroom_initializer import initialize
from tests.helpers.jobs_domain import job_posting, record_job_row
from tests.helpers.ledger import record_ledger_fixture

MIGRATION = "migrations/versions/c3f8a1d6b920_create_jobs_tables.py"
TABLES = {"job_postings", "job_contracts", "job_contract_events", "job_posting_releases"}


@pytest.fixture
def migrated(app):
    path = Path(__file__).resolve().parents[3] / MIGRATION
    spec = importlib.util.spec_from_file_location("jobs_schema_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    db.session.commit()
    connection = db.engine.connect()
    transaction = connection.begin()
    connection.execute(sa.text("SET LOCAL lock_timeout = '10s'"))
    migration.op = Operations(MigrationContext.configure(connection))
    try:
        yield connection, migration
    finally:
        transaction.rollback()
        connection.close()


def _snapshot(connection):
    """Columns, constraints, indexes, triggers and functions, as the catalog holds them."""
    return {name: connection.execute(sa.text(sql)).all() for name, sql in {
        "columns": "SELECT table_name, column_name, data_type, character_maximum_length, is_nullable "
                   "FROM information_schema.columns WHERE table_schema = 'public' ORDER BY 1, 2",
        "constraints": "SELECT conrelid::regclass::text, conname, pg_get_constraintdef(oid) FROM pg_constraint "
                       "WHERE connamespace = 'public'::regnamespace ORDER BY 1, 2",
        "indexes": "SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = 'public' ORDER BY 1",
        "triggers": "SELECT tgrelid::regclass::text, tgname, pg_get_triggerdef(oid) FROM pg_trigger "
                    "WHERE NOT tgisinternal ORDER BY 1, 2",
        "functions": "SELECT proname, prosrc FROM pg_proc WHERE pronamespace = 'public'::regnamespace ORDER BY 1, 2",
    }.items()}


def test_downgrade_removes_everything_and_upgrade_restores_it(migrated):
    connection, migration = migrated
    before = _snapshot(connection)

    migration.downgrade()
    assert not TABLES & set(sa.inspect(connection).get_table_names())
    without = _snapshot(connection)
    assert not any("job" in str(row) for name in ("columns", "triggers", "indexes") for row in without[name]
                   if "job_events" not in str(row))

    migration.upgrade()
    assert _snapshot(connection) == before
    migration.upgrade()  # a second run changes nothing
    assert _snapshot(connection) == before


def test_a_renamed_type_constraint_is_replaced_not_duplicated(migrated):
    connection, migration = migrated
    migration.downgrade()
    connection.execute(sa.text(
        f"ALTER TABLE ledger_transaction RENAME CONSTRAINT {migration.TYPE_CHECK} TO deployed_under_another_name"))
    migration.upgrade()
    listing_types = [c["name"] for c in sa.inspect(connection).get_check_constraints("ledger_transaction")
                     if "'internal_transfer'" in c["sqltext"]]
    assert listing_types == [migration.TYPE_CHECK]


def test_downgrade_refuses_while_a_posting_exists(app, request):
    room = initialize("chemistry_p1", app)
    with FEATContext("FEAT-TEST-SETUP", idempotency_key="jobs:migration"):
        record_job_row(job_posting(room.class_id))
    db.session.commit()
    _, migration = request.getfixturevalue("migrated")
    with pytest.raises(RuntimeError, match="Jobs records exist"):
        migration.downgrade()


def test_downgrade_refuses_while_a_jobs_ledger_row_exists(app, request):
    room = initialize("chemistry_p1", app)
    with FEATContext("FEAT-LED-001", idempotency_key="jobs:migration:ledger"):
        record_ledger_fixture(seat_id=room.students[0].seat.id, class_id=room.class_id, amount=1, type="job_payout")
    db.session.commit()
    _, migration = request.getfixturevalue("migrated")
    with pytest.raises(RuntimeError, match="Jobs records exist"):
        migration.downgrade()


def test_models_and_migration_describe_the_same_tables(app):
    """Columns, uniqueness and index names agree, so neither can drift alone."""
    inspector = sa.inspect(db.engine)
    for table in TABLES:
        model = db.metadata.tables[table]
        assert {c["name"]: c["nullable"] for c in inspector.get_columns(table)} == {
            c.name: c.nullable for c in model.columns}
        uniques = [c for c in model.constraints if isinstance(c, sa.UniqueConstraint)]
        migrated_uniques = {c["name"]: tuple(c["column_names"]) for c in inspector.get_unique_constraints(table)}
        assert sorted(migrated_uniques.values()) == sorted(tuple(c.name for c in u.columns) for u in uniques)
        for unique in uniques:
            if unique.name:
                assert migrated_uniques[unique.name] == tuple(c.name for c in unique.columns)
        assert {c["name"] for c in inspector.get_check_constraints(table)} == {
            c.name for c in model.constraints if isinstance(c, sa.CheckConstraint)}
        named = {i["name"] for i in inspector.get_indexes(table) if not i.get("duplicates_constraint")}
        assert named == {i.name for i in model.indexes}
