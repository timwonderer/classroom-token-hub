"""Detection of a context's Seat read without that context's class scope.

`violations(text)` reports every read of ``Seat`` keyed by a context's ``seat_id`` -- directly or
through a local alias -- that does not also restrict ``class_id``: any ``get(Seat, ...)`` /
``Seat.query.get(...)`` (a primary-key read cannot be scoped), and ``filter_by(id=...)`` /
``filter(Seat.id == ...)`` chains with no ``class_id`` condition. The way to read it is
``identity_service.get_context_seat``.

It reads text only: a "context" is a name ending in ``context`` or ``ctx``, and aliases are
followed within one function. A pure function so it can be fed synthetic violations
(SOP-TEST-003 §IX.A).
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

_CONTEXT_NAME = re.compile(r"(context|ctx)$")
_GETTERS = {"get", "get_or_404", "get_one"}


def _name(node) -> str | None:
    if isinstance(node, ast.Attribute):
        return node.attr
    return node.id if isinstance(node, ast.Name) else None


def _is_context_seat_id(node, aliases: set[str]) -> bool:
    if isinstance(node, ast.Name):
        return node.id in aliases
    if isinstance(node, ast.Attribute):
        return node.attr == "seat_id" and bool(_CONTEXT_NAME.search(_name(node.value) or ""))
    if isinstance(node, ast.Call):
        func = _name(node.func)
        if func == "getattr" and len(node.args) >= 2:
            key, owner = node.args[1], node.args[0]
        elif func == "get" and isinstance(node.func, ast.Attribute) and node.args:
            key, owner = node.args[0], node.func.value
        else:
            return func == "int" and any(_is_context_seat_id(a, aliases) for a in node.args)
        return (isinstance(key, ast.Constant) and key.value == "seat_id"
                and bool(_CONTEXT_NAME.search(_name(owner) or "")))
    if isinstance(node, ast.IfExp):
        return _is_context_seat_id(node.body, aliases) or _is_context_seat_id(node.orelse, aliases)
    if isinstance(node, ast.BoolOp):
        return any(_is_context_seat_id(v, aliases) for v in node.values)
    return False


def _own_nodes(scope):
    """Nodes of one function (or the module), not descending into nested functions."""
    pending = list(ast.iter_child_nodes(scope))
    while pending:
        node = pending.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        yield node
        pending.extend(ast.iter_child_nodes(node))


def _chain(node):
    """(root name, calls) of ``Root.query.filter(...).first()``-shaped expressions."""
    calls = []
    while isinstance(node, (ast.Call, ast.Attribute)):
        if isinstance(node, ast.Call):
            calls.append(node)
            # ``db.session.query(Seat)`` is rooted at the model it queries.
            if _name(node.func) in {"query", "select"} and node.args:
                return _name(node.args[0]), calls
            node = node.func
        else:
            node = node.value
    return _name(node), calls


def _is_seat_column(node, column: str) -> bool:
    return isinstance(node, ast.Attribute) and node.attr == column and _name(node.value) == "Seat"


def violations(text: str) -> list[int]:
    """Line numbers of context-seat reads in `text` that carry no class scope."""
    tree = ast.parse(text)
    found: set[int] = set()
    scopes = [tree] + [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    for scope in scopes:
        nodes = list(_own_nodes(scope))
        aliases: set[str] = set()
        for _ in range(3):  # alias of an alias
            aliases |= {
                t.id for n in nodes if isinstance(n, ast.Assign) and _is_context_seat_id(n.value, aliases)
                for t in n.targets if isinstance(t, ast.Name)
            } | {  # annotated form: seat_id: int = context.seat_id
                n.target.id for n in nodes
                if isinstance(n, ast.AnnAssign) and n.value is not None
                and isinstance(n.target, ast.Name) and _is_context_seat_id(n.value, aliases)
            }
        inner: set[int] = set()  # calls already judged as part of an outer chain
        for node in sorted((n for n in nodes if isinstance(n, ast.Call)),
                           key=lambda n: (n.lineno, n.col_offset, -(n.end_lineno or 0), -(n.end_col_offset or 0))):
            root, calls = _chain(node)
            if _name(node.func) in _GETTERS:
                args = node.args
                if len(args) >= 2 and _name(args[0]) == "Seat" and _is_context_seat_id(args[1], aliases):
                    found.add(node.lineno)
                elif root == "Seat" and args and _is_context_seat_id(args[0], aliases):
                    found.add(node.lineno)
            if root != "Seat" or id(node) in inner:
                continue
            inner.update(id(c) for c in calls)
            by_id = scoped = False
            for call in calls:
                if _name(call.func) == "filter_by":
                    for kw in call.keywords:
                        by_id |= kw.arg == "id" and _is_context_seat_id(kw.value, aliases)
                        scoped |= kw.arg == "class_id"
                for arg in ast.walk(call):
                    if isinstance(arg, ast.Compare) and isinstance(arg.ops[0], ast.Eq):
                        sides = (arg.left, arg.comparators[0])
                        by_id |= (any(_is_seat_column(s, "id") for s in sides)
                                  and any(_is_context_seat_id(s, aliases) for s in sides))
                        scoped |= any(_is_seat_column(s, "class_id") for s in sides)
            if by_id and not scoped:
                found.add(node.lineno)
    return sorted(found)


def scan(root: Path) -> dict[str, list[int]]:
    result = {}
    for file in sorted((root / "app").rglob("*.py")):
        if found := violations(file.read_text()):
            result[file.relative_to(root).as_posix()] = found
    return result
