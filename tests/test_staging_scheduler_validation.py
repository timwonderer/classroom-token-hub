"""Staging scheduler validation module (infra/staging/service-account/scheduler_validation.py).

Pure evidence parsers get mutation cases (a near miss of each fail-closed rule).
Layer-1 jobs are exercised for real against the test database through the
canonical helpers: seed -> layer1 with the scheduler lock held by another session.
"""
import importlib.util
import json
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import text

from app.extensions import db
from app.scheduler_ownership import SCHEDULER_LOCK_KEY

_PATH = Path(__file__).resolve().parent.parent / "infra/staging/service-account/scheduler_validation.py"
_spec = importlib.util.spec_from_file_location("scheduler_validation", _PATH)
sv = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sv)

IDS = ["a", "b", "c"]


# ---- registration diff ------------------------------------------------------

def test_registration_pass():
    assert sv.registration_diff(["x Scheduled tasks initialized: a, b, c"], IDS)[0] == "PASS"


def test_registration_pass_under_json_logging():
    line = json.dumps({"timestamp": "t", "level": "INFO", "module": "scheduled_tasks", "message": "Scheduled tasks initialized: a, b, c"})
    assert sv.registration_diff([line], IDS)[0] == "PASS"
    assert sv.registration_diff([line.replace(", c", "")], IDS)[0] == "FAIL"


@pytest.mark.parametrize("lines", [
    [],                                                                    # no line after the marker
    ["Scheduled tasks initialized: a, b"],                                 # missing id
    ["Scheduled tasks initialized: a, b, c, d"],                           # extra id
    ["Scheduled tasks initialized: a, b, b"],                              # duplicate id masks missing c
    ["Scheduled tasks initialized: a, b, c", "Scheduled tasks initialized: a, b, c"],  # started twice
])
def test_registration_mutations_fail(lines):
    assert sv.registration_diff(lines, IDS)[0] == "FAIL"


@pytest.mark.parametrize("lines,ids", [(["Scheduled tasks initialized: a,,c"], IDS), (["Scheduled tasks initialized: a"], [])])
def test_registration_unparseable_is_err(lines, ids):
    with pytest.raises(sv.EvidenceError):
        sv.registration_diff(lines, ids)


# ---- window filtering -------------------------------------------------------

def test_window_excludes_history(tmp_path):
    log = tmp_path / "app.log"
    log.write_text("old Scheduler started in pid 1\n")
    m = sv.marker(log)
    with open(log, "a") as f:
        f.write("new line\n")
    lines = sv.read_after(log, m)
    assert lines == ["new line"] and sv.count_lines(lines, "Scheduler started in pid") == 0


def test_window_missing_and_rotated_log_are_err(tmp_path):
    with pytest.raises(sv.EvidenceError):
        sv.marker(tmp_path / "nope.log")
    with pytest.raises(sv.EvidenceError):
        sv.read_after(tmp_path / "nope.log", 0)
    log = tmp_path / "app.log"
    log.write_text("abc")
    with pytest.raises(sv.EvidenceError):
        sv.read_after(log, 10)  # shorter than marker: rotated, not "no errors"


# ---- heartbeat, lock parsing ------------------------------------------------

def test_count_changes():
    assert sv.count_changes([1, 1, 2, 2, 3]) == 2
    assert sv.count_changes([5, 5, 5]) == 0


@pytest.mark.parametrize("samples", [[], [1], [1, None, 2]])
def test_count_changes_missing_samples_err(samples):
    with pytest.raises(sv.EvidenceError):
        sv.count_changes(samples)


def test_parse_lock_rows():
    assert sv.parse_lock_rows("1 1\n") == (1, 1) and sv.parse_lock_rows("2 2") == (2, 2)


@pytest.mark.parametrize("out", ["", None, "1", "one 1", "1 1 1", "ERROR:  x"])
def test_parse_lock_rows_unparseable_err(out):
    with pytest.raises(sv.EvidenceError):
        sv.parse_lock_rows(out)


def test_error_lines_counts_text_and_json_formats():
    assert sv.error_lines(["[t] ERROR in mod: x", '{"level": "ERROR"}', "[t] INFO in mod: ERROR word"]) == 2


# ---- attribution ------------------------------------------------------------

@pytest.mark.parametrize("sql", [
    "select count(*) from ledger_transaction",
    "select count(*) from ledger_transaction where posting_sequence is null",
    "select count(*) from ledger_transaction where class_id is not null",         # near miss: not keyed
    "select count(*) from ledger_transaction where class_id = 'x'",               # literal, not bound
    "select count(*) from ledger_transaction where class_id != :class_id",
])
def test_global_query_refused(sql):
    with pytest.raises(sv.GlobalQueryRefused):
        sv.scoped(sql)


