"""Create collective_goal_events and record the outcomes existing goals already have

DOM-STORE-001 §VII.E and §VIII.E.5 (owner ruling 2026-12-24). A goal's outcome was
inferred from its contributors, so deleting or unclaiming them could change it.

Existing goals are classified by ``classify_goals`` from their products,
entitlement events, purchases and seats. A goal whose history has one reading
receives the matching rows, and a finished one still listed is withdrawn from
sale. If any goal does not, nothing is applied and the upgrade stops, naming it:
an owner decides, not this migration. Run
``scripts/reconcile_collective_goals.py`` first; it reports the same
classification without writing. No entitlement, Ledger or seat row is changed.

Revision ID: b4d9e2f7a1c6
Revises: fa23d9ce07a1
Create Date: 2026-12-24
"""
from alembic import op
import sqlalchemy as sa

revision = 'b4d9e2f7a1c6'
down_revision = 'fa23d9ce07a1'
branch_labels = None
depends_on = None

TABLE = 'collective_goal_events'

# Classification -> the outcome rows it receives.
OUTCOMES = {
    'MET': ('MET',),
    'REDEEMED': ('MET', 'REDEEMED'),
    'EXPIRED': ('EXPIRED',),
    'UNDECIDED': (),  # still open, or lapsed with nothing left to settle
    'AMBIGUOUS': None,
}


def table_exists(table_name):
    return table_name in sa.inspect(op.get_bind()).get_table_names()


def column_exists(table_name, column_name):
    return any(c['name'] == column_name for c in sa.inspect(op.get_bind()).get_columns(table_name))


def foreign_key_exists(table_name, fk_name):
    return any(k['name'] == fk_name for k in sa.inspect(op.get_bind()).get_foreign_keys(table_name))


def index_exists(table_name, index_name):
    return any(i['name'] == index_name for i in sa.inspect(op.get_bind()).get_indexes(table_name))


def classify_goals(conn):
    """Return ``[(class_id, lineage, classification, reason)]``. Reads only."""
    def rows(sql):
        return conn.execute(sa.text(sql)).mappings().all()

    now = conn.execute(sa.text("SELECT now()")).scalar()
    goals = {}

    def goal(row):
        return goals.setdefault((row['class_id'], row['lineage']), {'versions': [], 'grants': []})

    for row in rows("""
        SELECT class_id, product_lineage_uuid AS lineage, created_at, availability_state,
               collective_goal_type AS kind,
               collective_goal_target AS target, collective_goal_expires_at AS deadline, superseded_at
          FROM (SELECT *, lead(created_at) OVER (PARTITION BY class_id, product_lineage_uuid
                                                 ORDER BY created_at) AS superseded_at
                  FROM store_products) versions
         WHERE item_type = 'collective' ORDER BY created_at
    """):
        goal(row)['versions'].append(row)
    for row in rows("""
        SELECT g.class_id, g.product_id AS lineage, g.target_seat_id AS seat_id, g.timestamp AS granted_at,
               e.event_type AS ended_by, e.timestamp AS ended_at, s.user_id IS NOT NULL AS claimed, s.claimed_at,
               (SELECT count(*) FROM ledger_transaction t
                 WHERE t.class_id = g.class_id AND t.seat_id = g.target_seat_id
                   AND t.correlation_id = g.correlation_id AND t.type = 'purchase') AS purchases,
               EXISTS (SELECT 1 FROM ledger_transaction t JOIN ledger_transaction r
                         ON r.original_transaction_id = t.id AND r.type = 'REVERSAL'
                        WHERE t.class_id = g.class_id AND t.seat_id = g.target_seat_id
                          AND t.correlation_id = g.correlation_id AND t.type = 'purchase') AS refunded
          FROM entitlement_events g
          JOIN seats s ON s.id = g.target_seat_id
          LEFT JOIN entitlement_events e ON e.class_id = g.class_id AND e.entitlement_id = g.entitlement_id
                                        AND e.event_type IN ('CONSUMED', 'EXPIRED', 'REVOKED')
         WHERE g.event_type = 'GRANTED' AND g.acquisition_type = 'PURCHASE'
           AND g.entitlement_type = 'COLLECTIVE_GOAL'
         ORDER BY g.timestamp
    """):
        goal(row)['grants'].append(row)
    claims = {}
    for row in rows("SELECT class_id, claimed_at FROM seats WHERE role = 'student' AND user_id IS NOT NULL"):
        claims.setdefault(row['class_id'], []).append(row['claimed_at'])

    return [
        (class_id, lineage, *_classify(data['versions'], data['grants'], claims.get(class_id, []), now))
        for (class_id, lineage), data in sorted(goals.items())
    ]


