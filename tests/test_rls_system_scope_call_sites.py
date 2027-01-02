"""System scope is entered only from the frozen operational paths (RLS plan section 3.6).

System scope lets an already authorized operation read across classes. It is not a
classroom feature and no teacher, student or hall pass request path may enter it.
Adding a call site means changing this list in review, with the reason.
"""
from __future__ import annotations

import ast
from pathlib import Path

APP = Path(__file__).resolve().parent.parent / "app"

ALLOWED = {
    # Scheduled jobs: discovery across classes, then each class's work in that class.
    ("app/scheduled_tasks.py", "run", "SCHEDULED_JOB"),
    # The sysadmin console, behind system_admin_required's own checks.
    ("app/auth.py", "decorated_function", "SYSADMIN"),
    # Teacher recovery before sign-in: reads across the teacher's classes.
    ("app/feats/teacher_recovery_feat.py", "wrapper", "TEACHER_RECOVERY"),
    # Account and class deletion: existence checks that span classes.
    ("app/services/teacher_destruction.py", "_destroy_teacher_account_rows", "ACCOUNT_DELETION"),
    ("app/services/teacher_destruction_proof.py", "destruction_scope", "ACCOUNT_DELETION"),
    ("app/utils/student_deletion.py", "delete_orphaned_users", "ACCOUNT_DELETION"),
    ("app/routes/admin.py", "_class_deletion_destroys_principal", "ACCOUNT_DELETION"),
}


def _call_sites():
    sites = set()
    for path in APP.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for func in ast.walk(tree):
            if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for node in ast.walk(func):
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                        and node.func.attr == "system_scope"):
                    op = node.args[1] if len(node.args) > 1 else None
                    op_name = op.attr if isinstance(op, ast.Attribute) else ast.dump(op) if op else None
                    sites.add((str(path.relative_to(APP.parent)), func.name, op_name))
    # A call inside a nested function is also seen from its enclosing function; keep the innermost.
    names = {}
    for site in sites:
        names.setdefault((site[0], site[2]), []).append(site[1])
    return {s for s in sites if not any(
        other != s[1] and _encloses(s[0], s[1], other) for other in names[(s[0], s[2])])}


def _encloses(path, outer, inner):
    tree = ast.parse((APP.parent / path).read_text(encoding="utf-8"))
    for func in ast.walk(tree):
        if isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)) and func.name == outer:
            return any(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == inner
                       for n in ast.walk(func) if n is not func)
    return False


def test_system_scope_is_entered_only_from_the_frozen_operational_paths():
    assert _call_sites() == ALLOWED


def test_no_request_route_module_for_teachers_students_or_hall_pass_enters_system_scope():
    for module in ("app/routes/student.py", "app/routes/main.py", "app/routes/api.py"):
        assert "system_scope(" not in (APP.parent / module).read_text(encoding="utf-8"), module
