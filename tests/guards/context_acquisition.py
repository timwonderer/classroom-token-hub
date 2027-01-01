"""Detection of canonical context obtained anywhere but the request boundary (DOM-IDEN-006 §IX, §X, §XII).

The request boundary resolves context once and attaches it to the request. Entry points the
framework calls with no arguments -- route handlers, request hooks, template hooks, error
handlers and the auth decorators -- read that attachment. Everything they call must be handed the
context, or the fields it needs, as an argument.

`acquisitions(path, text)` reports every place a function reaches for context itself:

- a call to `resolve_canonical_context`, `establish_request_context` or the private `_resolve`;
- a read of `g.canonical_context` (attribute, `getattr`, or `g.get`);
- a read of an authority key (`role`, and the retired `user_id` and `class_id`) from the Flask
  session, or a `session_user_id(session)` lookup. Passing `current_session_nonce` on to a locked
  recheck is not flagged.

`violations(path, text)` keeps those that sit outside an entry point. Factored out of the test so
it can be fed synthetic violations (SOP-TEST-003 §IX.A). Run as
`python3 tests/guards/context_acquisition.py` it prints the inventory for `app/`.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

RESOLVER_MODULE = "app/services/context_resolver.py"
LIMITER_MODULE = "app/extensions.py"  # shared rate-limit key functions
BOUNDARY_FUNCTION = "establish_request_context"
ACCESSOR = "resolve_canonical_context"
AUTHORITY_KEYS = {"user_id", "class_id", "role"}

# Decorator attribute names that make a function an entry point the framework calls.
_ENTRY_DECORATORS = {
    "route", "get", "post", "put", "patch", "delete",
    "before_request", "before_app_request", "after_request", "after_app_request",
    "teardown_request", "teardown_app_request", "teardown_appcontext",
    "context_processor", "app_context_processor",
    "errorhandler", "app_errorhandler",
}
# app/auth.py: the wrapper each auth decorator returns is the authenticated request boundary.
_AUTH_DECORATORS = {"login_required", "admin_required", "system_admin_required"}
# Session establishment and teardown write the session; they are not readers of authority.
_SESSION_OWNERS = {
    "app/auth.py": {
        "establish_student_session", "establish_teacher_session", "establish_sysadmin_session",
        "end_signed_in_session",
    },
    # The interface that serialises the cookie reads the role to pick its lifetime.
    "app/session_lifetime.py": None,
}


# Request hooks registered by call, ``app.before_request(fn)``, in app/__init__.py.
REGISTERED_HOOKS = {"app/routes/identity_establishment.py": {"refuse_authenticated_identity_establishment"}}


def _decorator_names(node) -> set[str]:
    names = set()
    for dec in node.decorator_list:
        target = dec.func if isinstance(dec, ast.Call) else dec
        if isinstance(target, ast.Attribute):
            names.add(target.attr)
        elif isinstance(target, ast.Name):
            names.add(target.id)
    return names


def _is_g(node) -> bool:
    return isinstance(node, ast.Name) and node.id == "g"


def _is_session(node) -> bool:
    return isinstance(node, ast.Name) and node.id in {"session", "flask_session"}


_ATTACHED = {"canonical_context", "principal_context"}


def _const(node):
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _kind(node) -> str | None:
    """What `node` acquires, or None."""
    if isinstance(node, ast.Call):
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", None)
        if name in {ACCESSOR, BOUNDARY_FUNCTION, "_resolve"} and not (
            name == "_resolve" and isinstance(func, ast.Attribute) and not _is_resolver_ref(func)
        ):
            return f"{name}()"
        if name == "getattr" and len(node.args) >= 2 and _is_g(node.args[0]) and _const(node.args[1]) in _ATTACHED:
            return f"g.{_const(node.args[1])}"
        if name == "get" and isinstance(func, ast.Attribute) and node.args:
            if _is_g(func.value) and _const(node.args[0]) in _ATTACHED:
                return f"g.{_const(node.args[0])}"
            if _is_session(func.value) and _const(node.args[0]) in AUTHORITY_KEYS:
                return f"session[{_const(node.args[0])!r}]"
        if name == "session_user_id" and node.args and _is_session(node.args[0]):
            return "session_user_id(session)"
    if isinstance(node, ast.Attribute) and node.attr in _ATTACHED and _is_g(node.value) \
            and isinstance(node.ctx, ast.Load):
        return f"g.{node.attr}"
    if isinstance(node, ast.Subscript) and _is_session(node.value) and isinstance(node.ctx, ast.Load) \
            and _const(node.slice) in AUTHORITY_KEYS:
        return f"session[{_const(node.slice)!r}]"
    return None


def _is_resolver_ref(func: ast.Attribute) -> bool:
    return isinstance(func.value, ast.Name) and func.value.id == "context_resolver"


def _key_funcs(tree) -> set[str]:
    """Functions handed to the rate limiter as ``key_func=``: the framework calls them bare."""
    return {
        kw.value.id for node in ast.walk(tree) if isinstance(node, ast.Call)
        for kw in node.keywords if kw.arg == "key_func" and isinstance(kw.value, ast.Name)
    }


def acquisitions(path: str, text: str) -> list[tuple[int, str, str, bool]]:
    """(line, enclosing function, what is acquired, inside an entry point) for each acquisition."""
    found: list[tuple[int, str, str, bool]] = []
    tree = ast.parse(text)
    key_funcs = _key_funcs(tree)

    def walk(node, func_name: str, entry: bool, params: frozenset):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                child_entry = (
                    bool(_decorator_names(child) & _ENTRY_DECORATORS)
                    or child.name in key_funcs
                    or child.name in REGISTERED_HOOKS.get(path, ())
                    or (path == LIMITER_MODULE and child.name.endswith("_limit_key"))
                    or (path == "app/auth.py" and func_name in _AUTH_DECORATORS)
                )
                for dec in child.decorator_list:
                    walk(dec, func_name, entry, params)
                args = child.args
                names = frozenset(a.arg for a in args.posonlyargs + args.args + args.kwonlyargs)
                walk(child, child.name, child_entry, names)
                continue
            kind = _kind(child)
            # A mapping the caller passed in under the name ``session`` was received, not read.
            if kind and not (kind.startswith("session") and params & {"session", "flask_session"}):
                found.append((child.lineno, func_name, kind, entry))
            walk(child, func_name, entry, params)

    walk(tree, "<module>", False, frozenset())
    return sorted(set(found))


def violations(path: str, text: str) -> list[tuple[int, str, str]]:
    """Acquisitions in `path` that are not at the request boundary."""
    if path == RESOLVER_MODULE:
        return []
    owners = _SESSION_OWNERS.get(path, ())
    out = []
    for line, func, kind, entry in acquisitions(path, text):
        if kind == f"{BOUNDARY_FUNCTION}()" or kind == "_resolve()":
            # Only the request boundary hook establishes; nothing else may, entry point or not.
            if not (path == "app/__init__.py" and func == "capture_correlation_context" and kind != "_resolve()"):
                out.append((line, func, kind))
            continue
        if entry:
            continue
        if kind.startswith("session") and (owners is None or func in owners):
            continue
        out.append((line, func, kind))
    return out


def scan(root: Path) -> dict[str, list[tuple[int, str, str]]]:
    result = {}
    for file in sorted((root / "app").rglob("*.py")):
        rel = file.relative_to(root).as_posix()
        found = violations(rel, file.read_text())
        if found:
            result[rel] = found
    return result


if __name__ == "__main__":
    repo = Path(__file__).resolve().parents[2]
    total = 0
    for rel, found in scan(repo).items():
        for line, func, kind in found:
            total += 1
            print(f"{rel}:{line}: {func}: {kind}")
    print(f"{total} acquisition(s) below the request boundary", file=sys.stderr)
    sys.exit(1 if total else 0)