def test_scoped_query_accepted():
    sv.scoped("select 1 from t where class_id = :class_id and seat_id = :seat_id")
    sv.scoped("select 1 from t where nonce_hash = :nonce_hash", "nonce_hash")


def test_every_job_query_is_keyed_and_judges_fail_closed():
    for job, spec in sv.JOBS.items():
        for sql in spec["q"].values():
            sv.scoped(sql, spec.get("attr", "class_id"))
    z = {k: Decimal(0) for k in ("pending", "posted", "seat_posted", "cycles", "completions", "events", "granted",
                                 "expired", "present", "savings_posted", "n", "total", "seat_n")}
    for job in sv.JOBS:  # nothing happened anywhere: no job may PASS
        assert sv.judge_job(job, z, z, z) == "FAIL", job


def test_job_classes_are_distinct():
    keys = [s["key"] for s in sv.JOBS.values() if s["key"]]
    assert len(keys) == len(set(keys))


def test_module_reads_no_clock():
    src = _PATH.read_text()
    for banned in ("datetime", "timedelta", "time.time", "monotonic", "utcnow", "astimezone", "pytz", "zoneinfo"):
        assert banned not in src.replace("tests.helpers.temporal", ""), banned


# ---- layer 2 with injected evidence ----------------------------------------

def _l2(tmp_path, **kw):
    log, hb = tmp_path / "app.log", tmp_path / "hb.json"
    log.write_text("")
    hb.write_text("{}")
    base = dict(log_path=log, heartbeat=hb, run_sql=lambda sql: "1 1", expected_ids=IDS, sleep=lambda s: None)
    base.update(kw)
    return sv.layer2(**base)


def test_layer2_static_heartbeat_fails_and_missing_log_is_err(tmp_path):
    out = {c["id"]: c["verdict"] for c in _l2(tmp_path)}
    assert out["layer2:heartbeat_changes"] == "FAIL"           # file never changes
    assert out["layer2:second_instance_no_scheduler"] == "ERR"  # no --second-cmd
    out = {c["id"]: c["verdict"] for c in _l2(tmp_path, log_path=tmp_path / "missing.log")}
    assert "ERR" in out.values() and "PASS" not in [v for k, v in out.items() if k != "layer2:single_lock_holder"]


def test_layer2_two_holders_fail_and_empty_sql_err(tmp_path):
    assert {c["id"]: c["verdict"] for c in _l2(tmp_path, run_sql=lambda s: "2 2")}["layer2:single_lock_holder"] == "FAIL"
    assert {c["id"]: c["verdict"] for c in _l2(tmp_path, run_sql=lambda s: "")}["layer2:single_lock_holder"] == "ERR"


# ---- real layer 1 against the test database ---------------------------------

@pytest.fixture
def lock_held():
    conn = db.engine.connect()
    conn.execute(text("select set_config('application_name', :a, false)"), {"a": sv.BLOCKER_APP})
    conn.execute(text("select pg_advisory_lock(:k)"), {"k": SCHEDULER_LOCK_KEY})
    yield
    conn.execute(text("select pg_advisory_unlock(:k)"), {"k": SCHEDULER_LOCK_KEY})
    conn.close()


def _run(app, tmp_path, only):
    state = tmp_path / "state.json"
    log = tmp_path / "app.log"
    log.write_text("")
    seeded = sv.seed(app, state, only)
    assert all(c["verdict"] == "PASS" for c in seeded), json.dumps(seeded, default=str)
    out = sv.layer1(app, json.loads(state.read_text()), log_path=log, only=only, smoke=False)
    return seeded, {c["id"]: c for c in out}


@pytest.mark.parametrize("only", [
    ["close_prior_day_hall_pass_requests"], ["expired_teacher_signups"], ["ledger_settlement"],
    ["automatic_payroll"], ["savings_interest_payout"], ["store_item_expiry"], ["insurance_expiry"],
    ["rent_reconciliation"],
])
def test_seed_then_layer1_does_attributed_work(app, tmp_path, lock_held, only):
    seeded, out = _run(app, tmp_path, only)
    c = out[f"layer1:{only[0]}"]
    assert c["kind"] == "RECONSTRUCTED" and c["verdict"] == "PASS", json.dumps(c, default=str)
    assert out["layer1:lock_held"]["verdict"] == out["layer1:lock_still_held"]["verdict"] == "PASS"


