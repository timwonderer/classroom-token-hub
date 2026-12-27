"""Create the Jobs tables, allowance settings and Ledger types.

DOM-JOB-001 §V and §XII.1, DOM-POL-001A §V.G, DOM-CLASS-002 §V, DOM-LED-001
INV-LED-017. No existing row is read for meaning or changed. Forward-only, so
M4 CONTRACT-DATABASE (SOP-DB-004 §VI.1).

The database refuses to commit a Jobs row without its creation audit event,
refuses every update except a posting's ``availability_state``, and refuses a
delete outside destruction of the Seat or class. The guards are the ones
``attendance_interval_invalidation`` uses, written once for the four tables.

Downgrade refuses while any Jobs fact exists. Removing one would erase signed
evidence, or leave a Ledger row its own constraint rejects.

Revision ID: c3f8a1d6b920
Revises: 162fb79a0fc3
Create Date: 2026-12-26
"""
from alembic import op
import sqlalchemy as sa

revision = 'c3f8a1d6b920'
down_revision = '162fb79a0fc3'
branch_labels = None
depends_on = None

LEDGER = 'ledger_transaction'
TYPE_CHECK = 'ck_ledger_transaction_type_closed_vocabulary'
RETURN_INDEX = 'uq_ledger_job_deposit_return_origin'
JOB_TYPES = ('job_deposit', 'job_payout', 'job_deposit_return')
# DOM-LED-001 INV-LED-017 as a0faf8b2a35d left it.
PREVIOUS_TYPES = (
    'interest', 'Interest', 'reversal', 'REVERSAL', 'withdrawal', 'Withdrawal', 'deposit', 'Deposit',
    'internal_transfer', 'insurance_reimbursement', 'insurance_premium', 'purchase', 'refund',
    'overdraft_fee', 'payroll', 'payroll_correction', 'manual_payment', 'penalty', 'issue_reversal',
    'issue_compensation', 'rent_payment', 'void_item_removed',
)

# Table -> its audited row key, in creation order.
TABLES = {
    'job_postings': 'policy_uuid',
    'job_contracts': 'id',
    'job_contract_events': 'id',
    'job_posting_releases': 'posting_family_id',
}

ENGINE_COLUMNS = {
    'jobs_allowance_mode': sa.String(20),
    'jobs_allowance_rate': sa.Numeric(8, 4),
    'jobs_contract_limit': sa.Integer(),
}
ENGINE_CHECKS = {
    'ck_economic_engine_jobs_allowance_mode':
        "jobs_allowance_mode IS NULL OR jobs_allowance_mode IN ('PERCENT', 'NO_LIMIT')",
    'ck_economic_engine_jobs_allowance_rate':
        "(jobs_allowance_mode IS NOT DISTINCT FROM 'PERCENT') = (jobs_allowance_rate IS NOT NULL)"
        " AND (jobs_allowance_rate IS NULL OR (jobs_allowance_rate > 0 AND jobs_allowance_rate < 'NaN'))",
    'ck_economic_engine_jobs_contract_limit':
        'jobs_contract_limit IS NULL OR jobs_contract_limit >= 1',
}

