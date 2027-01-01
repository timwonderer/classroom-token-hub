"""DOM-IDEN-006 §IX, §X, §XII: context is resolved at the request boundary and handed down.

Structural guard plus its mutation proof (SOP-TEST-003 §IX.A). The detector lives in
``tests/guards/context_acquisition.py``.
"""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

from tests.guards.context_acquisition import REGISTERED_HOOKS, scan, violations

REPO = Path(__file__).resolve().parents[1]


def _found(path: str, source: str) -> list[tuple[str, str]]:
    return [(func, kind) for _line, func, kind in violations(path, textwrap.dedent(source))]


def test_DOM_IDEN_006__no_helper_in_app_acquires_context_for_itself():
    found = scan(REPO)
    assert not found, "Context acquired below the request boundary:\n" + "\n".join(
        f"{path}:{line}: {func}: {kind}" for path, hits in found.items() for line, func, kind in hits
    )


def test_DOM_IDEN_006__hooks_the_guard_trusts_are_registered_as_request_hooks():
    registered = (REPO / "app/__init__.py").read_text()
    for names in REGISTERED_HOOKS.values():
        for name in names:
            assert f"app.before_request({name})" in registered


@pytest.mark.parametrize("source, expected", [
    # The spelling a future helper would really use.
    ("""
     def _seat_for_page():
         context = resolve_canonical_context()
         return context.seat_id
     """, [("_seat_for_page", "resolve_canonical_context()")]),
    ("""
     def _class_for_page():
         return getattr(g, "canonical_context", None).class_id
     """, [("_class_for_page", "g.canonical_context")]),
    ("""
     def _class_for_page():
         return g.canonical_context.class_id
     """, [("_class_for_page", "g.canonical_context")]),
    ("""
     def _who():
         return g.get("principal_context")
     """, [("_who", "g.principal_context")]),
    ("""
     def _scope():
         return session.get("class_id")
     """, [("_scope", "session['class_id']")]),
    ("""
     def _actor():
         return session["user_id"]
     """, [("_actor", "session['user_id']")]),
    # How the principal is named today.
    ("""
     def _actor():
         return session_user_id(session)
     """, [("_actor", "session_user_id(session)")]),
    # A second resolution is refused even inside a route handler.
    ("""
     @bp.route("/x")
     def page():
         return establish_request_context()
     """, [("page", "establish_request_context()")]),
    ("""
     @bp.route("/x")
     def page():
         return context_resolver._resolve()
     """, [("page", "_resolve()")]),
    # A helper nested in a route handler is still a helper.
    ("""
     @bp.route("/x")
     def page():
         def inner():
             return g.canonical_context
         return inner()
     """, [("inner", "g.canonical_context")]),
])
def test_DOM_IDEN_006__guard_reports_a_helper_that_acquires_context(source, expected):
    assert sorted(set(_found("app/routes/example.py", source))) == sorted(expected)


@pytest.mark.parametrize("source", [
    # Entry points the framework calls bare read the attachment.
    """
    @bp.route("/x")
    def page():
        context = resolve_canonical_context()
        return _render(context, g.canonical_context, getattr(g, "principal_context", None))
    """,
    """
    @app.context_processor
    def inject():
        return {"class_id": getattr(g, "canonical_context", None)}
    """,
    """
    def by_teacher():
        return g.principal_context.user_id

    @bp.route("/x")
    @limiter.limit("1 per hour", key_func=by_teacher)
    def page():
        return ""
    """,
    # Helpers that receive what they need.
    """
    def _seat_for_page(context):
        return context.seat_id

    def user_of(session):
        return session.get("user_id")
    """,
    # Writing the session is not reading authority from it.
    """
    def _remember(value):
        session["class_id"] = value
        g.canonical_context = value
    """,
])
def test_DOM_IDEN_006__guard_accepts_boundary_reads_and_explicit_inputs(source):
    assert _found("app/routes/example.py", source) == []


def test_DOM_IDEN_006__only_the_boundary_hook_may_establish():
    source = """
    @app.before_request
    def capture_correlation_context():
        establish_request_context()

    @app.before_request
    def another_hook():
        establish_request_context()
    """
    assert _found("app/__init__.py", source) == [("another_hook", "establish_request_context()")]
