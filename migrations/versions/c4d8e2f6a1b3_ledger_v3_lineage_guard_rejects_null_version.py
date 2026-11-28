"""Make the Ledger version-three creation-lineage guard reject a NULL lineage_version.

``require_ledger_v3_creation_lineage()`` (added by f8b2d6e0a410) rejected a new
``ledger_transaction`` row when ``saved.lineage_version <> 3``. In SQL,
``NULL <> 3`` is NULL, not TRUE, so a new row whose ``lineage_version`` was NULL
passed the guard even with a matching version-three audit event. The guard now
uses ``IS DISTINCT FROM 3``: NULL and every version other than 3 are refused, and
version 3 with matching evidence is accepted exactly as before.

The trigger fires only AFTER INSERT, so historical rows are not re-checked and no
existing row changes meaning. f8b2d6e0a410 is not edited (SOP-DB-001); this is a
forward migration that replaces the function body.

Revision ID: c4d8e2f6a1b3
Revises: b1b2b4599b87
Create Date: 2026-11-28

"""
from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision = 'c4d8e2f6a1b3'
down_revision = 'b1b2b4599b87'
branch_labels = None
depends_on = None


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


_FUNCTION = """CREATE OR REPLACE FUNCTION require_ledger_v3_creation_lineage() RETURNS TRIGGER AS $$
    DECLARE saved ledger_transaction%ROWTYPE;
    BEGIN
      SELECT * INTO saved FROM ledger_transaction WHERE id=NEW.id;
      IF NOT FOUND THEN RETURN NEW; END IF;
      IF saved.lineage_event_id IS NULL OR saved.lineage_token IS NULL OR saved.lineage_version {comparison} 3
        OR NOT EXISTS(SELECT 1 FROM audit_events a WHERE a.id=saved.lineage_event_id AND a.table_name='ledger_transaction'
          AND a.row_pk=saved.id::text AND a.class_id=saved.class_id AND a.operation='INSERT'
          AND a.chain_scope='class:'||saved.class_id AND a.signature_version=3 AND a.hmac_signature=saved.lineage_token)
        THEN RAISE EXCEPTION 'New Ledger effect requires canonical version-three creation lineage'; END IF;
      RETURN NEW;
    END; $$ LANGUAGE plpgsql"""


def upgrade():
    if not column_exists('ledger_transaction', 'lineage_version'):
        raise RuntimeError("ledger_transaction.lineage_version is missing; f8b2d6e0a410 has not run")
    # CREATE OR REPLACE is idempotent; the existing constraint trigger keeps pointing at it.
    op.execute(sa.text(_FUNCTION.format(comparison='IS DISTINCT FROM')))


def downgrade():
    # Restores f8b2d6e0a410's body exactly, including the NULL gap this revision closes.
    op.execute(sa.text(_FUNCTION.format(comparison='<>')))
