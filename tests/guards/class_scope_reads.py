"""Detection of class-owned queries that never name ``class_id`` (#1940).

#1752 removed the ``class_id`` condition from eleven obligation queries and every PR check
passed. This detector lists, for ``app/services`` and ``app/feats``, each query on a model
that carries a ``class_id`` column whose ``filter``/``filter_by``/``where``/``join``/``having``
arguments never mention ``class_id``. Queries that
already lack it are frozen in a baseline as counts per function, so a query that loses its
``class_id`` raises a count and fails. The baseline only shrinks: a branch's copy is compared
with the copy on its base revision, so a count cannot be raised to make a new query pass.

Factored out of the test so it can be fed a synthetic violation (SOP-TEST-003 §IX.A). It
recognises ``Model.query``, and ``query``/``select``/``delete``/``update`` calls whose first
argument is the model or one of its columns, bare or inside an aggregate. It reads text only: a query scoped through a
variable built elsewhere, or through a join, is reported and belongs in the baseline.
"""

from __future__ import annotations

import ast
from collections import Counter
from pathlib import Path

SCANNED = ("app/services", "app/feats")
_BUILDERS = frozenset({"query", "select", "delete", "update"})
# Chain calls whose arguments restrict rows. A class_id that is only selected, grouped or ordered
# by does not scope the query.
# An outer join's ON clause keeps unmatched rows, so ``outerjoin`` and ``join(isouter=True)`` do not.
_PREDICATES = frozenset({"filter", "filter_by", "where", "join", "having"})


def class_owned_models(models_source: str) -> frozenset[str]:
    """Model classes in ``app/models.py`` that declare a ``class_id`` column."""
    owned = set()
    for node in ast.parse(models_source).body:
        if isinstance(node, ast.ClassDef):
            for stmt in node.body:
                targets = stmt.targets if isinstance(stmt, ast.Assign) else []
                if any(isinstance(t, ast.Name) and t.id == "class_id" for t in targets):
                    owned.add(node.name)
    return frozenset(owned)


def _root_model(node: ast.AST, models: frozenset[str]) -> str | None:
    while isinstance(node, ast.Attribute):
        node = node.value
    return node.id if isinstance(node, ast.Name) and node.id in models else None


def _queried_model(node: ast.AST, models: frozenset[str]) -> str | None:
    if isinstance(node, ast.Attribute) and node.attr == "query":
        return _root_model(node.value, models)
    if isinstance(node, ast.Call) and node.args:
        name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", None)
        if name in _BUILDERS:
            # Any column of the model, bare or inside an aggregate such as ``func.sum(Model.col)``,
            # but not inside a nested query: ``query(Model.query.filter(...).exists())`` is one query.
            pending = [node.args[0]]
            while pending:
                arg = pending.pop()
                if arg is not node.args[0] and _is_query_chain(arg, models):
                    continue
                if isinstance(arg, (ast.Attribute, ast.Name)) and (model := _root_model(arg, models)):
                    return model
                pending.extend(ast.iter_child_nodes(arg))
            return None
    return None


def _is_query_chain(node: ast.AST, models: frozenset[str]) -> bool:
    """Whether ``node`` is a query or a call/attribute chained onto one (``Model.query.filter(...)``)."""
    while not _queried_model(node, models):
        if isinstance(node, ast.Call):
            node = node.func
        elif isinstance(node, ast.Attribute):
            node = node.value
        else:
            return False
    return True


def find_unscoped(source: str, path: str, models: frozenset[str]) -> Counter:
    """``path::function::Model`` -> number of queries there that never mention ``class_id``."""
    tree = ast.parse(source)
    parents: dict[ast.AST, ast.AST] = {}
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            parents[child] = parent

    # ``alias = aliased(Model)`` anywhere in the file queries Model under another name.
    aliases = {
        target.id: stmt.value.args[0].id
        for stmt in ast.walk(tree)
        if isinstance(stmt, ast.Assign) and isinstance(stmt.value, ast.Call) and stmt.value.args
        and getattr(stmt.value.func, "id", getattr(stmt.value.func, "attr", None)) == "aliased"
        and isinstance(stmt.value.args[0], ast.Name) and stmt.value.args[0].id in models
        for target in stmt.targets if isinstance(target, ast.Name)
    }
    models = models | frozenset(aliases)

    found: Counter = Counter()
    for node in ast.walk(tree):
        model = _queried_model(node, models)
        if model is None:
            continue
        model = aliases.get(model, model)
        # The predicates of the query's own chain (``.filter(...).all()``): a sibling query, the
        # enclosing expression, or a projected class_id column must not count as this query's scope.
        expr, predicates = node, []
        while True:
            up = parents.get(expr)
            if not (isinstance(up, ast.Attribute) and up.value is expr
                    or isinstance(up, ast.Call) and up.func is expr):
                break
            if (isinstance(up, ast.Call) and isinstance(up.func, ast.Attribute) and up.func.attr in _PREDICATES
                    and not any(k.arg in ("isouter", "full") for k in up.keywords)):
                predicates += [*up.args, *up.keywords]
            expr = up
        if any("class_id" in ast.unparse(arg) for arg in predicates):
            continue
        scope, up = [], parents.get(node)
        while up is not None:
            if isinstance(up, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                scope.append(up.name)
            up = parents.get(up)
        found[f"{path}::{'.'.join(reversed(scope)) or '<module>'}::{model}"] += 1
    return found


def scan_repository(root: Path) -> Counter:
    models = class_owned_models((root / "app" / "models.py").read_text(encoding="utf-8"))
    found: Counter = Counter()
    for base in SCANNED:
        for file in sorted((root / base).rglob("*.py")):
            rel = file.relative_to(root).as_posix()
            found.update(find_unscoped(file.read_text(encoding="utf-8"), rel, models))
    return found


def read_baseline(text: str) -> Counter:
    baseline: Counter = Counter()
    for line in text.splitlines():
        if line.strip() and not line.startswith("#"):
            key, count = line.rsplit(" ", 1)
            baseline[key] = int(count)
    return baseline


def baseline_growth(proposed: Counter, approved: Counter) -> dict[str, tuple[int, int]]:
    """Baseline lines a branch added or raised over the approved (base-revision) baseline."""
    return {key: (approved[key], count) for key, count in proposed.items() if count > approved[key]}