GUARDS = """
CREATE OR REPLACE FUNCTION guard_job_row_insert() RETURNS trigger AS $$
BEGIN
  IF NEW.lineage_event_id IS NOT NULL OR NEW.lineage_token IS NOT NULL OR NEW.lineage_version IS NOT NULL THEN
    RAISE EXCEPTION '% lineage initializes after INSERT only', TG_TABLE_NAME;
  END IF;
  -- Every Jobs row stays inside one class (INV-JOB-001).
  IF TG_TABLE_NAME = 'job_contracts' THEN
    IF NOT EXISTS (SELECT 1 FROM seats s WHERE s.id = NEW.seat_id AND s.class_id = NEW.class_id AND s.role = 'student') THEN
      RAISE EXCEPTION 'job_contracts requires a student seat of the same class';
    END IF;
  ELSIF TG_TABLE_NAME = 'job_contract_events' THEN
    IF NOT EXISTS (SELECT 1 FROM job_contracts c WHERE c.id = NEW.contract_id AND c.class_id = NEW.class_id
                     AND c.correlation_id = NEW.correlation_id)
      OR NOT EXISTS (SELECT 1 FROM seats s WHERE s.id = NEW.actor_seat_id AND s.class_id = NEW.class_id) THEN
      RAISE EXCEPTION 'job_contract_events requires a contract, its correlation and an actor of the same class';
    END IF;
  ELSIF TG_TABLE_NAME = 'job_posting_releases' THEN
    -- The posting family belongs to Policies; the retiring FEAT resolves it (INV-ARC-021 V.2, V.7).
    IF NOT EXISTS (SELECT 1 FROM seats s WHERE s.id = NEW.actor_seat_id AND s.class_id = NEW.class_id AND s.role = 'teacher') THEN
      RAISE EXCEPTION 'job_posting_releases requires a teacher of the same class';
    END IF;
  END IF;
  RETURN NEW;
END; $$ LANGUAGE plpgsql;

CREATE OR REPLACE FUNCTION guard_job_row_update() RETURNS trigger AS $$
DECLARE lineage text[] := ARRAY['lineage_event_id', 'lineage_token', 'lineage_version'];
BEGIN
  IF TG_TABLE_NAME = 'job_postings'
    AND (to_jsonb(NEW) - 'availability_state') IS NOT DISTINCT FROM (to_jsonb(OLD) - 'availability_state') THEN
    RETURN NEW;
  END IF;
  IF NOT payroll_creator_is_uncommitted(OLD.xmin)
    OR OLD.lineage_event_id IS NOT NULL OR OLD.lineage_token IS NOT NULL OR OLD.lineage_version IS NOT NULL
    OR NEW.lineage_event_id IS NULL OR NEW.lineage_token IS NULL OR NEW.lineage_version IS NULL
    OR (to_jsonb(NEW) - lineage) IS DISTINCT FROM (to_jsonb(OLD) - lineage) THEN
    RAISE EXCEPTION '% is append-only; lineage initializes once, in the creating transaction', TG_TABLE_NAME;
  END IF;
  RETURN NEW;
END; $$ LANGUAGE plpgsql;

CREATE OR REPLACE FUNCTION guard_job_row_delete() RETURNS trigger AS $$
BEGIN
  IF coalesce(current_setting('cth.class_universe_destroying', true), 'off') = 'on' THEN RETURN OLD; END IF;
  -- Destroying a Seat cascades to its contracts, and each contract to its events.
  IF TG_TABLE_NAME = 'job_contracts' THEN
    IF NOT EXISTS (SELECT 1 FROM seats WHERE id = OLD.seat_id) THEN RETURN OLD; END IF;
  ELSIF TG_TABLE_NAME = 'job_contract_events' THEN
    IF NOT EXISTS (SELECT 1 FROM job_contracts WHERE id = OLD.contract_id) THEN RETURN OLD; END IF;
  END IF;
  RAISE EXCEPTION '% rows are removed only with their seat or class (DOM-JOB-001 XII.1)', TG_TABLE_NAME;
END; $$ LANGUAGE plpgsql;

CREATE OR REPLACE FUNCTION require_job_row_lineage() RETURNS trigger AS $$
DECLARE saved jsonb; row_key text := to_jsonb(NEW) ->> TG_ARGV[0];
BEGIN
  EXECUTE format('SELECT to_jsonb(t) FROM %I t WHERE t.%I::text = $1', TG_TABLE_NAME, TG_ARGV[0]) INTO saved USING row_key;
  IF saved IS NULL THEN RETURN NULL; END IF;
  IF NOT EXISTS (
    SELECT 1 FROM audit_events a
    WHERE a.id = (saved ->> 'lineage_event_id')::integer AND payroll_creator_is_uncommitted(a.xmin)
      AND a.table_name = TG_TABLE_NAME AND a.row_pk = row_key AND a.operation = 'INSERT'
      AND a.class_id = saved ->> 'class_id' AND a.chain_scope = 'class:' || (saved ->> 'class_id')
      AND a.hmac_signature = saved ->> 'lineage_token'
      AND a.signature_version = (saved ->> 'lineage_version')::integer
  ) THEN
    RAISE EXCEPTION 'New % row requires matching creation audit lineage before commit', TG_TABLE_NAME;
  END IF;
  RETURN NULL;
END; $$ LANGUAGE plpgsql;
"""


def table_exists(table_name):
    return sa.inspect(op.get_bind()).has_table(table_name)


def column_exists(table_name, column_name):
    return any(c['name'] == column_name for c in sa.inspect(op.get_bind()).get_columns(table_name))


