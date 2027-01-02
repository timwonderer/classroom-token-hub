"""Detection of a context's Seat read without that context's class scope.

`violations(text)` reports every read of ``Seat`` keyed by a context's ``seat_id`` -- directly or
through a local alias -- that does not also restrict ``class_id``: any ``get(Seat, ...)`` /
``Seat.query.get(...)`` (a primary-key read cannot be scoped), and ``filter_by(id=...)`` /
``filter(Seat.id == ...)`` queries whose required conditions include neither the same context's
``class_id`` nor a bare name (a ``class_id`` passed in). A query held in a variable is judged where it is used. The way to read it is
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


def _context_of(node, attr: str, aliases: dict) -> set[str]:
    """The contexts whose `attr` (``seat_id`` / ``class_id``) this expression may hold."""
    if isinstance(node, ast.Name):
        return aliases.get(node.id, {}).get(attr, set())
    if isinstance(node, ast.Attribute):
        if node.attr == attr and _CONTEXT_NAME.search(_name(node.value) or ""):
            return {ast.unparse(node.value)}
        return set()
    parts = []
    if isinstance(node, ast.Call):
        func = _name(node.func)
        if func == "getattr" and len(node.args) >= 2:
            key, owner = node.args[1], node.args[0]
        elif func == "get" and isinstance(node.func, ast.Attribute) and node.args:
            key, owner = node.args[0], node.func.value
        else:
            parts = node.args if func == "int" else []
            key = owner = None
        if (isinstance(key, ast.Constant) and key.value == attr
                and _CONTEXT_NAME.search(_name(owner) or "")):
            return {ast.unparse(owner)}
    elif isinstance(node, ast.IfExp):
        parts = [node.body, node.orelse]
    elif isinstance(node, ast.BoolOp):
        parts = node.values
    return set().union(*(_context_of(part, attr, aliases) for part in parts))


_UNTRACED = "?"


def _class_of(node, aliases: dict) -> set[str]:
    """The contexts a class condition's value may come from, or `_UNTRACED` for another bare name."""
    found = _context_of(node, "class_id", aliases)
    # shortcut: a bare name's origin is not traced beyond this function's context aliases.
    return found or ({_UNTRACED} if isinstance(node, ast.Name) else set())


def _chain(node):
    """(root name, calls, root node) of ``Root.query.filter(...).first()``-shaped expressions."""
    calls = []
    while isinstance(node, (ast.Call, ast.Attribute)):
        if isinstance(node, ast.Call):
            calls.append(node)
            # ``db.session.query(Seat)`` is rooted at the model it queries.
            if _name(node.func) in {"query", "select"} and node.args:
                return _name(node.args[0]), calls, node.args[0]
            node = node.func
        else:
            node = node.value
    return _name(node), calls, node


def _is_seat_column(node, column: str) -> bool:
    return isinstance(node, ast.Attribute) and node.attr == column and _name(node.value) == "Seat"


def _conjuncts(node):
    """The conditions every row must satisfy: ``and_(...)`` and ``&`` split, nothing under ``or``."""
    if isinstance(node, ast.Call) and _name(node.func) == "and_":
        for arg in node.args:
            yield from _conjuncts(arg)
    elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitAnd):
        yield from _conjuncts(node.left)
        yield from _conjuncts(node.right)
    else:
        yield node


def _compared(node, column: str, aliases: dict) -> set[str]:
    """Contexts in ``Seat.<column> == <context value>``, either way round."""
    if not (isinstance(node, ast.Compare) and isinstance(node.ops[0], ast.Eq)):
        return set()
    sides = (node.left, node.comparators[0])
    if not any(_is_seat_column(s, column) for s in sides):
        return set()
    return set().union(*(
        _class_of(s, aliases) if column == "class_id" else _context_of(s, "seat_id", aliases)
        for s in sides if not _is_seat_column(s, column)))


def _predicates(calls, aliases: dict) -> tuple[set[str], set[str]]:
    """(contexts whose seat_id keys the query, contexts whose class_id restricts it)."""
    by_id, by_class = set(), set()
    for call in calls:
        func = _name(call.func)
        if func == "filter_by":
            for kw in call.keywords:
                if kw.arg == "id":
                    by_id |= _context_of(kw.value, "seat_id", aliases)
                elif kw.arg == "class_id":
                    by_class |= _class_of(kw.value, aliases)
        elif func in {"filter", "where"}:
            for arg in call.args:
                for condition in _conjuncts(arg):
                    by_class |= _compared(condition, "class_id", aliases)
        for node in ast.walk(call):  # a seat id anywhere in the condition still makes it a seat read
            by_id |= _compared(node, "id", aliases)
    return by_id, by_class