def test_layer1_refuses_without_the_scheduler_lock(app, tmp_path):
    state = tmp_path / "state.json"
    state.write_text("{}")
    out = sv.layer1(app, {}, log_path=tmp_path / "x.log", smoke=False)
    assert [c["id"] for c in out] == ["layer1:lock_held"] and out[0]["verdict"] == "FAIL"


def test_layer1_refuses_when_another_session_holds_the_lock(app, tmp_path):
    # e.g. the live gunicorn scheduler: it holds the lock but also runs jobs, so it is not a blocker.
    conn = db.engine.connect()
    conn.execute(text("select pg_advisory_lock(:k)"), {"k": SCHEDULER_LOCK_KEY})
    try:
        out = sv.layer1(app, {}, log_path=tmp_path / "x.log", smoke=False)
    finally:
        conn.execute(text("select pg_advisory_unlock(:k)"), {"k": SCHEDULER_LOCK_KEY})
        conn.close()
    assert [c["id"] for c in out] == ["layer1:lock_held"] and out[0]["verdict"] == "FAIL"


def test_layer1_missing_log_is_err_not_pass(app, tmp_path, lock_held):
    state = tmp_path / "state.json"
    assert sv.seed(app, state, ["expired_teacher_signups"])[0]["verdict"] == "PASS"
    out = sv.layer1(app, json.loads(state.read_text()), log_path=tmp_path / "missing.log",
                    only=["expired_teacher_signups"], smoke=False)
    assert out[1]["verdict"] == "ERR"


def test_layer1_unseeded_job_is_err(app, tmp_path, lock_held):
    out = sv.layer1(app, {}, log_path=tmp_path / "x.log", only=["ledger_settlement"], smoke=False)
    assert out[1]["verdict"] == "ERR"


def test_seed_refuses_existing_state(app, tmp_path):
    state = tmp_path / "s.json"
    state.write_text("{}")
    assert sv.seed(app, state, [])[0]["verdict"] == "FAIL"


def test_module_passes_the_spec_time_001_detector():
    from tests.guards.temporal_resolver_conformance import find_violations
    assert not find_violations(_PATH.read_text())


def test_mutation_noop_job_is_reported_fail(app, tmp_path, lock_held, monkeypatch):
    """Remove the work (job does nothing): the attributed check must go red."""
    import app.scheduled_tasks as st
    monkeypatch.setattr(st, "close_prior_day_hall_pass_requests_job", lambda: None)
    _, out = _run(app, tmp_path, ["close_prior_day_hall_pass_requests"])
    assert out["layer1:close_prior_day_hall_pass_requests"]["verdict"] == "FAIL"


def test_mutation_job_logging_an_error_is_reported_fail(app, tmp_path, lock_held, monkeypatch):
    import app.scheduled_tasks as st
    log = tmp_path / "app.log"
    real = st.purge_expired_teacher_signups_job

    def noisy():
        with open(log, "a") as f:
            f.write("[t] ERROR in scheduled_tasks: boom\n")
        return real()

    monkeypatch.setattr(st, "purge_expired_teacher_signups_job", noisy)
    _, out = _run(app, tmp_path, ["expired_teacher_signups"])
    assert out["layer1:expired_teacher_signups"]["verdict"] == "FAIL"


def test_layer1_smoke_runs_the_unattributed_jobs(app, tmp_path, lock_held):
    log = tmp_path / "app.log"
    log.write_text("")
    out = sv.layer1(app, {}, log_path=log, only=[], smoke=True)
    smoke = [c for c in out if c["id"].startswith("layer1:smoke:")]
    assert len(smoke) == 7 and all(c["verdict"] == "PASS" for c in smoke), json.dumps(smoke, default=str)


def test_signup_fixture_goes_through_the_feat_and_is_keyed_by_nonce_hash(app, tmp_path):
    from app.models import TeacherSignupAttempt
    ids = sv._seed_signup(app)
    assert TeacherSignupAttempt.query.filter_by(nonce_hash=ids["nonce_hash"]).count() == 1


@pytest.fixture
def csrf_on(app):
    """The staging app keeps CSRF on; undo the conftest default for these tests."""
    app.config["WTF_CSRF_ENABLED"] = True
    yield
    app.config["WTF_CSRF_ENABLED"] = False


@pytest.mark.parametrize("seeder", [sv._seed_store, sv._seed_interest])
def test_seeders_work_with_csrf_enabled(app, csrf_on, seeder):
    assert seeder(app)["class_id"]


def test_store_seed_fails_without_the_csrf_token(app, csrf_on, monkeypatch):
    """Mutation: no token sent -> Flask-WTF 400, seeding does not succeed."""
    monkeypatch.setattr(sv, "_browser_csrf", lambda *a, **k: None)
    with pytest.raises(Exception):
        sv._seed_store(app)
