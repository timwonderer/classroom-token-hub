"""The release verification SQL runs against the real schema (#2048, plan v5 §10)."""
from pathlib import Path

from app.extensions import db
from tests.helpers.classroom_initializer import initialize
from tests.test_insurance_missed_claims import _file, _loss
from tests.test_insurance_missed_decisions import World

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts" / "insurance_release"


def _results(name):
    """Every statement of a script (its own transaction lines dropped), as row dicts."""
    body = "\n".join(
        line for line in (SCRIPTS / name).read_text().splitlines()
        if not line.lstrip().startswith("--") and line not in ("BEGIN TRANSACTION READ ONLY;", "ROLLBACK;")
    )
    cursor = db.session.connection().connection.cursor()
    results = []
    for statement in body.split(";\n"):
        if statement.strip():
            cursor.execute(statement)
            columns = [c[0] for c in cursor.description]
            results.append([dict(zip(columns, row)) for row in cursor.fetchall()])
    return results


def test_the_comparison_separates_ordinary_and_affected_claims(app):
    w = World(initialize("chemistry_p1", app))
    assert _file(w, w.at(12, 9), _loss(w, w.at(11, 9))).success
    [[summary]] = _results("compare_claim_allocations.sql")
    assert (summary["claims_examined"], summary["different_period"],
            summary["different_week"], summary["not_evaluated"]) == (1, 0, 0, 0)

    w.run_job(w.at(26, 9))
    assert _file(w, w.at(26, 10), _loss(w, w.at(19, 9))).success
    summary = _results("compare_claim_allocations.sql")[0][0]
    # A claim the new code allocates to the event is one the old reading would place elsewhere.
    assert (summary["different_period"], summary["not_evaluated"]) == (1, 0)


def test_the_release_queries_run_and_report_the_missed_period(app):
    w = World(initialize("chemistry_p1", app))
    w.run_job(w.at(26, 9))

    r1, r2, r3, r4, r5, p2, p3, p5, p6, p7 = _results("release_queries.sql")

    assert (r1, r2, r3, r4, r5, p3, p5, p6, p7) == ([],) * 9
    # P2 compares with the database clock, which is before these 2027 periods.
    assert p2 == []
