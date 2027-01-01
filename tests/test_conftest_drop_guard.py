"""The test harness may DROP only its own local test database or its own template (tests/conftest.py)."""
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from tests.helpers.db_drop_guard import (
    droppable_test_database_refusal,
    schema_reset_refusal,
    selected_test_database_url,
)

REPO_ROOT = Path(__file__).resolve().parent.parent

URL = "postgresql://postgres:pw@localhost:5432/classroom_economy_v2_test"
PID = 4242


@pytest.mark.parametrize("name", ["classroom_economy_v2_test", "classroom_economy_v2_test_tmpl_4242", "classroom_economy_v2_test_tmpl_4242_preset0"])
def test_drop_guard_allows_the_configured_test_database_and_this_process_template(name):
    assert droppable_test_database_refusal(URL, name, PID) is None


@pytest.mark.parametrize(
    "url, name, reason",
    [
        # Production's database name, configured by mistake.
        ("postgresql://postgres:pw@localhost:5432/classroom_economy", "classroom_economy", "not named as a test"),
        # "test" in the password or host is not a test database (the app's own guard accepts these).
        ("postgresql://postgres:test@localhost:5432/classroom_economy", "classroom_economy", "not named as a test"),
        ("postgresql://u:pw@db.internal:5432/classroom_economy_v2_test", "classroom_economy_v2_test", "not local"),
        ("postgresql://u:pw@test-db.example.com:5432/x_test", "x_test", "not local"),
        ("sqlite:///classroom_test.db", "classroom_test", "not a PostgreSQL URL"),
        # A substring is not the word: "contest" contains "test".
        ("postgresql://u:pw@localhost/contest_db", "contest_db", "not named as a test"),
        (URL, "postgres", "reserved"),
        (URL, "template1", "reserved"),
        # Another database on the same server, even one named like a test database.
        (URL, "other_suite_test", "neither the configured test database"),
        # Another process's template.
        (URL, "classroom_economy_v2_test_tmpl_9999", "neither the configured test database"),
        (URL, "classroom_economy_v2_test_tmpl_9999_preset0", "neither the configured test database"),
        (URL, "classroom_economy_v2_test_tmpl_4242_preset", "neither the configured test database"),
        ("not a url", "x_test", "does not parse"),
    ],
)
def test_drop_guard_refuses(url, name, reason):
    refusal = droppable_test_database_refusal(url, name, PID)
    assert refusal is not None and reason in refusal


def test_schema_reset_allows_the_test_database():
    assert schema_reset_refusal(URL) is None


@pytest.mark.parametrize("bound, reason", [
    # An app imported before conftest repointed DATABASE_URL is bound to the dev database.
    ("postgresql://postgres:pw@localhost:5432/classroom_economy", "not named as a test"),
    ("postgresql://postgres:pw@db.example.com:5432/classroom_economy_v2_test", "is not local"),
    ("not a url", "does not parse"),
])
def test_schema_reset_refuses_a_database_that_is_not_the_local_test_database(bound, reason):
    assert reason in schema_reset_refusal(bound)


@pytest.mark.parametrize("environ, dotenv, selected", [
    ({"TEST_DATABASE_URL": "exported"}, {"TEST_DATABASE_URL": "file"}, "exported"),
    ({"DATABASE_URL": "other"}, {"TEST_DATABASE_URL": "file"}, "file"),
    ({"DATABASE_URL": "other"}, {}, None),
    # Present but empty is still the selection: no substitute, the run aborts.
    ({"TEST_DATABASE_URL": "", "DATABASE_URL": "other"}, {"TEST_DATABASE_URL": "file"}, ""),
    ({}, {}, None),
])
def test_selected_test_database_url(environ, dotenv, selected):
    assert selected_test_database_url(environ, dotenv) == selected


def test_harness_aborts_on_an_unsafe_exported_database():
    """Holds whether or not a `.env` names a safe one. Nothing listens on port 1."""
    env = dict(os.environ, TEST_DATABASE_URL="postgresql://nobody@localhost:1/guard_probe_dev")
    run = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider", __file__],
        cwd=REPO_ROOT, env=env, capture_output=True, text=True, timeout=120,
    )
    assert run.returncode != 0
    assert "Refusing to run tests" in run.stdout + run.stderr
    assert "'guard_probe_dev'" in run.stdout + run.stderr


@pytest.mark.parametrize("before", [
    "DATABASE_URL=postgresql://localhost/mine\nTEST_DATABASE_URL=postgresql://localhost/mine_test\n",
    "export DATABASE_URL = postgresql://localhost/mine\n",
    "DATABASE_URL=\n",
])
def test_post_checkout_hook_keeps_an_explicit_connection(tmp_path, before):
    assert _run_post_checkout(tmp_path, before) == before


def test_post_checkout_hook_adds_a_missing_database_url_on_its_own_line(tmp_path):
    before = "TEST_DATABASE_URL=postgresql://localhost/mine_test"  # no trailing newline
    after = _run_post_checkout(tmp_path, before).splitlines()
    assert after[0] == before
    assert after[-1].startswith("DATABASE_URL=")


def _run_post_checkout(directory, env_text):
    env_file = directory / ".env"
    env_file.write_text(env_text)
    subprocess.run([shutil.which("bash"), str(REPO_ROOT / "hooks" / "post-checkout")], cwd=directory, check=True)
    return env_file.read_text()