def index_exists(table_name, index_name):
    return any(i['name'] == index_name for i in sa.inspect(op.get_bind()).get_indexes(table_name))


def foreign_key_exists(table_name, fk_name):
    return any(fk['name'] == fk_name for fk in sa.inspect(op.get_bind()).get_foreign_keys(table_name))


def check_constraint_exists(table_name, constraint_name):
    return any(c['name'] == constraint_name for c in sa.inspect(op.get_bind()).get_check_constraints(table_name))


def _lineage():
    return (
        sa.Column('lineage_event_id', sa.Integer(), nullable=True),
        sa.Column('lineage_token', sa.String(64), nullable=True),
        sa.Column('lineage_version', sa.Integer(), nullable=True),
    )


def _class_id():
    return sa.Column('class_id', sa.String(36), sa.ForeignKey('classes.class_id', ondelete='CASCADE'), nullable=False)


def _instant(name, nullable=False):
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


def _replace_type_check(types):
    listed = ', '.join(f"'{value}'" for value in types)
    # Found by content, whatever a deployment named it: only the vocabulary lists every type.
    for check in sa.inspect(op.get_bind()).get_check_constraints(LEDGER):
        if all(f"'{value}'" in check['sqltext'] for value in PREVIOUS_TYPES):
            op.drop_constraint(check['name'], LEDGER, type_='check')
    # NOT VALID, as every earlier revision of this constraint left it.
    op.execute(sa.text(
        f'ALTER TABLE {LEDGER} ADD CONSTRAINT {TYPE_CHECK} CHECK (type IS NULL OR type IN ({listed})) NOT VALID'))


