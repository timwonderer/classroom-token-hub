"""Remove hall_pass_logs.approved_by_seat_id; the requesting seat owns the row (CASCADE).

DOM-PROD-001 1.17 / FEAT-PROD-002 1.4 (owner ruling 2026-11-28, issue #1886).

Both seat columns were NOT NULL with foreign keys declared ``ON DELETE SET NULL``,
so deleting a referenced seat failed on the NOT NULL constraint. The ruling:

* ``requested_by_seat_id`` owns the row: NOT NULL, ``ON DELETE CASCADE``.
* ``approved_by_seat_id`` is a redundant persistence requirement with no domain,
  audit or provenance purpose, so it is dropped with its foreign key and index.

DESTRUCTIVE and FORWARD-ONLY (SOP-DB-003 Schema Change Gate; SOP-DB-004 class M4,
historical state H4). Existing approver values are discarded. ``downgrade()``
raises: re-adding the column could only fabricate or blank historical approver
attribution, which the ruling forbids. Recovery past this revision is snapshot
restore or a reviewed fix-forward.

Revision ID: d5e9f3a7b2c4
Revises: c4d8e2f6a1b3
Create Date: 2026-11-28

"""
from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision = 'd5e9f3a7b2c4'
down_revision = 'c4d8e2f6a1b3'
branch_labels = None
depends_on = None

TABLE = 'hall_pass_logs'
REQUESTER_FK = 'hall_pass_logs_requested_by_seat_id_fkey'


# ============================================================================
# IDEMPOTENCY HELPERS (REQUIRED)
# ============================================================================

def table_exists(table_name):
    """Check if a table exists."""
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    return table_name in inspector.get_table_names()


def column_exists(table_name, column_name):
    """Check if a column exists in a table."""
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    try:
        columns = [col['name'] for col in inspector.get_columns(table_name)]
        return column_name in columns
    except Exception:
        return False


def index_exists(table_name, index_name):
    """Check if an index exists on a table."""
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    try:
        indexes = [idx['name'] for idx in inspector.get_indexes(table_name)]
        return index_name in indexes
    except Exception:
        return False


def foreign_key_exists(table_name, fk_name):
    """Check if a foreign key exists on a table."""
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    try:
        fks = [fk['name'] for fk in inspector.get_foreign_keys(table_name)]
        return fk_name in fks
    except Exception:
        return False


def get_foreign_keys_by_column(table_name, column_name):
    """Get FKs for a column (for downgrade without hardcoded names)."""
    conn = op.get_bind()
    inspector = sa.inspect(conn)
    try:
        return [
            fk for fk in inspector.get_foreign_keys(table_name)
            if column_name in fk['constrained_columns']
        ]
    except Exception:
        return []


def _seat_fks(column):
    return [
        fk for fk in get_foreign_keys_by_column(TABLE, column)
        if fk['referred_table'] == 'seats' and fk['referred_columns'] == ['id']
    ]


def upgrade():
    if not table_exists(TABLE):
        raise RuntimeError("hall_pass_logs is missing")

    # 1. The requesting seat owns the row: replace its FK with ON DELETE CASCADE.
    current = _seat_fks('requested_by_seat_id')
    already = (
        len(current) == 1
        and (current[0].get('options') or {}).get('ondelete', '').upper() == 'CASCADE'
    )
    if not already:
        for fk in current:
            op.drop_constraint(fk['name'], TABLE, type_='foreignkey')
        op.create_foreign_key(
            REQUESTER_FK, TABLE, 'seats', ['requested_by_seat_id'], ['id'], ondelete='CASCADE',
        )

    # 2. Drop the approver reference: FK, index, column. No value is preserved.
    if column_exists(TABLE, 'approved_by_seat_id'):
        for fk in _seat_fks('approved_by_seat_id'):
            op.drop_constraint(fk['name'], TABLE, type_='foreignkey')
        if index_exists(TABLE, 'ix_hall_pass_logs_approved_by_seat_id'):
            op.drop_index('ix_hall_pass_logs_approved_by_seat_id', table_name=TABLE)
        op.drop_column(TABLE, 'approved_by_seat_id')


def downgrade():
    raise RuntimeError(
        "d5e9f3a7b2c4 is destructive and forward-only: historical approver attribution was "
        "discarded and must not be reconstructed (DOM-PROD-001 1.17). Restore a snapshot or "
        "fix forward."
    )
