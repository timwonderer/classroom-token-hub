import os
import csv
import re
import statistics
import subprocess
import sys
import uuid
import warnings
from datetime import datetime, timezone
from pathlib import Path
from dotenv import dotenv_values, load_dotenv

# Phase 1 FEATBypass instrumentation (opt-in). When FEAT_BYPASS_AUDIT=1, the
# audit plugin is registered, which hooks SQLAlchemy `before_flush` to record
# every bypass-hidden mutation and emit a report at session end. See
# docs/TRACKING/V2_FEAT_BYPASS_DEFAULT_FLIP_PLAN.md for context.
if os.environ.get("FEAT_BYPASS_AUDIT"):
    pytest_plugins = ["tests._feat_bypass_audit"]

# Load environment variables from the project root .env file
PROJECT_ROOT = Path(__file__).resolve().parent.parent
DOTENV_PATH = PROJECT_ROOT / ".env"
load_dotenv(dotenv_path=DOTENV_PATH)

# Read TEST_DATABASE_URL directly from .env so tests can use the dedicated test DB
dotenv_config = dotenv_values(DOTENV_PATH)
test_database_url = (
    dotenv_config.get("TEST_DATABASE_URL")
    or os.environ.get("TEST_DATABASE_URL")
    or os.environ.get("DATABASE_URL")  # CI sets DATABASE_URL; accept it when TEST_DATABASE_URL is absent
)
if not test_database_url:
    raise RuntimeError("TEST_DATABASE_URL must be set in .env for tests.")

# tests/simulated/ needs a persistent, local-only seeded database
# (SIMULATED_DB_URL) that CI never configures -- a bare `pytest` (as
# .github/workflows/full-suite.yml runs) must not even descend into that
# directory when it is absent, since importing its own conftest.py to skip
# gracefully from *inside* still aborts the whole collection (pytest.skip()
# during conftest import raises Skipped uncaught, unlike inside a test
# module). collect_ignore_glob, checked here in the parent conftest before
# ever entering the subdirectory, is the mechanism that actually works.
if not (dotenv_config.get("SIMULATED_DB_URL") or os.environ.get("SIMULATED_DB_URL")):
    collect_ignore_glob = ["simulated"]

# Override env vars for testing
os.environ["SECRET_KEY"] = "test-secret"
os.environ["TEST_DATABASE_URL"] = test_database_url
os.environ["DATABASE_URL"] = test_database_url
os.environ["FLASK_ENV"] = "testing"
os.environ["PEPPER_KEY"] = "test-primary-pepper"
os.environ["PEPPER_LEGACY_KEYS"] = "legacy-pepper"
os.environ.setdefault("PEPPER", "legacy-pepper")
os.environ.setdefault("RATELIMIT_STORAGE_URI", "memory://")

# Ensure ENCRYPTION_KEY and PEPPER_KEY are set for tests, if not already in .env
# Use valid Fernet keys (32 url-safe base64-encoded bytes)
os.environ.setdefault("ENCRYPTION_KEY", "jhe53bcYZI4_MZS4Kb8hu8-xnQHHvwqSX8LN4sDtzbw=")
os.environ.setdefault("PEPPER_KEY", "tKiXIAgaPqsOOhR1PqvdEQo4BelrN5SP3cpWxVYrsHk=")
os.environ.setdefault("AUDIT_HMAC_KEY", "test-audit-hmac-key-for-tests-only-not-for-production")

# Use a synthetic deployment origin for local WebAuthn tests.
os.environ["PASSKEY_EXPECTED_ORIGIN"] = "https://cth.test"


sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import pytest
import sqlalchemy as sa
from sqlalchemy import event, text
from sqlalchemy.exc import IntegrityError
from flask_migrate import upgrade
from app import app as flask_app, db
from flask import current_app
from app.extensions import limiter
from tests.helpers.db_drop_guard import droppable_test_database_refusal, schema_reset_refusal
from tests.helpers import runtime_role
from app.models import Transaction, Seat, IdentityProfile


_TEST_REPORTS_BY_NODEID = {}
_TEST_MARKERS_BY_NODEID = {}

_CSV_COLUMNS = [
    "generated_utc",
    "git_commit",
    "pytest_label",
    "nodeid",
    "test_file",
    "test_class",
    "test_name",
    "outcome",
    "duration_ms",
    "exception_type",
    "exception_message",
    "first_project_frame",
    "markers",
]


def _sanitize_result_label(value: str) -> str:
    """Normalize label text to filesystem-safe characters."""
    cleaned = "".join(ch if ch.isalnum() or ch in ("_", "-") else "_" for ch in value)
    cleaned = cleaned.strip("_")
    return cleaned or "specific"