def _classify(versions, grants, claims, now):
    if not grants:
        return 'UNDECIDED', 'no contributions'
    if not versions:
        return 'AMBIGUOUS', 'contributions to a product that is not a goal'
    newest = versions[-1]
    lapsed = newest['deadline'] is not None and newest['deadline'] <= now
    standing = [g for g in grants if g['ended_by'] in (None, 'CONSUMED')]
    # The first deadline to pass while its version was in force decided the goal. The
    # previous release let a teacher extend it afterwards, which revives nothing. A goal
    # that had become an ordinary item by then is decided only if it held money at that moment.
    next_goal_at = [v['created_at'] for v in versions[1:]] + [now]
    deadline = next((
        v['deadline'] for v, until in zip(versions, next_goal_at)
        if v['deadline'] is not None and v['deadline'] <= until and (
            v['superseded_at'] is None or v['deadline'] <= v['superseded_at']
            or any(g['granted_at'] < v['deadline'] and (g in standing or g['ended_at'] >= v['deadline'])
                   for g in grants))
    ), None)
    withdrawn = newest['availability_state'] == 'RETIRED'
    consumed = [g for g in standing if g['ended_by'] == 'CONSUMED']
    expired = [g for g in grants if g['ended_by'] == 'EXPIRED']

    if any(g['purchases'] != 1 or g['refunded'] for g in standing):
        return 'AMBIGUOUS', 'a standing contribution has no single unreversed payment'

    def students(rows):
        # A contributor, not a unit: one purchase could once buy several.
        return len({g['seat_id'] for g in rows})

    def reached(count, version, class_size):
        target = class_size if version['kind'] == 'whole_class' else version['target']
        return bool(target) and count >= target

    def provably_reached_before(moment):
        # Judged by who had contributed and what was asked then. A class that shrank
        # since leaves no trace, so a whole-class goal is not provable.
        terms = [v for v in versions if v['created_at'] < moment]
        in_time = students(
            g for g in standing if g['claimed'] and g['granted_at'] < moment
            and g['claimed_at'] is not None and g['claimed_at'] < moment)
        return bool(terms) and terms[-1]['kind'] != 'whole_class' and reached(in_time, terms[-1], None)

    if consumed:
        # Students could redeem one by one before the goal was met, so redemption is not proof.
        decided = min(g['ended_at'] for g in consumed)
        if deadline is not None:
            decided = min(decided, deadline)
        if len(consumed) == len(standing) and not expired and provably_reached_before(decided):
            return 'REDEEMED', 'met, then every standing contribution was redeemed'
        return 'AMBIGUOUS', 'only part of the goal was redeemed, or not provably after it was met'
    if expired:
        if not standing and (lapsed or withdrawn):
            return 'EXPIRED', 'every remaining contribution expired'
        return 'AMBIGUOUS', 'some contributions expired and the goal is still live or still held'
    if standing and reached(students(g for g in standing if g['claimed']), newest, len(claims)):
        if withdrawn:
            # Off the Store page, so nobody could redeem or reverse it afterwards.
            return 'AMBIGUOUS', 'met, then withdrawn without a record of whether the reward was delivered'
        if deadline is not None and not provably_reached_before(deadline):
            return 'AMBIGUOUS', 'the target is reached now but not provably by the deadline'
        return 'MET', 'claimed contributors reach the target'

    # Completed once and not now. Deleted contributors leave no trace, so this
    # cannot prove a goal was never met, only that this one appears to have been.
    # Each moment is judged by the terms in force then: a target lowered later
    # does not mean the goal had been met before.
    for moment in [g['granted_at'] for g in grants] + [v['created_at'] for v in versions]:
        in_force = [v for v in versions if v['created_at'] <= moment]
        held = students(
            g for g in grants if g['granted_at'] <= moment and (g['ended_at'] is None or g['ended_at'] > moment))
        enrolled = sum(claimed_at is not None and claimed_at <= moment for claimed_at in claims)
        if in_force and reached(held, in_force[-1], enrolled):
            return 'AMBIGUOUS', 'the target appears to have been reached earlier but is not now'
    if standing and deadline is not None:
        # A contributor deleted before the deadline leaves no trace, so this may have been met.
        return 'AMBIGUOUS', 'past its deadline with contributions never refunded'
    return 'UNDECIDED', 'still open, or past its deadline with nothing left to settle'


