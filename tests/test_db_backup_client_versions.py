"""The backup tool refuses PostgreSQL clients whose major differs from the server's.

On 2026-10-04 the first v2.1.1 pre-release backup failed verification: pg_dump 17
wrote `SET transaction_timeout`, which the PostgreSQL 14 verify database rejects.
`require_matching_clients` now refuses before any dump or restore runs.
"""
import importlib.util
import subprocess
from pathlib import Path

import pytest

TOOL_PATH = Path(__file__).resolve().parent.parent / "infra" / "db-backup" / "cth_db_backup.py"


@pytest.fixture(scope="module")
def backup_tool():
    spec = importlib.util.spec_from_file_location("cth_db_backup", TOOL_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_recovery_archive_always_excludes_credential_row_data(backup_tool):
    required = {"teacher_signup_attempts", "passkey_credentials", "credential_operations"}
    assert set(backup_tool.Config({}).exclude_table_data) == required
    config = backup_tool.Config({"CTH_BACKUP_EXCLUDE_TABLE_DATA": " passkey_credentials, , extra_table "})
    assert set(config.exclude_table_data) == required | {"extra_table"}
    assert len(config.exclude_table_data) == 4


@pytest.mark.parametrize(
    "output, major",
    [
        ("pg_dump (PostgreSQL) 14.24 (Ubuntu 14.24-0ubuntu0.22.04.1)\n", 14),
        ("pg_restore (PostgreSQL) 17.5\n", 17),
        ("pg_dump (PostgreSQL) 9.6.24\n", 9),
    ],
)
def test_db_backup_parse_pg_major_reads_the_major(backup_tool, output, major):
    assert backup_tool.parse_pg_major(output) == major


def test_db_backup_parse_pg_major_rejects_unrecognised_output(backup_tool):
    with pytest.raises(ValueError):
        backup_tool.parse_pg_major("command not found")


def test_db_backup_newer_client_than_server_is_a_mismatch(backup_tool):
    problems = backup_tool.client_version_mismatches(
        {"pg_dump": 17, "pg_restore": 14}, {"source database": 14, "verify database": 14}
    )
    assert problems == [
        "pg_dump is PostgreSQL 17, source database is 14",
        "pg_dump is PostgreSQL 17, verify database is 14",
    ]


def test_db_backup_older_client_than_server_is_a_mismatch(backup_tool):
    assert backup_tool.client_version_mismatches({"pg_restore": 14}, {"target database": 16}) == [
        "pg_restore is PostgreSQL 14, target database is 16"
    ]


def test_db_backup_matching_majors_pass(backup_tool):
    assert backup_tool.client_version_mismatches(
        {"pg_dump": 14, "pg_restore": 14}, {"source database": 14, "verify database": 14}
    ) == []


def _fake_clients(versions):
    def run(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 0, stdout=f"{cmd[0]} (PostgreSQL) {versions[cmd[0]]}\n", stderr="")

    return run


def test_db_backup_require_matching_clients_refuses_pg_dump_17_against_14(backup_tool, monkeypatch):
    monkeypatch.setattr(backup_tool.subprocess, "run", _fake_clients({"pg_dump": "17.12", "pg_restore": "17.12"}))
    monkeypatch.setattr(backup_tool, "server_major", lambda url: 14)
    with pytest.raises(RuntimeError, match="pg_dump is PostgreSQL 17, source database is 14"):
        backup_tool.require_matching_clients({"source database": "src", "verify database": "verify"})


def test_db_backup_require_matching_clients_accepts_matching_14(backup_tool, monkeypatch):
    monkeypatch.setattr(backup_tool.subprocess, "run", _fake_clients({"pg_dump": "14.25", "pg_restore": "14.25"}))
    monkeypatch.setattr(backup_tool, "server_major", lambda url: 14)
    backup_tool.require_matching_clients({"source database": "src", "verify database": "verify"})



def test_db_backup_require_matching_clients_refuses_pg_restore_14_24(backup_tool, monkeypatch):
    """CVE-2026-116314: a 14.24 pg_restore can run code from a crafted archive."""
    monkeypatch.setattr(backup_tool.subprocess, "run", _fake_clients({"pg_dump": "14.25", "pg_restore": "14.24"}))
    monkeypatch.setattr(backup_tool, "server_major", lambda url: 14)
    with pytest.raises(RuntimeError, match="CVE-2026-116314"):
        backup_tool.require_matching_clients({"target database": "target"})


@pytest.mark.parametrize(
    "output, unpatched",
    [
        ("pg_restore (PostgreSQL) 14.24 (Ubuntu 14.24-0ubuntu0.22.04.1)\n", True),
        ("pg_restore (PostgreSQL) 14.25 (Ubuntu 14.25-0ubuntu0.22.04.2)\n", False),
        ("pg_restore (PostgreSQL) 18.6\n", True),
        ("pg_restore (PostgreSQL) 18.7\n", False),
        ("pg_restore (PostgreSQL) 13.22\n", True),
        ("pg_restore (PostgreSQL) 19.0\n", False),
    ],
)
def test_db_backup_pg_restore_unpatched_uses_the_fixed_minor_per_major(backup_tool, output, unpatched):
    assert backup_tool.pg_restore_unpatched(output) is unpatched

def test_db_backup_table_counts_quotes_catalog_identifiers(backup_tool, monkeypatch):
    from psycopg2 import extensions, sql

    names = ['ordinary', 'table"with"quotes', 'x"; DROP TABLE users; --']
    queries = []

    class Cursor:
        def execute(self, query):
            queries.append(query)

        def fetchall(self):
            return [(name,) for name in names]

        def fetchone(self):
            return (7,)

    monkeypatch.setattr(extensions, "quote_ident", lambda value, context: '"' + value.replace('"', '""') + '"')
    cursor = Cursor()
    assert backup_tool.table_counts(cursor) == dict.fromkeys(names, 7)
    for name, query in zip(names, queries[1:]):
        assert isinstance(query, sql.Composed)
        assert query.as_string(cursor) == 'SELECT count(*) FROM public."' + name.replace('"', '""') + '"'