def _resolve_pytest_result_label(pytest_args, session_items) -> str:
    """Use full for suite runs and derive a file label for single-file runs."""
    # First preference: if all collected tests came from one file, use that file stem.
    file_parts = [str(item.nodeid).split("::", 1)[0] for item in session_items]
    unique_files = sorted({part for part in file_parts if part.endswith(".py")})
    if len(unique_files) == 1:
        return _sanitize_result_label(Path(unique_files[0]).stem)

    # Fallback: resolve from invocation args where available.
    positional = [str(arg) for arg in pytest_args if isinstance(arg, str) and not arg.startswith("-")]
    if not positional:
        return "full"

    first = positional[0]
    first_path = Path(first)
    if first_path.suffix == ".py":
        return _sanitize_result_label(first_path.stem)

    if first in ("tests", "tests/"):
        return "full"

    return "specific"


def _resolve_git_commit() -> str:
    """Resolve short git commit once per session for artifact metadata."""
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"],
            stderr=subprocess.DEVNULL,
            cwd=os.getcwd(),
        )
        return out.decode("utf-8", errors="ignore").strip()
    except Exception:
        return "unknown"


def _parse_nodeid(nodeid: str) -> tuple[str, str, str]:
    """Split nodeid into file/class/name components."""
    parts = nodeid.split("::")
    test_file = parts[0] if parts else ""
    if len(parts) <= 1:
        return test_file, "", ""
    if len(parts) == 2:
        return test_file, "", parts[1]
    return test_file, "::".join(parts[1:-1]), parts[-1]


def _first_project_frame(longreprtext: str) -> str:
    """Return first meaningful project frame (prefer app/, then tests/)."""
    if not longreprtext:
        return ""
    frame_pattern = re.compile(r"^\s*((?:app|tests|scripts|migrations)/[^:\n]+):(\d+):")
    matches = []
    for line in longreprtext.splitlines():
        match = frame_pattern.match(line)
        if match:
            matches.append(f"{match.group(1)}:{match.group(2)}")

    if not matches:
        return ""

    for frame in matches:
        if frame.startswith("app/"):
            return frame

    return matches[0]
    return ""


def _extract_exception(report) -> tuple[str, str]:
    """Extract compact exception type and first message line from pytest report."""
    if not report.failed:
        return "", ""

    text = getattr(report, "longreprtext", "") or ""
    if not text:
        return "", ""

    exc_re = re.compile(r"^\s*E\s+([A-Za-z_][\w\.]*)(?::\s*(.*))?$")
    for line in reversed(text.splitlines()):
        match = exc_re.match(line)
        if match:
            full_name = match.group(1)
            exc_type = full_name.split(".")[-1]
            exc_msg = (match.group(2) or "").strip()
            return exc_type, exc_msg

    message_line = ""
    for line in reversed(text.splitlines()):
        stripped = line.strip()
        if stripped:
            message_line = stripped
            break

    if not message_line:
        return "", ""

    if ":" in message_line:
        exc_type, exc_msg = message_line.split(":", 1)
        exc_type = exc_type.strip()
        if "/" in exc_type:
            return "UnknownError", message_line
        return exc_type, exc_msg.strip()
    return "AssertionError", message_line


def _normalize_outcome(report) -> str:
    """Map pytest report outcome to stable artifact outcome vocabulary."""
    wasxfail = hasattr(report, "wasxfail")
    if wasxfail:
        if report.outcome == "passed":
            return "xpass"
        return "xfail"
    if report.outcome == "passed":
        return "pass"
    if report.outcome == "failed":
        return "fail"
    if report.outcome == "skipped":
        return "skip"
    return "error"


def _select_final_report(phase_reports: dict):
    """Choose one report that represents the executed test row."""
    setup_report = phase_reports.get("setup")
    call_report = phase_reports.get("call")
    teardown_report = phase_reports.get("teardown")

    if setup_report and setup_report.failed:
        return setup_report, "error"
    if call_report:
        return call_report, _normalize_outcome(call_report)
    if teardown_report and teardown_report.failed:
        return teardown_report, "error"
    if setup_report and setup_report.skipped:
        return setup_report, _normalize_outcome(setup_report)
    if teardown_report and teardown_report.skipped:
        return teardown_report, _normalize_outcome(teardown_report)
    return None, "notrun"


def _reserve_artifact_paths(result_dir: Path, date_str: str, label: str) -> tuple[Path, Path, Path]:
    """Reserve a collision-safe artifact name set with _1/_2 suffixing."""
    prefix = f"{date_str}_pytest_{label}"
    csv_path = result_dir / f"{prefix}_results.csv"
    md_path = result_dir / f"{prefix}_summary.md"
    log_path = result_dir / f"{prefix}_failures.log"

    if not csv_path.exists() and not md_path.exists() and not log_path.exists():
        return csv_path, md_path, log_path

    idx = 1
    while True:
        csv_candidate = result_dir / f"{prefix}_results_{idx}.csv"
        md_candidate = result_dir / f"{prefix}_summary_{idx}.md"
        log_candidate = result_dir / f"{prefix}_failures_{idx}.log"
        if not csv_candidate.exists() and not md_candidate.exists() and not log_candidate.exists():
            return csv_candidate, md_candidate, log_candidate
        idx += 1


