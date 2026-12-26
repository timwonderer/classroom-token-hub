"""Report how migration b4d9e2f7a1c6 would classify every collective goal. Writes nothing.

    DATABASE_URL=... python scripts/reconcile_collective_goals.py

Run before the migration. Prints class and product identifiers, never names or
amounts. Exits 1 if any goal needs an owner decision, which would stop the upgrade.
"""
from __future__ import annotations

import importlib
import os
import sys
from collections import Counter
from pathlib import Path

import sqlalchemy as sa

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def reconcile(conn) -> list[tuple]:
    conn.execute(sa.text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
    migration = importlib.import_module("migrations.versions.b4d9e2f7a1c6_create_collective_goal_events")
    return migration.classify_goals(conn)


def main() -> int:
    url = os.environ["DATABASE_URL"].replace("postgres://", "postgresql://", 1)
    with sa.create_engine(url).connect() as conn:
        goals = reconcile(conn)
    for class_id, lineage, kind, reason in goals:
        print(f"{kind:<10} class={class_id} goal={lineage} {reason}")
    counts = Counter(kind for _class, _lineage, kind, _reason in goals)
    print(f"{len(goals)} goal(s): " + ", ".join(f"{k}={n}" for k, n in sorted(counts.items())))
    return 1 if counts["AMBIGUOUS"] else 0


if __name__ == "__main__":
    sys.exit(main())
