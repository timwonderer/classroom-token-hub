"""Replace hosted passkey bindings with local WebAuthn credential custody.

Owner-approved clean reset under INV-ARC-019 and SPEC-IDEN-002. Quiesce all
runtime writers before this forward-only revision. No provider state is imported.

Revision ID: fa23d9ce07a1
Revises: e6f0a4b8c2d5
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "fa23d9ce07a1"
down_revision = "e6f0a4b8c2d5"
branch_labels = None
depends_on = None

OPERATIONS = "credential_operations"
PASSKEYS = "passkey_credentials"
SLOT_INDEX = "uq_credential_operations_one_open_per_user"


def column_exists(table_name, column_name):
    """Check for a column before adding or removing it."""
    inspector = sa.inspect(op.get_bind())
    return any(column["name"] == column_name for column in inspector.get_columns(table_name))


def index_exists(table_name, name):
    """Check for an index before creating or removing it."""
    return any(index["name"] == name for index in sa.inspect(op.get_bind()).get_indexes(table_name))


def _add_check(table, name, expression):
    checks = sa.inspect(op.get_bind()).get_check_constraints(table)
    if not any(check["name"] == name for check in checks):
        op.create_check_constraint(name, table, expression)


def upgrade():
    if not column_exists(PASSKEYS, "public_key_cose"):
        op.add_column(PASSKEYS, sa.Column("public_key_cose", sa.LargeBinary(), nullable=True))
    if not column_exists(PASSKEYS, "sign_count"):
        op.add_column(PASSKEYS, sa.Column("sign_count", sa.BigInteger(), nullable=True))

    # Match only legacy authority. If re-run against the new schema, no local
    # credential or subsequently established session is reset.
    old_operations = column_exists(OPERATIONS, "stage")
    affected = "SELECT user_id FROM passkey_credentials WHERE public_key_cose IS NULL"
    if old_operations:
        affected += " UNION SELECT user_id FROM credential_operations WHERE stage NOT IN ('completed', 'cancelled')"
    op.execute(sa.text(f"""
        UPDATE users
           SET credential_generation = credential_generation + 1,
               current_session_nonce = NULL,
               current_session_started_at = NULL,
               current_session_expires_at = NULL
         WHERE user_role IN ('teacher', 'sysadmin') AND id IN ({affected})
    """))
    op.execute(sa.text("DELETE FROM passkey_credentials WHERE public_key_cose IS NULL"))
    op.alter_column(PASSKEYS, "public_key_cose", nullable=False)
    op.alter_column(PASSKEYS, "sign_count", nullable=False)
    _add_check(PASSKEYS, "ck_passkey_sign_count", "sign_count BETWEEN 0 AND 4294967295")
    _add_check(PASSKEYS, "ck_passkey_public_key_size", "octet_length(public_key_cose) BETWEEN 1 AND 2048")

    if old_operations:
        op.execute(sa.text("DELETE FROM credential_operations"))
        for name in (SLOT_INDEX, "uq_credential_operations_step_up_token_id"):
            if index_exists(OPERATIONS, name):
                op.drop_index(name, table_name=OPERATIONS)
        op.alter_column(OPERATIONS, "purpose", type_=sa.String(20), postgresql_using="purpose::text")
        op.alter_column(OPERATIONS, "user_id", nullable=True)
        op.alter_column(OPERATIONS, "authorized_generation", nullable=True)
        for name in (
            "old_credential_id", "new_credential_id", "retirement_intent_at", "retry_after_at",
            "attempt_count", "error_category", "created_at", "updated_at", "step_up_challenge_hash",
            "step_up_issued_at", "step_up_challenge_expires_at", "step_up_token_id",
            "step_up_retain_until", "stage",
        ):
            if column_exists(OPERATIONS, name):
                op.drop_column(OPERATIONS, name)
        for name in ("credential_operation_purpose_enum", "credential_operation_stage_enum"):
            postgresql.ENUM(name=name).drop(op.get_bind(), checkfirst=True)

    for field in (
        sa.Column("expected_role", sa.String(10), nullable=False),
        sa.Column("challenge_hash", sa.String(64)),
        sa.Column("challenge_expires_at", sa.DateTime(timezone=True)),
    ):
        if not column_exists(OPERATIONS, field.name):
            op.add_column(OPERATIONS, field)
    if not index_exists(OPERATIONS, SLOT_INDEX):
        op.create_index(
            SLOT_INDEX, OPERATIONS, ["user_id"], unique=True,
            postgresql_where=sa.text("purpose <> 'sign_in'"),
        )


def downgrade():
    raise RuntimeError("Local WebAuthn cutover is forward-only. Follow the gated restore procedure.")
