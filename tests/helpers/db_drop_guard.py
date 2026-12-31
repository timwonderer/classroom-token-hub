"""Which database the test harness runs against and may DROP (tests/conftest.py).

Pure, so tests/test_conftest_drop_guard.py can prove each refusal fires without a database.
"""
import re

import sqlalchemy as sa

_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
_RESERVED_DATABASES = {"postgres", "template0", "template1"}


def selected_test_database_url(environ, dotenv):
    """The URL the run uses: the environment beats `.env`; DATABASE_URL (CI) only without TEST_DATABASE_URL.

    A value that is present but empty stays selected, so the run aborts instead of using another.
    """
    values = {**dotenv, **environ}
    return values.get("TEST_DATABASE_URL", values.get("DATABASE_URL"))


def droppable_test_database_refusal(test_db_url, name, pid):
    """Why `name` must not be dropped as a test scratch database, or None if it may be.

    `name` must be exactly the configured test database or one of this process's templates
    (the migrated one, or a preset one: `<test db>_tmpl_<pid>_preset<n>`).
    """
    try:
        url = sa.engine.make_url(test_db_url)
    except Exception:
        return "test database URL does not parse"
    if not url.drivername.startswith("postgresql"):
        return f"not a PostgreSQL URL ({url.drivername})"
    if url.host not in _LOCAL_HOSTS:
        return f"host {url.host!r} is not local"
    test_db = url.database or ""
    if not re.search(r"(^|_)test(_|$)", test_db):
        return f"configured database {test_db!r} is not named as a test database"
    if name in _RESERVED_DATABASES:
        return f"{name!r} is a reserved database"
    if name != test_db and not re.fullmatch(re.escape(f"{test_db}_tmpl_{pid}") + r"(_preset\d+)?", name):
        return f"{name!r} is neither the configured test database nor one of this process's templates"
    return None


def schema_reset_refusal(bound_url):
    """Why the database the app is actually bound to must not have its schema dropped, or None.

    conftest points DATABASE_URL at the test database, but an app imported before conftest
    (a pytest -p plugin, say) is bound to whatever DATABASE_URL said then: the dev database.
    """
    try:
        name = sa.engine.make_url(bound_url).database or ""
    except Exception:
        return "bound database URL does not parse"
    return droppable_test_database_refusal(bound_url, name, 0)
