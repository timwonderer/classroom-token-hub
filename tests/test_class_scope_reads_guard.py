"""#1940: a class-owned query in services or FEATs cannot lose its class_id condition unnoticed.

#1752 dropped `class_id` from eleven obligation queries (INV-ARC-004) and every PR check passed.
The detector in tests/guards/class_scope_reads.py reports all eleven against the pre-#1936 file.
"""
from collections import Counter
from pathlib import Path

from tests.guards.class_scope_reads import (
    class_owned_models,
    find_unscoped,
    read_baseline,
    scan_repository,
)

REPO = Path(__file__).resolve().parent.parent
BASELINE = REPO / "tests" / "guards" / "class_scope_reads_baseline.txt"
MODELS = class_owned_models((REPO / "app" / "models.py").read_text(encoding="utf-8"))


def test_INV_ARC_004__no_class_owned_query_in_services_or_feats_loses_class_id():
    found, baseline = scan_repository(REPO), read_baseline(BASELINE)
    grown = {key: (baseline[key], count) for key, count in found.items() if count > baseline[key]}
    assert not grown, "Class-owned queries that never name class_id (baseline -> now). Scope them by class_id:\n" + \
        "\n".join(f"{key}: {before} -> {now}" for key, (before, now) in sorted(grown.items()))


def test_the_baseline_only_shrinks():
    found, baseline = scan_repository(REPO), read_baseline(BASELINE)
    stale = {key: (count, found[key]) for key, count in baseline.items() if found[key] < count}
    assert not stale, "Lower these baseline lines to the current count:\n" + \
        "\n".join(f"{key} {now}" for key, (_, now) in sorted(stale.items()))


def test_class_owned_models_are_read_from_models_py():
    assert {"ObligationAssessment", "Seat", "Transaction", "InterpretationCycleRecord"} <= MODELS
    assert "User" not in MODELS


SCOPED = '''
def get_rent_waiver_history_for_class(class_id, limit):
    return (
        ObligationAssessment.query
        .filter(
            ObligationAssessment.class_id == class_id,
            ObligationAssessment.event_type == "WAIVED",
        )
        .limit(limit)
        .all()
    )
'''


def _unscoped(source):
    return find_unscoped(source, "app/services/x.py", MODELS)


def test_mutation_proof_reports_the_1752_shape():
    assert _unscoped(SCOPED) == Counter()
    dropped = SCOPED.replace("            ObligationAssessment.class_id == class_id,\n", "")
    assert _unscoped(dropped) == Counter(
        {"app/services/x.py::get_rent_waiver_history_for_class::ObligationAssessment": 1})


def test_mutation_proof_reports_each_query_spelling():
    for source, model in [
        ("def f(seat_id):\n    return Seat.query.filter_by(id=seat_id).first()\n", "Seat"),
        ("def f(s):\n    return s.execute(select(Transaction.amount).where(Transaction.seat_id == 1))\n",
         "Transaction"),
        ("def f():\n    return db.session.query(BillCycle).all()\n", "BillCycle"),
        ("def f(i):\n    db.session.execute(delete(Seat).where(Seat.id == i))\n", "Seat"),
        ("class S:\n    def f(self):\n        return Seat.query.count()\n", "Seat"),
    ]:
        assert sum(_unscoped(source).values()) == 1, source
        assert next(iter(_unscoped(source))).endswith(f"::{model}"), source


def test_mutation_proof_counts_a_second_query_in_the_same_function():
    one = "def f(c):\n    a = Seat.query.all()\n    b = Seat.query.filter_by(class_id=c).all()\n"
    two = one.replace("filter_by(class_id=c)", "filter_by(role='student')")
    assert _unscoped(two)["app/services/x.py::f::Seat"] == _unscoped(one)["app/services/x.py::f::Seat"] + 1


def test_queries_on_models_without_class_id_are_not_reported():
    assert _unscoped("def f(i):\n    return User.query.filter_by(id=i).first()\n") == Counter()
