"""#1940: a class-owned query in services or FEATs cannot lose its class_id condition unnoticed.

#1752 dropped `class_id` from eleven obligation queries (INV-ARC-004) and every PR check passed.
The detector in tests/guards/class_scope_reads.py reports all eleven against the pre-#1936 file.
"""
import os
import subprocess
from collections import Counter
from pathlib import Path

from tests.guards.class_scope_reads import (
    baseline_growth,
    class_owned_models,
    find_unscoped,
    read_baseline,
    scan_repository,
)

REPO = Path(__file__).resolve().parent.parent
BASELINE = REPO / "tests" / "guards" / "class_scope_reads_baseline.txt"
BASELINE_PATH = "tests/guards/class_scope_reads_baseline.txt"
MODELS = class_owned_models((REPO / "app" / "models.py").read_text(encoding="utf-8"))


def _git(*args):
    return subprocess.run(["git", *args], cwd=REPO, check=True, capture_output=True, text=True).stdout


def _approved_baseline():
    """The baseline on the base revision; CI passes the PR's base, as for the Jinja guard."""
    base = os.environ.get("CLASS_SCOPE_GUARD_BASE_SHA")
    if base:
        if len(base) != 40 or any(c not in "0123456789abcdef" for c in base):
            raise ValueError("CLASS_SCOPE_GUARD_BASE_SHA must be a complete commit SHA")
    else:
        base = _git("merge-base", "HEAD", "origin/main").strip()
    if not _git("ls-tree", "--name-only", base, "--", BASELINE_PATH).strip():
        return None  # adoption: the base has no baseline yet, so this branch's copy is the one under review
    return read_baseline(_git("show", f"{base}:{BASELINE_PATH}"))


def test_INV_ARC_004__no_class_owned_query_in_services_or_feats_loses_class_id():
    found, baseline = scan_repository(REPO), read_baseline(BASELINE.read_text(encoding="utf-8"))
    grown = {key: (baseline[key], count) for key, count in found.items() if count > baseline[key]}
    assert not grown, "Class-owned queries that never name class_id (baseline -> now). Scope them by class_id:\n" + \
        "\n".join(f"{key}: {before} -> {now}" for key, (before, now) in sorted(grown.items()))


def test_the_baseline_is_never_raised_over_the_base_revision():
    approved = _approved_baseline()
    proposed = read_baseline(BASELINE.read_text(encoding="utf-8"))
    grown = baseline_growth(proposed, approved if approved is not None else proposed)
    assert not grown, "Baseline lines added or raised over the base revision; scope the query instead:\n" + \
        "\n".join(f"{key}: {before} -> {now}" for key, (before, now) in sorted(grown.items()))


def test_mutation_proof_a_raised_or_added_baseline_line_is_growth():
    approved = Counter({"a::f::Seat": 2})
    assert baseline_growth(Counter({"a::f::Seat": 1}), approved) == {}
    assert baseline_growth(Counter({"a::f::Seat": 3}), approved) == {"a::f::Seat": (2, 3)}
    assert baseline_growth(Counter({"a::f::Seat": 2, "b::g::Seat": 1}), approved) == {"b::g::Seat": (0, 1)}


def test_stale_baseline_lines_are_lowered():
    found, baseline = scan_repository(REPO), read_baseline(BASELINE.read_text(encoding="utf-8"))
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
        ("def f(s):\n    return db.session.query(db.func.sum(Transaction.amount_cents)).filter(\n"
         "        Transaction.seat_id == s).scalar()\n", "Transaction"),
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


def test_mutation_proof_class_id_outside_the_query_predicates_does_not_scope_it():
    for source in [
        'def f(class_id):\n    return {"class_id": class_id, "seats": Seat.query.filter_by(role="s").all()}\n',
        "def f(c):\n    return Seat.query.filter_by(class_id=c).all() + Seat.query.all()\n",
        "def f(s):\n    return db.session.query(Seat.class_id, Seat.id).filter(Seat.id == s)"
        ".group_by(Seat.class_id).order_by(Seat.class_id).all()\n",
    ]:
        assert _unscoped(source) == Counter({"app/services/x.py::f::Seat": 1}), source


def test_a_scoped_exists_query_is_not_reported_again_through_its_wrapper():
    scoped = "def f(c):\n    return db.session.query(Seat.query.filter_by(class_id=c).exists()).scalar()\n"
    assert _unscoped(scoped) == Counter()
    assert _unscoped(scoped.replace("class_id=c", "role=c")) == Counter({"app/services/x.py::f::Seat": 1})


def test_mutation_proof_an_outer_join_condition_does_not_scope_a_query():
    for join in ("outerjoin(p, Seat.class_id == p.c.class_id)", "join(p, Seat.class_id == p.c.class_id, isouter=True)"):
        source = f"def f():\n    return db.session.query(Seat.id).{join}.all()\n"
        assert _unscoped(source) == Counter({"app/services/x.py::f::Seat": 1}), source
    inner = "def f():\n    return db.session.query(Seat.id).join(p, Seat.class_id == p.c.class_id).all()\n"
    assert _unscoped(inner) == Counter()


def test_mutation_proof_a_query_through_an_alias_is_reported_as_its_model():
    scoped = ("def f(c):\n    t = aliased(EntitlementEvent)\n"
              "    return db.session.query(t.event_id).filter(t.class_id == c).all()\n")
    assert _unscoped(scoped) == Counter()
    assert _unscoped(scoped.replace("t.class_id == c", "t.seat_id == c")) == Counter(
        {"app/services/x.py::f::EntitlementEvent": 1})
