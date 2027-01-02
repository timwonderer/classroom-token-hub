"""The migrated schema enforces class isolation (RLS plan sections 3.3, 8.4, 8.6).

Catalog checks: every table that carries a class has row-level security and
policies, the policies depend on each other without a cycle, the join-code
function is a fixed-path SECURITY DEFINER that only the runtime role may run,
and the runtime role's effective privileges, PUBLIC included, are the reviewed ones.
"""
from __future__ import annotations

import re

import pytest
import sqlalchemy as sa

from tests.helpers.runtime_role import RUNTIME_ROLE

GLOBAL_BY_DESIGN = {
    "users", "passkey_credentials", "credential_operations", "issue_categories", "recovery_requests",
    "teacher_signup_attempts", "operational_events", "alembic_version",
}


def _tables(conn):
    return {row[0] for row in conn.execute(sa.text(
        "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'public' AND c.relkind = 'r'"))}


def test_every_table_is_covered_or_listed_as_global(owner_connection):
    rows = owner_connection.execute(sa.text(
        "SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity, "
        "(SELECT count(*) FROM pg_policies p WHERE p.schemaname = 'public' AND p.tablename = c.relname) "
        "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'public' AND c.relkind = 'r'")).all()
    uncovered = {name for name, enabled, _, policies in rows if not (enabled and policies)}
    assert uncovered == GLOBAL_BY_DESIGN
    # ENABLE without FORCE: the owner (migrations, restores) is not bound; the runtime role owns nothing.
    assert not any(forced for _, _, forced, _ in rows)


def test_every_table_with_a_class_column_is_covered(owner_connection):
    with_class = {row[0] for row in owner_connection.execute(sa.text(
        "SELECT table_name FROM information_schema.columns WHERE table_schema = 'public' "
        "AND column_name IN ('class_id', 'class_public_id')"))}
    covered = _tables(owner_connection) - GLOBAL_BY_DESIGN
    # users.last_active_class_id is a pointer on a global table, not a class row.
    assert with_class - {"users"} <= covered


def test_policies_have_no_dependency_cycle(owner_connection):
    tables = _tables(owner_connection)
    edges = {}
    for table, qual, check in owner_connection.execute(sa.text(
            "SELECT tablename, coalesce(qual, ''), coalesce(with_check, '') FROM pg_policies "
            "WHERE schemaname = 'public'")):
        for ref in re.findall(r"\b(?:public\.)?([a-z_]+)\s+[a-z]\b", qual + " " + check):
            if ref in tables and ref != table:
                edges.setdefault(table, set()).add(ref)

    def visit(node, path):
        assert node not in path, f"policy cycle: {' -> '.join(path + [node])}"
        for nxt in edges.get(node, ()):
            visit(nxt, path + [node])

    for table in edges:
        visit(table, [])
    # The expected one-way graph (RLS plan 8.4).
    assert edges == {
        "classes": {"seats"},
        "store_item_visibility": {"seats"},
        "issues": {"classes"},
        "issue_status_history": {"issues"},
        "issue_resolution_actions": {"issues"},
        "ticket_correlation_pack": {"issues"},
    }


@pytest.mark.parametrize("function", ["cth_class_id_for_join_code", "cth_class_id_for_public_id"])
def test_lookup_function_is_fixed_path_and_runtime_only(owner_connection, function):
    prosecdef, config = owner_connection.execute(sa.text(
        "SELECT prosecdef, proconfig FROM pg_proc WHERE proname = :f"), {"f": function}).one()
    assert prosecdef is True
    assert config == ["search_path=pg_catalog, pg_temp"]
    grantees = {row[0] for row in owner_connection.execute(sa.text(
        "SELECT CASE a.grantee WHEN 0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END "
        "FROM pg_proc p, LATERAL aclexplode(coalesce(p.proacl, acldefault('f', p.proowner))) a "
        "WHERE p.proname = :f AND a.privilege_type = 'EXECUTE'"), {"f": function})}
    owner = owner_connection.execute(sa.text("SELECT current_user")).scalar()
    assert grantees == {owner, RUNTIME_ROLE}


def test_runtime_role_effective_privileges(owner_connection):
    def has(sql, **params):
        return owner_connection.execute(sa.text(sql), {"r": RUNTIME_ROLE, **params}).scalar()

    assert has("SELECT has_schema_privilege(:r, 'public', 'USAGE')") is True
    assert has("SELECT has_schema_privilege(:r, 'public', 'CREATE')") is False
    # PUBLIC gets nothing on the schema.
    public_schema = {row[0] for row in owner_connection.execute(sa.text(
        "SELECT a.privilege_type FROM pg_namespace n, "
        "LATERAL aclexplode(coalesce(n.nspacl, acldefault('n', n.nspowner))) a "
        "WHERE n.nspname = 'public' AND a.grantee = 0"))}
    assert public_schema == set()
    assert has("SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
               "WHERE n.nspname = 'public' AND c.relowner = to_regrole(:r)") == 0
    for table in sorted(_tables(owner_connection)):
        for privilege in ("TRUNCATE", "REFERENCES", "TRIGGER"):
            assert has("SELECT has_table_privilege(:r, :t, :p)", t=f"public.{table}", p=privilege) is False, (table, privilege)
    assert has("SELECT has_table_privilege(:r, 'public.alembic_version', 'UPDATE')") is False
    assert has("SELECT has_table_privilege(:r, 'public.audit_events', 'UPDATE')") is False
    assert has("SELECT has_table_privilege(:r, 'public.audit_events', 'DELETE')") is False
    # Every table the app uses is usable: a missed grant on a new table shows up here.
    for table in sorted(_tables(owner_connection)):
        assert has("SELECT has_table_privilege(:r, :t, 'SELECT')", t=f"public.{table}") is True, table
    attrs = owner_connection.execute(sa.text(
        "SELECT rolsuper, rolbypassrls, rolcreaterole, rolcreatedb, "
        "(SELECT count(*) FROM pg_auth_members WHERE member = r.oid) FROM pg_roles r WHERE rolname = :r"),
        {"r": RUNTIME_ROLE}).one()
    assert tuple(attrs) == (False, False, False, False, 0)