def upgrade():
    if not table_exists('job_postings'):
        op.create_table(
            'job_postings',
            sa.Column('policy_uuid', sa.String(36), primary_key=True),
            _class_id(),
            sa.Column('posting_family_id', sa.String(36), nullable=False),
            sa.Column('title', sa.String(200), nullable=False),
            sa.Column('expectation', sa.Text(), nullable=False),
            sa.Column('job_type', sa.String(20), nullable=False),
            sa.Column('is_repeating', sa.Boolean(), nullable=False),
            _instant('deadline_at', nullable=True),
            sa.Column('spots', sa.Integer(), nullable=False),
            sa.Column('payout_cents', sa.Integer(), nullable=False),
            sa.Column('deposit_cents', sa.Integer(), nullable=False),
            sa.Column('release_cutoff_days', sa.Integer(), nullable=True),
            sa.Column('acceptance_quota', sa.Integer(), nullable=True),
            sa.Column('cooldown_cycles', sa.Integer(), nullable=False),
            sa.Column('rejection_limit', sa.Integer(), nullable=True),
            sa.Column('release_limit', sa.Integer(), nullable=True),
            sa.Column('bypass_cwi_warnings', sa.Boolean(), nullable=False),
            sa.Column('availability_state', sa.String(10), nullable=False),
            sa.Column('text_nonce', sa.LargeBinary(), nullable=False),
            _instant('created_at'),
            *_lineage(),
            sa.CheckConstraint("job_type IN ('SIDE_GIG','PART_TIME','SPECIAL_PROJECT')", name='ck_job_postings_type'),
            sa.CheckConstraint(
                "availability_state IN ('IN_USE','HIDDEN','RETIRED')", name='ck_job_postings_availability'),
            sa.CheckConstraint('is_repeating = (deadline_at IS NULL)', name='ck_job_postings_deadline'),
            sa.CheckConstraint('payout_cents >= 100', name='ck_job_postings_payout'),
            sa.CheckConstraint(
                'deposit_cents = 0 OR deposit_cents BETWEEN 100 AND payout_cents', name='ck_job_postings_deposit'),
            sa.CheckConstraint(
                "(job_type = 'SIDE_GIG') = (release_cutoff_days IS NULL)"
                " AND (release_cutoff_days IS NULL OR release_cutoff_days >= 0)",
                name='ck_job_postings_release_cutoff'),
            sa.CheckConstraint(
                'cooldown_cycles >= 0 AND (is_repeating OR cooldown_cycles = 0)', name='ck_job_postings_cooldown'),
            sa.CheckConstraint(
                'spots >= 1 AND (acceptance_quota IS NULL OR acceptance_quota >= 1)'
                ' AND (rejection_limit IS NULL OR rejection_limit >= 1)'
                ' AND (release_limit IS NULL OR release_limit >= 1)',
                name='ck_job_postings_limits'),
            sa.CheckConstraint('octet_length(text_nonce) = 32', name='ck_job_postings_nonce'),
        )
    if not table_exists('job_contracts'):
        op.create_table(
            'job_contracts',
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('public_id', sa.String(36), nullable=False, unique=True),
            _class_id(),
            sa.Column('seat_id', sa.Integer(), sa.ForeignKey('seats.id', ondelete='CASCADE'), nullable=False),
            sa.Column('posting_family_id', sa.String(36), nullable=False),
            sa.Column('policy_uuid', sa.String(36), nullable=False),
            sa.Column('cycle_start', sa.Date(), nullable=False),
            _instant('deadline_at'),
            _instant('accepted_at'),
            sa.Column('no_release_acknowledged', sa.Boolean(), nullable=False),
            sa.Column('correlation_id', sa.String(64), nullable=False, unique=True),
            sa.Column('idempotency_key', sa.String(128), nullable=False),
            *_lineage(),
            sa.UniqueConstraint(
                'seat_id', 'posting_family_id', 'cycle_start', name='uq_job_contracts_seat_family_cycle'),
            sa.UniqueConstraint('class_id', 'idempotency_key', name='uq_job_contracts_command'),
            sa.CheckConstraint('accepted_at < deadline_at', name='ck_job_contracts_deadline'),
        )
    if not table_exists('job_contract_events'):
        op.create_table(
            'job_contract_events',
            sa.Column('id', sa.Integer(), primary_key=True),
            _class_id(),
            sa.Column(
                'contract_id', sa.Integer(), sa.ForeignKey('job_contracts.id', ondelete='CASCADE'), nullable=False),
            sa.Column('event_number', sa.Integer(), nullable=False),
            sa.Column('event_type', sa.String(24), nullable=False),
            sa.Column('actor_seat_id', sa.Integer(), nullable=False),
            sa.Column('amount_cents', sa.Integer(), nullable=True),
            sa.Column('body', sa.LargeBinary(), nullable=True),
            sa.Column('text_nonce', sa.LargeBinary(), nullable=True),
            _instant('occurred_at'),
            sa.Column('correlation_id', sa.String(64), nullable=False),
            sa.Column('idempotency_key', sa.String(128), nullable=False),
            *_lineage(),
            sa.UniqueConstraint('contract_id', 'event_number', name='uq_job_contract_events_number'),
            sa.UniqueConstraint('contract_id', 'idempotency_key', name='uq_job_contract_events_command'),
            sa.CheckConstraint(
                "event_type IN ('SUBMITTED','RETURNED','ACCEPTED','REJECTED','RELEASE_REQUESTED','RELEASE_WITHDRAWN',"
                "'RELEASE_ADJUDICATED','TEACHER_RELEASED','DEPOSIT_REFUNDED')", name='ck_job_contract_events_type'),
            sa.CheckConstraint('event_number >= 1', name='ck_job_contract_events_number'),
            sa.CheckConstraint(
                "CASE WHEN event_type = 'ACCEPTED' THEN amount_cents IS NOT NULL AND amount_cents >= 100"
                " WHEN event_type IN ('RELEASE_ADJUDICATED','TEACHER_RELEASED','DEPOSIT_REFUNDED')"
                " THEN amount_cents IS NULL OR amount_cents >= 0"
                " ELSE amount_cents IS NULL END", name='ck_job_contract_events_amount'),
            sa.CheckConstraint(
                "CASE WHEN event_type IN ('SUBMITTED','RETURNED','REJECTED') THEN body IS NOT NULL"
                " WHEN event_type IN ('RELEASE_REQUESTED','RELEASE_WITHDRAWN') THEN body IS NULL"
                " ELSE true END", name='ck_job_contract_events_body'),
            sa.CheckConstraint(
                '(body IS NULL) = (text_nonce IS NULL) AND (text_nonce IS NULL OR octet_length(text_nonce) = 32)',
                name='ck_job_contract_events_nonce'),
        )
    if not table_exists('job_posting_releases'):
        op.create_table(
            'job_posting_releases',
            sa.Column('posting_family_id', sa.String(36), primary_key=True),
            _class_id(),
            _instant('released_at'),
            sa.Column('actor_seat_id', sa.Integer(), nullable=False),
            sa.Column('correlation_id', sa.String(64), nullable=False),
            sa.Column('idempotency_key', sa.String(128), nullable=False),
            *_lineage(),
        )

    for table in TABLES:
        if not index_exists(table, f'ix_{table}_class_id'):
            op.create_index(f'ix_{table}_class_id', table, ['class_id'])
    if not index_exists('job_postings', 'ix_job_postings_family'):
        op.create_index('ix_job_postings_family', 'job_postings', ['class_id', 'posting_family_id', 'created_at'])
    if not index_exists('job_contracts', 'ix_job_contracts_family_cycle'):
        op.create_index(
            'ix_job_contracts_family_cycle', 'job_contracts', ['class_id', 'posting_family_id', 'cycle_start'])
    if not index_exists('job_contract_events', 'uq_job_contract_events_terminal'):
        op.create_index(
            'uq_job_contract_events_terminal', 'job_contract_events', ['contract_id'], unique=True,
            postgresql_where=sa.text(
                "event_type IN ('ACCEPTED','REJECTED','RELEASE_ADJUDICATED','TEACHER_RELEASED')"))
    if not index_exists('job_contract_events', 'uq_job_contract_events_refund'):
        op.create_index(
            'uq_job_contract_events_refund', 'job_contract_events', ['contract_id'], unique=True,
            postgresql_where=sa.text("event_type = 'DEPOSIT_REFUNDED'"))

    op.execute(GUARDS)
    for table, row_key in TABLES.items():
        for action in ('insert', 'update', 'delete'):
            op.execute(sa.text(
                f'DROP TRIGGER IF EXISTS {table}_{action}_guard ON {table}; '
                f'CREATE TRIGGER {table}_{action}_guard BEFORE {action.upper()} ON {table} '
                f'FOR EACH ROW EXECUTE FUNCTION guard_job_row_{action}()'))
        op.execute(sa.text(
            f'DROP TRIGGER IF EXISTS {table}_lineage_required ON {table}; '
            f'CREATE CONSTRAINT TRIGGER {table}_lineage_required AFTER INSERT ON {table} '
            f"DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION require_job_row_lineage('{row_key}')"))

    for name, column_type in ENGINE_COLUMNS.items():
        if not column_exists('economic_engine', name):
            op.add_column('economic_engine', sa.Column(name, column_type, nullable=True))
    for name, condition in ENGINE_CHECKS.items():
        if not check_constraint_exists('economic_engine', name):
            op.create_check_constraint(name, 'economic_engine', condition)

    _replace_type_check(PREVIOUS_TYPES + JOB_TYPES)
    if not index_exists(LEDGER, RETURN_INDEX):
        op.create_index(
            RETURN_INDEX, LEDGER, ['original_transaction_id'], unique=True,
            postgresql_where=sa.text("type = 'job_deposit_return'"))


