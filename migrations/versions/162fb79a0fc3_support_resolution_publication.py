"""Add Support publication fields and normalize the former developer-resolved spelling.

IRREVERSIBLE: predecessor code can mutate terminal tickets, and status
normalization cannot distinguish originally canonical rows during downgrade.
"""

from alembic import op
import sqlalchemy as sa

revision = "162fb79a0fc3"
down_revision = "b4d9e2f7a1c6"
branch_labels = None
depends_on = None

_COLUMNS = (
    ("issues", "developer_requester_resolution"),
    ("issues", "student_facing_resolution"),
    ("issue_status_history", "developer_proposal"),
)


def column_exists(table_name, column_name):
    columns = sa.inspect(op.get_bind()).get_columns(table_name)
    return any(column["name"] == column_name for column in columns)


def upgrade():
    for table, name in _COLUMNS:
        if not column_exists(table, name):
            op.add_column(table, sa.Column(name, sa.Text(), nullable=True))

    # The legacy sysadmin resolution command wrote this spelling for the same
    # handoff to teacher adjudication. This is a spelling change on the live
    # issue row. Historical transitions and notes retain their recorded values.
    issues = sa.table("issues", sa.column("status", sa.String()))
    op.execute(
        issues.update()
        .where(issues.c.status == "developer_resolved")
        .values(status="DEV_RESOLVED")
    )


def downgrade():
    raise RuntimeError("Support resolution publication requires a fix-forward or verified restore.")
