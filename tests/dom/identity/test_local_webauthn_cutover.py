"""Clean reset runs once and preserves committed Identity on PostgreSQL."""

import importlib
from uuid import uuid4

import pytest

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import text

from app import db
from tests.helpers.temporal import now


@pytest.mark.schema_owner  # migrations run as the schema owner (RLS plan D3)
def test_legacy_authority_is_reset_and_repeating_preserves_local_authority(app):
    migration = importlib.import_module("migrations.versions.fa23d9ce07a1_local_webauthn_cutover")
    schema = "webauthn_cutover_" + uuid4().hex
    with db.engine.connect() as conn:
        transaction = conn.begin()
        try:
            conn.execute(text(f"CREATE SCHEMA {schema}"))
            conn.execute(text(f"SET LOCAL search_path TO {schema}"))
            for statement in (
                "CREATE TYPE credential_operation_purpose_enum AS ENUM ('passkey_enroll')",
                "CREATE TYPE credential_operation_stage_enum AS ENUM ('authorized', 'completed', 'cancelled')",
                """CREATE TABLE users (
                    id uuid PRIMARY KEY, user_role text NOT NULL, credential_generation int NOT NULL,
                    current_session_nonce text, current_session_started_at timestamptz,
                    current_session_expires_at timestamptz, totp_secret_encrypted text
                )""",
                """CREATE TABLE passkey_credentials (
                    user_id uuid REFERENCES users(id), credential_id text UNIQUE NOT NULL
                )""",
                """CREATE TABLE credential_operations (
                    id uuid PRIMARY KEY, user_id uuid NOT NULL REFERENCES users(id),
                    purpose credential_operation_purpose_enum NOT NULL,
                    stage credential_operation_stage_enum NOT NULL,
                    authorized_generation int NOT NULL
                )""",
            ):
                conn.execute(text(statement))
            conn.execute(text(
                "INSERT INTO users VALUES "
                "('00000000-0000-0000-0000-000000000001', 'teacher', 7, 'legacy-session', "
                ":session_time, :session_time, 'saved-totp'), "
                "('00000000-0000-0000-0000-000000000002', 'teacher', 5, 'keep-session', "
                ":session_time, :session_time, 'other-totp')"
            ), {"session_time": now()})
            conn.execute(text(
                "INSERT INTO passkey_credentials VALUES ('00000000-0000-0000-0000-000000000001', 'legacy-id')"
            ))
            conn.execute(text(
                "INSERT INTO credential_operations VALUES ('00000000-0000-0000-0000-000000000003', "
                "'00000000-0000-0000-0000-000000000001', 'passkey_enroll', 'authorized', 7)"
            ))

            with Operations.context(MigrationContext.configure(conn)):
                migration.upgrade()
                expected = [(8, None, "saved-totp"), (5, "keep-session", "other-totp")]
                users = text("SELECT credential_generation,current_session_nonce,totp_secret_encrypted FROM users ORDER BY id")
                assert conn.execute(users).all() == expected
                assert not conn.execute(text("SELECT credential_id FROM passkey_credentials")).first()
                assert not conn.execute(text("SELECT id FROM credential_operations")).first()
                conn.execute(text("INSERT INTO passkey_credentials VALUES "
                                  "('00000000-0000-0000-0000-000000000001', 'local-id', :key, 0)"),
                             {"key": bytes([1])})
                migration.upgrade()
                assert conn.execute(users).all() == expected
                assert conn.execute(text("SELECT credential_id FROM passkey_credentials")).scalar_one() == "local-id"
        finally:
            transaction.rollback()