def upgrade():
    if table_exists(TABLE):
        # Outcomes are recorded only with creation: later rows come from the application.
        print(f"⚠️  Table '{TABLE}' already exists, skipping...")
        return

    conn = op.get_bind()
    goals = classify_goals(conn)
    ambiguous = [g for g in goals if g[2] == 'AMBIGUOUS']
    if ambiguous:
        raise RuntimeError(
            f"{len(ambiguous)} collective goal(s) need an owner decision; nothing was changed: "
            + "; ".join(f"{lineage} ({reason})" for _class, lineage, _kind, reason in ambiguous)
        )

    if not table_exists(TABLE):
        op.create_table(
            TABLE,
            sa.Column('id', sa.Integer(), primary_key=True),
            sa.Column('class_id', sa.String(36), sa.ForeignKey('classes.class_id', ondelete='CASCADE'), nullable=False),
            sa.Column('product_lineage_uuid', sa.String(36), nullable=False),
            sa.Column('event_type', sa.String(20), nullable=False),
            sa.Column('recorded_at', sa.DateTime(timezone=True), nullable=False),
            sa.Column('correlation_id', sa.String(200), nullable=False),
            sa.CheckConstraint(
                "event_type IN ('MET','EXPIRED','REDEEMED','REVERSED')", name='ck_collective_goal_events_type'),
        )
    if not index_exists(TABLE, 'ix_collective_goal_events_class_id'):
        op.create_index('ix_collective_goal_events_class_id', TABLE, ['class_id'])
    if not index_exists(TABLE, 'uq_collective_goal_events_completion'):
        op.create_index(
            'uq_collective_goal_events_completion', TABLE, ['class_id', 'product_lineage_uuid'],
            unique=True, postgresql_where=sa.text("event_type IN ('MET', 'EXPIRED')"))
    if not index_exists(TABLE, 'uq_collective_goal_events_resolution'):
        op.create_index(
            'uq_collective_goal_events_resolution', TABLE, ['class_id', 'product_lineage_uuid'],
            unique=True, postgresql_where=sa.text("event_type IN ('REDEEMED', 'REVERSED')"))
    # The guards other append-only class tables use: no update, and no delete
    # outside destruction of the class.
    for action in ('update', 'delete'):
        op.execute(sa.text(
            f"CREATE TRIGGER {TABLE}_no_{action} BEFORE {action.upper()} ON {TABLE} "
            f"FOR EACH ROW EXECUTE FUNCTION prevent_immutable_{action}()"))

    for class_id, lineage, kind, reason in goals:
        for event_type in OUTCOMES[kind]:
            conn.execute(
                sa.text(f"INSERT INTO {TABLE} (class_id, product_lineage_uuid, event_type, recorded_at, "
                        "correlation_id) VALUES (:c, :l, :e, now(), :r)"),
                {'c': class_id, 'l': lineage, 'e': event_type, 'r': f'migration:{revision}'})
        if kind in ('REDEEMED', 'EXPIRED'):
            # Finished, so it leaves the Store, as the application does when it records these.
            conn.execute(
                sa.text("UPDATE store_products SET availability_state = 'RETIRED', retired_at = now() "
                        "WHERE class_id = :c AND product_lineage_uuid = :l AND item_type = 'collective' "
                        "AND availability_state != 'RETIRED'"),
                {'c': class_id, 'l': lineage})
        print(f"✅ Goal {lineage}: {kind} ({reason})")


def downgrade():
    if not table_exists(TABLE):
        return
    if op.get_bind().execute(sa.text(f"SELECT EXISTS (SELECT 1 FROM {TABLE})")).scalar():
        raise RuntimeError(
            "collective_goal_events holds recorded outcomes that cannot be rederived once contributors "
            "change. Restore the pre-upgrade snapshot or fix forward.")
    op.drop_table(TABLE)