def pytest_collection_modifyitems(items):
    """Cache marker names per nodeid once during collection."""
    for item in items:
        marker_names = sorted({marker.name for marker in item.iter_markers()})
        _TEST_MARKERS_BY_NODEID[item.nodeid] = "|".join(marker_names)


def pytest_runtest_logreport(report):
    """Capture phase reports in memory for canonical artifact emission."""
    nodeid = report.nodeid
    entry = _TEST_REPORTS_BY_NODEID.setdefault(nodeid, {})
    entry[report.when] = report


def pytest_sessionfinish(session, exitstatus):
    """Write canonical CSV + derived summary/failure artifacts once per run."""
    if getattr(session.config.option, "collectonly", False):
        reporter = session.config.pluginmanager.get_plugin("terminalreporter")
        if reporter:
            reporter.write_line("pytest artifact generation skipped (collect-only run)")
        return

    result_dir = Path("pytest_result")
    result_dir.mkdir(parents=True, exist_ok=True)

    label = _resolve_pytest_result_label(session.config.invocation_params.args, session.items)
    generated_utc = datetime.now(timezone.utc).isoformat()
    date_str = datetime.now(timezone.utc).strftime("%Y%m%d")
    git_commit = _resolve_git_commit()

    csv_path, md_path, failure_log_path = _reserve_artifact_paths(result_dir, date_str, label)

    rows = []
    failure_entries = []

    for item in session.items:
        phase_reports = _TEST_REPORTS_BY_NODEID.get(item.nodeid)
        if not phase_reports:
            continue

        report, outcome = _select_final_report(phase_reports)
        if report is None:
            continue

        test_file, test_class, test_name = _parse_nodeid(item.nodeid)
        duration_ms = int(round(float(getattr(report, "duration", 0.0)) * 1000))
        exc_type, exc_msg = _extract_exception(report)
        longreprtext = getattr(report, "longreprtext", "") or ""
        first_frame = _first_project_frame(longreprtext)
        markers = _TEST_MARKERS_BY_NODEID.get(item.nodeid, "")

        row = {
            "generated_utc": generated_utc,
            "git_commit": git_commit,
            "pytest_label": label,
            "nodeid": item.nodeid,
            "test_file": test_file,
            "test_class": test_class,
            "test_name": test_name,
            "outcome": outcome,
            "duration_ms": str(duration_ms),
            "exception_type": exc_type,
            "exception_message": exc_msg,
            "first_project_frame": first_frame,
            "markers": markers,
        }
        rows.append(row)

        if outcome in {"fail", "error"} and longreprtext:
            failure_entries.append(
                {
                    "nodeid": item.nodeid,
                    "exception_type": exc_type or "UnknownError",
                    "traceback": longreprtext,
                }
            )

    with csv_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=_CSV_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)

    if failure_entries:
        sections = []
        for entry in failure_entries:
            sections.extend(
                [
                    "=" * 39,
                    entry["nodeid"],
                    entry["exception_type"],
                    entry["traceback"].rstrip(),
                    "=" * 39,
                    "",
                ]
            )
        failure_log_path.write_text("\n".join(sections), encoding="utf-8")
    else:
        failure_log_path.write_text("No failed tests in this run.\n", encoding="utf-8")

    parsed_rows = []
    with csv_path.open("r", newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        for row in reader:
            parsed_rows.append(row)

    count_by_outcome = {}
    durations_ms = []
    for row in parsed_rows:
        outcome = row.get("outcome", "unknown")
        count_by_outcome[outcome] = count_by_outcome.get(outcome, 0) + 1
        try:
            durations_ms.append(float(row.get("duration_ms", 0) or 0))
        except ValueError:
            durations_ms.append(0.0)

    total_tests = len(parsed_rows)
    passed_count = count_by_outcome.get("pass", 0)
    success_pct = (passed_count / total_tests * 100.0) if total_tests else 0.0
    total_runtime_ms = sum(durations_ms)
    avg_runtime_ms = statistics.mean(durations_ms) if durations_ms else 0.0
    median_runtime_ms = statistics.median(durations_ms) if durations_ms else 0.0

    failure_groups = {}
    for row in parsed_rows:
        if row.get("outcome") not in {"fail", "error", "xpass"}:
            continue
        key = (
            row.get("exception_type") or "UnknownError",
            row.get("first_project_frame") or "(no project frame)",
        )
        bucket = failure_groups.setdefault(
            key,
            {
                "count": 0,
                "message": row.get("exception_message") or "",
                "tests": [],
            },
        )
        bucket["count"] += 1
        bucket["tests"].append(row.get("nodeid") or "")

    sorted_failure_groups = sorted(
        failure_groups.items(),
        key=lambda item: item[1]["count"],
        reverse=True,
    )

    slowest_rows = sorted(
        parsed_rows,
        key=lambda row: float(row.get("duration_ms", 0) or 0),
        reverse=True,
    )[:10]

    summary_lines = [
        f"# Pytest Run Summary ({label})",
        "",
        "## Run Metadata",
        "",
        f"- generated_utc: {generated_utc}",
        f"- git_commit: {git_commit}",
        f"- pytest_label: {label}",
        f"- exitstatus: {exitstatus}",
        f"- tests_recorded: {total_tests}",
        f"- csv: {csv_path.name}",
        f"- failures_log: {failure_log_path.name}",
        "",
        "## Outcome Counts",
        "",
    ]

    for outcome_name in sorted(count_by_outcome.keys()):
        summary_lines.append(f"- {outcome_name}: {count_by_outcome[outcome_name]}")

    summary_lines.extend(
        [
            "",
            "## Runtime Stats",
            "",
            f"- success_percentage: {success_pct:.2f}%",
            f"- total_runtime_ms: {total_runtime_ms:.0f}",
            f"- average_duration_ms: {avg_runtime_ms:.2f}",
            f"- median_duration_ms: {median_runtime_ms:.2f}",
            "",
            "## Slowest 10 Tests",
            "",
            "| duration_ms | outcome | nodeid |",
            "|---:|---|---|",
        ]
    )

    for row in slowest_rows:
        summary_lines.append(
            f"| {row.get('duration_ms', '0')} | {row.get('outcome', '')} | {row.get('nodeid', '')} |"
        )

    summary_lines.extend(
        [
            "",
            "## Failure Groups",
            "",
        ]
    )

    if not sorted_failure_groups:
        summary_lines.append("No failed/error/xpass outcomes in this run.")
    else:
        for (exception_type, first_frame), bucket in sorted_failure_groups:
            summary_lines.extend(
                [
                    f"### {exception_type}",
                    "",
                    f"- failures: {bucket['count']}",
                    f"- first_project_frame: {first_frame}",
                    f"- representative_message: {bucket['message']}",
                    "- affected_tests:",
                ]
            )
            for test_nodeid in bucket["tests"][:20]:
                summary_lines.append(f"  - {test_nodeid}")
            if bucket["count"] > 20:
                summary_lines.append(f"  - ... and {bucket['count'] - 20} more")
            summary_lines.append("")

    md_path.write_text("\n".join(summary_lines), encoding="utf-8")

    reporter = session.config.pluginmanager.get_plugin("terminalreporter")
    if reporter:
        reporter.write_line(f"pytest CSV artifact: {csv_path}")
        reporter.write_line(f"pytest summary artifact: {md_path}")
        reporter.write_line(f"pytest failure log artifact: {failure_log_path}")

def _set_sqlite_pragma(dbapi_connection, connection_record):
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()





def _rebuild_database_state():
    """Rebuild the Postgres test database schema from scratch."""
    import app.models  # Ensure model metadata is registered before create_all().

    db.session.remove()
    
    # Determine dialect from config URL to avoid stale engine property access
    test_db_url = current_app.config.get("SQLALCHEMY_DATABASE_URI", "")
    is_postgres = "postgresql" in test_db_url

    if is_postgres:
        # Dispose first to release any stale pooled connections.
        db.engine.dispose()

        # The engine, not the config: it is what the DROP below runs on.
        refusal = schema_reset_refusal(db.engine.url.render_as_string(hide_password=False))
        if refusal:
            raise RuntimeError(f"Refusing to drop the schema of the bound database: {refusal}")

        # The schema is built by the owner, as migrations are in production; the
        # application then runs as the restricted runtime role (helpers/runtime_role).
        with runtime_role.as_owner():
            with db.engine.connect() as conn:
                conn.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
                conn.execute(text("CREATE SCHEMA public"))
                conn.execute(text("SET search_path TO public"))
                conn.commit()

            # Ensure subsequent tests get fresh pooled connections.
            db.engine.dispose()

            # Apply the migration chain so the test schema follows the same path
            # as the dev database instead of being created directly from ORM metadata.
            upgrade()
            db.session.remove()
            with db.engine.connect() as conn:
                runtime_role.ensure_runtime_role(conn)
                runtime_role.apply_reviewed_grants(conn)
                conn.commit()
            db.engine.dispose()
    else:
        # SQLite or other
        db.drop_all()
        db.create_all()

    db.session.remove()

# Replaying the migration chain costs ~6 s per test; copying an already-migrated
# database costs ~0.2 s. The first test of a session migrates the test database
# as before and snapshots it as a template; every later test drops the test
# database and recreates it from that template, so each test still starts from
# a migration-built database, never from ORM metadata or a previous test.
_TEMPLATE_DB = {"name": None, "can_clone": None}
_ADMIN_ENGINE = {}
# Database comments that a DROP DATABASE requires. The configured test database
# carries one marker shared by every pytest session, because concurrent sessions
# (serialized by the advisory lock) take turns recreating it. Each session's
# template carries that session's own marker, so no session drops another's.
_TEST_DB_MARKER = "cth-pytest-scratch"
_SESSION_MARKER = f"cth-pytest-template:{os.getpid()}:{uuid.uuid4().hex}"


def _quote_ident(name):
    return '"' + name.replace('"', '""') + '"'


def _guarded_drop_database(conn, test_db_url, name, expected_marker):
    refusal = droppable_test_database_refusal(test_db_url, name, os.getpid())
    if refusal:
        raise RuntimeError(f"Refusing DROP DATABASE {name!r}: {refusal}")
    marker = conn.execute(
        text("SELECT shobj_description(oid, 'pg_database') FROM pg_database WHERE datname = :n"),
        {"n": name},
    ).scalar()
    if marker is None and not conn.execute(
        text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": name}
    ).first():
        return  # nothing to drop
    if marker != expected_marker:
        raise RuntimeError(
            f"Refusing DROP DATABASE {name!r}: its comment is {marker!r}, not {expected_marker!r} "
            "(the database was not created or migrated by the pytest harness that may drop it)"
        )
    conn.execute(text(f"DROP DATABASE {_quote_ident(name)} WITH (FORCE)"))


def _mark_database(conn, name, marker):
    conn.execute(text(f"COMMENT ON DATABASE {_quote_ident(name)} IS '{marker}'"))


def _admin_engine(test_db_url):
    """AUTOCOMMIT engine on the maintenance database (CREATE/DROP DATABASE can't run in a transaction)."""
    if test_db_url not in _ADMIN_ENGINE:
        from sqlalchemy.pool import NullPool

        admin_url = sa.engine.make_url(test_db_url).set(database="postgres")
        _ADMIN_ENGINE[test_db_url] = sa.create_engine(
            admin_url, isolation_level="AUTOCOMMIT", poolclass=NullPool
        )
    return _ADMIN_ENGINE[test_db_url]


def _fresh_database_from_template(test_db_url):
    """Give the current test a fresh migrated test database. Caller holds the advisory lock."""
    test_db = sa.engine.make_url(test_db_url).database
    admin = _admin_engine(test_db_url)

    if _TEMPLATE_DB["can_clone"] is None:
        with admin.connect() as conn:
            _TEMPLATE_DB["can_clone"] = bool(conn.execute(
                text("SELECT rolcreatedb OR rolsuper FROM pg_roles WHERE rolname = current_user")
            ).scalar())
        if not _TEMPLATE_DB["can_clone"]:
            warnings.warn(
                "The test database role lacks CREATEDB, so every test replays the full migration "
                "chain (slow). Grant it once to clone a migrated template instead: "
                "ALTER ROLE <role> CREATEDB;",
                stacklevel=2,
            )
    if not _TEMPLATE_DB["can_clone"]:
        # Ownership of the test database is enough for the schema-level rebuild.
        _rebuild_database_state()
        return

    if _TEMPLATE_DB["name"] is None:
        # A session killed between DROP and CREATE below leaves the test database
        # missing; recreate it (same name and host checks as a drop) before migrating.
        refusal = droppable_test_database_refusal(test_db_url, test_db, os.getpid())
        if refusal:
            raise RuntimeError(f"Refusing to create test database {test_db!r}: {refusal}")
        with admin.connect() as conn:
            if not conn.execute(text("SELECT 1 FROM pg_database WHERE datname = :n"), {"n": test_db}).first():
                conn.execute(text(f"CREATE DATABASE {_quote_ident(test_db)}"))
        _rebuild_database_state()
        db.engine.dispose()
        # Per process, so concurrent sessions at different commits never share a schema.
        template = f"{test_db}_tmpl_{os.getpid()}"
        with admin.connect() as conn:
            # A template copy needs the source idle; other processes' pooled
            # connections are only idle here, since they wait on the lock.
            conn.execute(
                text("SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                     "WHERE datname = :db AND pid <> pg_backend_pid()"),
                {"db": test_db},
            )
            _mark_database(conn, test_db, _TEST_DB_MARKER)
            _guarded_drop_database(conn, test_db_url, template, _SESSION_MARKER)
            conn.execute(text(f"CREATE DATABASE {_quote_ident(template)} TEMPLATE {_quote_ident(test_db)}"))
            _mark_database(conn, template, _SESSION_MARKER)
        _TEMPLATE_DB["name"] = template
        return

    _clone_template(test_db_url, _TEMPLATE_DB["name"])


def _clone_template(test_db_url, template):
    test_db = sa.engine.make_url(test_db_url).database
    db.session.remove()
    db.engine.dispose()
    with _admin_engine(test_db_url).connect() as conn:
        _guarded_drop_database(conn, test_db_url, test_db, _TEST_DB_MARKER)
        conn.execute(
            text(f"CREATE DATABASE {_quote_ident(test_db)} TEMPLATE {_quote_ident(template)}")
        )
        _mark_database(conn, test_db, _TEST_DB_MARKER)


with flask_app.app_context():
    if "postgresql" in str(db.engine.url):
        runtime_role.install(db.engine)
        runtime_role.enable()
        from sqlalchemy.orm import Session as _OrmSession

        runtime_role.install_default_class(_OrmSession)
        runtime_role.install_core_default(db.engine)

@pytest.fixture(autouse=True)
def _rls_default_class_per_test():
    runtime_role.clear_default_class()
    runtime_role.reset_observer()
    yield
    runtime_role.clear_default_class()
    runtime_role.reset_observer()


@pytest.fixture(autouse=True)
def _schema_owner_for_migration_tests(request):
    """Tests marked ``schema_owner`` migrate or change DDL, which production does with
    the owner credential (RLS plan D3); every other test runs as the runtime role."""
    if request.node.get_closest_marker("schema_owner") is None:
        yield
        return
    request.getfixturevalue("app")
    db.session.remove()
    db.engine.dispose()
    with runtime_role.as_owner():
        yield
        db.session.remove()
        db.engine.dispose()


@pytest.fixture
def owner_connection(app):
    """A connection as the schema owner, for tests that change DDL or triggers on purpose.

    Its own engine, so the application's connections stay the runtime role."""
    from sqlalchemy.pool import NullPool

    owner_engine = sa.create_engine(os.environ["TEST_DATABASE_URL"], poolclass=NullPool)
    try:
        with owner_engine.connect() as conn:
            yield conn
    finally:
        owner_engine.dispose()


# The second kind of template: migrated, plus canonical classrooms provisioned through the
# real pages with every feature on and its settings saved. Tests marked
# `preset_classroom` get a clone of it, and the initializer hands them the classroom the
# clone already holds. One template per distinct set of classroom keys, made on first use.
_PRESET_TEMPLATES = {}


def _preset_database(test_db_url, keys):
    """Give the current test a fresh preset database. Returns the preset record. Caller holds the advisory lock."""
    from tests.helpers.canonical_classroom import provision_preset_classrooms, start_test

    if keys in _PRESET_TEMPLATES:
        template, preset = _PRESET_TEMPLATES[keys]
        _clone_template(test_db_url, template)
        return preset

    _fresh_database_from_template(test_db_url)
    start_test()
    preset = provision_preset_classrooms(keys)
    db.session.rollback()
    limiter.reset()
    if not _TEMPLATE_DB["can_clone"]:
        return preset  # no CREATEDB: provisioned afresh for every marked test
    db.session.remove()
    db.engine.dispose()
    test_db = sa.engine.make_url(test_db_url).database
    template = f"{_TEMPLATE_DB['name']}_preset{len(_PRESET_TEMPLATES)}"
    with _admin_engine(test_db_url).connect() as conn:
        conn.execute(
            text("SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                 "WHERE datname = :db AND pid <> pg_backend_pid()"),
            {"db": test_db},
        )
        _guarded_drop_database(conn, test_db_url, template, _SESSION_MARKER)
        conn.execute(text(f"CREATE DATABASE {_quote_ident(template)} TEMPLATE {_quote_ident(test_db)}"))
        _mark_database(conn, template, _SESSION_MARKER)
    _PRESET_TEMPLATES[keys] = (template, preset)
    return preset


@pytest.fixture(scope="session", autouse=True)
def _drop_template_database():
    yield
    templates = [t for t, _ in _PRESET_TEMPLATES.values()] + [_TEMPLATE_DB["name"]]
    test_db_url = os.environ.get("TEST_DATABASE_URL") or ""
    if test_db_url in _ADMIN_ENGINE:
        with _ADMIN_ENGINE[test_db_url].connect() as conn:
            for template in filter(None, templates):
                _guarded_drop_database(conn, test_db_url, template, _SESSION_MARKER)
        _ADMIN_ENGINE[test_db_url].dispose()


@pytest.fixture
def app(request):
    """Provide the Flask app instance for tests."""

    test_db_url = os.environ.get("TEST_DATABASE_URL")

    flask_app.config.update(
        TESTING=True,
        WTF_CSRF_ENABLED=False,
        SQLALCHEMY_DATABASE_URI=test_db_url,
        ENV="testing",
        SESSION_COOKIE_SECURE=False,
        RATELIMIT_ENABLED=False,
        SUPPORT_IFTTT_EVENT="",
        SUPPORT_IFTTT_KEY="",
    )

    with flask_app.app_context():
        lock_conn = None
        lock_key_primary = 0x435448  # "CTH"
        lock_key_secondary = 0x54455354  # "TEST"
        is_postgres = "postgresql" in (test_db_url or "")

        try:
            if is_postgres:
                # Serialize full test lifecycle (rebuild + execution) across
                # concurrent pytest processes sharing one test database. Held on
                # the maintenance database, since the test database itself is
                # dropped and recreated under it.
                lock_conn = _admin_engine(test_db_url).connect()
                lock_conn.execute(
                    text("SELECT pg_advisory_lock(:k1, :k2)"),
                    {"k1": lock_key_primary, "k2": lock_key_secondary},
                )

            from tests.helpers.canonical_classroom import start_test
            preset_marker = request.node.get_closest_marker("preset_classroom")
            if preset_marker and is_postgres:
                start_test(_preset_database(test_db_url, preset_marker.args or ("chemistry_p1",)))
            else:
                if is_postgres:
                    _fresh_database_from_template(test_db_url)
                else:
                    _rebuild_database_state()
                start_test()
            yield flask_app
        finally:
            # Defensive cleanup: a fixture/setup exception (e.g. an IntegrityError
            # raised mid-flush) can leave the session's outer transaction open and
            # the DBAPI connection "idle in transaction", holding locks that would
            # block the next test's DROP SCHEMA CASCADE indefinitely. Roll back
            # before releasing the session/connection so it returns to the pool
            # clean and reusable. This is test-harness cleanup only and does not
            # relax FEAT-INTEGRITY enforcement (that guards commits/flushes, not
            # teardown rollbacks).
            try:
                db.session.rollback()
            except Exception:
                pass
            db.session.remove()
            if lock_conn is not None:
                lock_conn.execute(
                    text("SELECT pg_advisory_unlock(:k1, :k2)"),
                    {"k1": lock_key_primary, "k2": lock_key_secondary},
                )
                lock_conn.close()


@pytest.fixture
def client(app):
    """
    Test client that creates a fresh database for each test.
    Ensures isolation between tests.
    """
    ctx = app.app_context()
    ctx.push()
    
    limiter.reset()
    
    client = flask_app.test_client()
    yield client

    limiter.reset()
    # Defensive cleanup: roll back any transaction left open by a failed
    # fixture/setup before releasing the session, so the connection returns to
    # the pool clean (see the `app` fixture teardown for rationale).
    try:
        db.session.rollback()
    except Exception:
        pass
    db.session.remove()
    ctx.pop()


@pytest.fixture
def client_with_fk(client):
    """
    Enable foreign key enforcement for tests that rely on CASCADE behavior.
    SQLite requires PRAGMA foreign_keys=ON per connection; PostgreSQL enforces by default.
    """
    dialect = db.engine.dialect.name
    if dialect == 'sqlite':
        event.listen(db.engine, "connect", _set_sqlite_pragma)

        # Also enable on the current connection
        db.session.execute(text("PRAGMA foreign_keys=ON"))

    yield client
    if dialect == 'sqlite':
        event.remove(db.engine, "connect", _set_sqlite_pragma)


@pytest.fixture
def test_student(app):
    from tests.helpers.classroom_initializer import initialize

    classroom = initialize("chemistry_p1", app)
    return classroom.students[0]


@pytest.fixture
def classroom_context(app):
    """Create a fully-wired v2 classroom context.

    Returns a factory function. The context uses User/Seat/IdentityProfile
    as the primary identity chain. No legacy bridge rows are created.

    Usage in tests:
        def test_something(classroom_context):
            ctx = classroom_context()
            student = ctx.add_student("Alice", "A")
            ctx.commit()

            # Access v2 objects:
            ctx.teacher_user      # User instance
            ctx.teacher_seat      # Seat instance
            ctx.teacher_profile   # IdentityProfile instance
            student.user          # User instance
            student.seat          # Seat instance
            student.profile       # IdentityProfile instance
    """
    from tests.helpers.classroom_initializer import initialize

    def _factory(**kwargs):
        classroom_key = kwargs.pop("classroom_key", "chemistry_p1")
        classroom = initialize(classroom_key, app)
        if kwargs:
            raise TypeError(f"Unsupported classroom_context kwargs: {sorted(kwargs)}")
        return classroom

    return _factory


@pytest.fixture
def classroom_with_students(app):
    """Convenience: create a class with N students, committed.

    Usage:
        def test_something(classroom_with_students):
            ctx = classroom_with_students(3)
            ctx.students[0].login(client)
    """
    from tests.helpers.classroom_initializer import initialize

    def _factory(n=1, **kwargs):
        classroom_key = kwargs.pop("classroom_key", "chemistry_p1")
        classroom = initialize(classroom_key, app)
        if kwargs:
            raise TypeError(f"Unsupported classroom_with_students kwargs: {sorted(kwargs)}")
        classroom.students = classroom.students[:n]
        return classroom

    return _factory


@pytest.fixture
def create_class_scope(app):
    """Create a canonical class scope with User, Seat, ClassEconomy, IdentityProfile.

    Returns a factory function that creates a class and automatically a student seat.
    Returns a dict with 'seat_id', 'class_id', 'class_row', 'student' keys.

    Usage:
        def test_something(create_class_scope):
            context = create_class_scope()
            seat_id = context['seat_id']
            class_id = context['class_id']
    """
    from tests.helpers.classroom_initializer import initialize

    def _factory(**kwargs):
        classroom_key = kwargs.pop("classroom_key", "chemistry_p1")
        classroom = initialize(classroom_key, app)
        if kwargs:
            raise TypeError(f"Unsupported create_class_scope kwargs: {sorted(kwargs)}")
        return {
            'seat_id': classroom.students[0].seat_id,
            'class_id': classroom.class_id,
            'class_row': classroom.economy,
            'student_seat': classroom.students[0].seat,
        }

    return _factory


@pytest.fixture(scope='session', autouse=True)
def volatile_student_setup_store():
    """Use the real memory-only backend on an isolated socket, started on demand."""
    import shutil
    import tempfile
    import threading
    import time
    from unittest.mock import patch
    from app.services import student_setup

    with tempfile.TemporaryDirectory(prefix='cth-setup-', dir='/tmp') as directory:
        socket = str(Path(directory) / 'redis.sock')
        url = 'unix://' + socket
        original = student_setup._connection
        processes = []
        previous = flask_app.config.get('STUDENT_SETUP_REDIS_URL')
        flask_app.config['STUDENT_SETUP_REDIS_URL'] = url
        # Concurrency tests can make the first connection from two threads at once.
        starting = threading.Lock()

        def connection(requested_url):
            with starting:
                return _start_once(requested_url)

        def _start_once(requested_url):
            if requested_url == url and not processes:
                binary = shutil.which('redis-server')
                if not binary:
                    pytest.fail('Student setup tests require redis-server (memory-only, isolated test instance).')
                process = subprocess.Popen([
                    binary, '--port', '0', '--unixsocket', socket,
                    '--save', '', '--appendonly', 'no', '--slowlog-log-slower-than', '-1',
                    '--dir', directory, '--maxmemory', '32mb', '--maxmemory-policy', 'noeviction',
                ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                processes.append(process)
                for _ in range(500):
                    if Path(socket).exists():
                        break
                    if process.poll() is not None:
                        pytest.fail('Isolated student setup Redis failed to start.')
                    time.sleep(0.01)
                else:
                    pytest.fail('Isolated student setup Redis did not create its socket.')
            return original(requested_url)

        try:
            with patch.object(student_setup, '_connection', connection):
                yield
        finally:
            flask_app.config['STUDENT_SETUP_REDIS_URL'] = previous
            for process in processes:
                process.terminate()
                process.wait(timeout=5)
            original.cache_clear()


@pytest.fixture(autouse=True)
def request_lock_guard(request):
    """Fail any test whose request finished still holding row locks it took.

    See tests/helpers/request_lock_guard.py (incident OPS-DB-001). A test that
    provokes a violation on purpose clears ``violations`` before it ends.
    """
    from flask import request_finished, request_started
    from tests.helpers.request_lock_guard import RequestLockGuard

    guard = RequestLockGuard()
    request_started.connect(guard.started, flask_app)
    request_finished.connect(guard.finished, flask_app)
    try:
        yield guard
    finally:
        request_started.disconnect(guard.started, flask_app)
        request_finished.disconnect(guard.finished, flask_app)
    if guard.violations:
        pytest.fail(
            "Request(s) left row locks or uncommitted writes open past the response "
            f"(end the transaction before returning; OPS-DB-001): {guard.violations}"
        )


@pytest.fixture
def tlcp_trace_enabled(app):
    """Run the production ``after_request`` TLCP trace writer in this test.

    The writer is off under TESTING by default. It opens its own connection, so
    it sees only what is committed and it contends for row locks exactly as it
    does in production.
    """
    previous = app.config.get("TLCP_REQUEST_TRACE_ENABLED")
    app.config["TLCP_REQUEST_TRACE_ENABLED"] = True
    try:
        yield
    finally:
        if previous is None:
            app.config.pop("TLCP_REQUEST_TRACE_ENABLED", None)
        else:
            app.config["TLCP_REQUEST_TRACE_ENABLED"] = previous