_EXECUTORS = {"all", "count", "delete", "first", "first_or_404", "one", "one_or_404", "one_or_none",
              "paginate", "scalar", "scalar_one", "scalar_one_or_none", "scalars", "update"}


def _argument(call, position: int, keyword: str):
    if len(call.args) > position:
        return call.args[position]
    return next((kw.value for kw in call.keywords if kw.arg == keyword), None)


def _scan_scope(body, found: set[int]) -> None:
    """One function (or the module), statement by statement in source order.

    shortcut: no data-flow analysis -- a branch or loop only adds to what a name may hold, and a
    query stays scoped after a branch only if every assignment seen scoped it.
    """
    aliases: dict[str, dict[str, set[str]]] = {}
    queries: dict[str, tuple[set[str], set[str]]] = {}  # variable -> predicates of an unexecuted query

    def judge(line, by_id, by_class):
        if by_id - by_class and _UNTRACED not in by_class:
            found.add(line)

    def expression(expr, target: str | None):
        """Judge the reads in `expr`; return the predicates if it only builds `target`'s query."""
        built = None
        inner: set[int] = set()  # nodes already judged as part of an outer chain
        pending = [expr]
        while pending:
            node = pending.pop(0)
            pending.extend(ast.iter_child_nodes(node))
            if isinstance(node, ast.Name) and node.id in queries and id(node) not in inner:
                judge(node.lineno, *queries[node.id])
            if not isinstance(node, ast.Call):
                continue
            root, calls, base = _chain(node)
            if _name(node.func) in _GETTERS:
                ident = None
                if _name(_argument(node, 0, "entity")) == "Seat":
                    ident = _argument(node, 1, "ident")
                elif root == "Seat" or root in queries:
                    ident = _argument(node, 0, "ident")
                if ident is not None and _context_of(ident, "seat_id", aliases):
                    found.add(node.lineno)
            if id(node) in inner or (root != "Seat" and root not in queries):
                continue
            inner.update(id(c) for c in calls)
            inner.add(id(base))
            by_id, by_class = _predicates(calls, aliases)
            held = queries.get(root, (set(), set()))
            by_id, by_class = by_id | held[0], by_class | held[1]
            if node is expr and target and not any(_name(c.func) in _EXECUTORS | _GETTERS for c in calls):
                built = (by_id, by_class)
            else:
                judge(node.lineno, by_id, by_class)
        return built

    def assign(name: str, value, built, conditional: bool):
        held = {attr: _context_of(value, attr, aliases) for attr in ("seat_id", "class_id")}
        if conditional:
            held = {attr: ids | aliases.get(name, {}).get(attr, set()) for attr, ids in held.items()}
            if built and name in queries:
                built = (built[0] | queries[name][0], built[1] & queries[name][1])
            built = built or queries.get(name)
        aliases[name] = held
        if built:
            queries[name] = built
        else:
            queries.pop(name, None)

    def statement(node, conditional: bool):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            return  # its own scope
        targets, value = [], None
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets, value = [node.target], node.value
        names = [t.id for t in targets if isinstance(t, ast.Name)]
        built = None
        nested = []
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.stmt, ast.excepthandler, ast.match_case)):
                nested.append(child)
            elif child is value:
                built = expression(child, names[0] if names else None)
            elif child not in targets:
                expression(child, None)
        for name in names:
            assign(name, value, built, conditional)
        for child in nested:
            statement(child, conditional or not isinstance(node, (ast.With, ast.AsyncWith, ast.ClassDef)))

    for node in body:
        statement(node, False)


def violations(text: str) -> list[int]:
    """Line numbers of context-seat reads in `text` that carry no class scope."""
    tree = ast.parse(text)
    found: set[int] = set()
    scopes = [tree] + [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    for scope in scopes:
        _scan_scope(scope.body, found)
    return sorted(found)


def scan(root: Path) -> dict[str, list[int]]:
    result = {}
    for file in sorted((root / "app").rglob("*.py")):
        if found := violations(file.read_text()):
            result[file.relative_to(root).as_posix()] = found
    return result