def downgrade():
    bind = op.get_bind()
    # Held to the end of the transaction, so nothing commits between the check and the drop.
    op.execute(sa.text(
        f"LOCK TABLE {', '.join(TABLES)}, economic_engine, {LEDGER} IN ACCESS EXCLUSIVE MODE"))
    facts = [f'SELECT 1 FROM {table}' for table in TABLES]
    facts.append('SELECT 1 FROM economic_engine WHERE jobs_allowance_mode IS NOT NULL OR jobs_contract_limit IS NOT NULL')
    facts.append(f"SELECT 1 FROM {LEDGER} WHERE type IN ('job_deposit', 'job_payout', 'job_deposit_return')")
    if any(bind.execute(sa.text(f'SELECT EXISTS ({fact})')).scalar() for fact in facts):
        raise RuntimeError('Jobs records exist. Restore the pre-upgrade snapshot or fix forward.')

    op.drop_index(RETURN_INDEX, table_name=LEDGER)
    _replace_type_check(PREVIOUS_TYPES)
    for name in ENGINE_COLUMNS:  # PostgreSQL drops each column's checks with it
        op.drop_column('economic_engine', name)
    for table in reversed(TABLES):
        op.drop_table(table)
    for name in ('guard_job_row_insert', 'guard_job_row_update', 'guard_job_row_delete', 'require_job_row_lineage'):
        op.execute(sa.text(f'DROP FUNCTION {name}()'))
