"""hall_pass_logs: requesting seat owns the row (CASCADE); approver reference made nullable.

Issue #1886; owner ruling 2026-11-28; DOM-PROD-001 1.17 (INV-PROD-007).

Both seat columns were NOT NULL while their foreign keys were declared
``ON DELETE SET NULL``, so deleting a referenced seat failed on the NOT NULL
constraint. This EXPAND phase removes that contradiction without dropping
anything:

* ``requested_by_seat_id`` stays NOT NULL; its foreign key becomes
  ``ON DELETE CASCADE``. The requesting seat owns the row, so the row is
  destroyed with it (INV-PROD-007).
* ``approved_by_seat_id`` becomes nullable and keeps ``ON DELETE SET NULL``.
  The column is retired: a later CONTRACT (CODE ONLY) release stops writing it,
  and a CONTRACT (DATABASE) release drops it (SOP-DB-003, SOP-DB-004 §VIII.3).

SOP-DB-004: M1 EXPAND; H0 UNAFFECTED (no row is rewritten or removed by the
migration itself). The previous release still runs on the result: it always
writes both columns.

Revision ID: e6f0a4b8c2d5
Revises: c4d8e2f6a1b3
Create Date: 2026-11-28

"""
from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision = 'e6f0a4b8c2d5'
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


def _set_requester_ondelete(action):
    """Point requested_by_seat_id at seats.id with exactly one FK using ``action``."""
    current = _seat_fks('requested_by_seat_id')
    if (len(current) == 1
            and (current[0].get('options') or {}).get('ondelete', '').upper() == action):
        return
    for fk in current:
        op.drop_constraint(fk['name'], TABLE, type_='foreignkey')
    if not foreign_key_exists(TABLE, REQUESTER_FK):
        op.create_foreign_key(
            REQUESTER_FK, TABLE, 'seats', ['requested_by_seat_id'], ['id'], ondelete=action,
        )


def _approver_nullable():
    conn = op.get_bind()
    cols = {c['name']: c for c in sa.inspect(conn).get_columns(TABLE)}
    return cols['approved_by_seat_id']['nullable']


def upgrade():
    if not table_exists(TABLE):
        raise RuntimeError("hall_pass_logs is missing")
    _set_requester_ondelete('CASCADE')
    if column_exists(TABLE, 'approved_by_seat_id') and not _approver_nullable():
        op.alter_column(TABLE, 'approved_by_seat_id', existing_type=sa.Integer(), nullable=True)


def downgrade():
    if column_exists(TABLE, 'approved_by_seat_id') and _approver_nullable():
        blank = op.get_bind().execute(
            sa.text("SELECT count(*) FROM hall_pass_logs WHERE approved_by_seat_id IS NULL")
        ).scalar()
        if blank:
            raise RuntimeError(
                f"{blank} hall_pass_logs rows have no approver; NOT NULL cannot be restored "
                "without fabricating attribution (DOM-PROD-001 1.17). Restore a snapshot instead."
            )
        op.alter_column(TABLE, 'approved_by_seat_id', existing_type=sa.Integer(), nullable=False)
    _set_requester_ondelete('SET NULL')
