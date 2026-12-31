"""Staging-only scheduler validation: ``seed``, ``layer1``, ``layer2``.

Never run in production. Every result is one JSON line
``{id, kind, class_id, job, scope, observed, verdict}``.

* ``seed``   (kind HARNESS) provisions one synthetic class per job through the
  canonical test helpers (FEAT layer, SPEC-TIME-001 resolver). Run it with
  FLASK_ENV=development (FEAT-TEST-SETUP is refused otherwise; owner decision D7).
* ``layer1`` (kind RECONSTRUCTED) runs each job function once, then again, in the
  current process. The harness runs it under nsenter+setpriv as the service
  account. It refuses to run unless the scheduler's advisory lock is held by
  the rehearsal blocker: a separate session with application_name
  ``cth-rehearsal-blocker`` (e.g. ``PGAPPNAME=cth-rehearsal-blocker psql``
  running ``select pg_advisory_lock(<SCHEDULER_LOCK_KEY>)`` and left open). A live
  scheduler holding the lock would run jobs alongside the fixtures, so it does
  not count. Proof is a class-scoped query, before / after / rerun.
* ``layer2`` (kind ACTUAL) observes the real scheduler under gunicorn. Evidence
  counts only after a window-start marker taken at the start of each check: the
  byte offset of the log, so no clock is read here.

Time: this module reads no clock and does no date arithmetic. Instants come from
``tests.helpers.temporal`` (a thin layer over ``canonical_temporal_resolver``).
Pure evidence parsers fail closed: missing, empty or unparseable input raises
``EvidenceError`` and the check reports ERR, never PASS.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import shlex
import subprocess
import sys
import time as _time  # sleep only: sampling cadence, not a clock read
from decimal import Decimal
from pathlib import Path

LOCK_SQL = (
    "select count(*)||' '||count(distinct pid) from pg_locks where locktype='advisory' "
    "and granted and objsubid=1 and ((classid::bigint<<32)|objid::bigint)={key}"
)
BLOCKER_APP = "cth-rehearsal-blocker"
DEFAULT_STATE = "/run/classroom-economy/sched-validation-state.json"
DEFAULT_HEARTBEAT = "/run/classroom-economy/scheduler-heartbeat.json"
ERROR_RE = re.compile(r' ERROR in |"level": ?"ERROR"')


class EvidenceError(Exception):
    """Evidence missing, empty or unparseable: the check is ERR."""


class GlobalQueryRefused(Exception):
    """An observation query was not keyed by the attribution key."""


def check(id, kind, verdict, observed, *, class_id=None, job=None, scope=""):
    return dict(id=id, kind=kind, class_id=class_id, job=job, scope=scope,
                observed=observed, verdict=verdict)


# ----------------------------- pure parsers ---------------------------------

def scoped(sql: str, key: str = "class_id") -> str:
    """Refuse an observation that is not keyed by ``key`` (no global aggregates)."""
    if not re.search(rf"\b{key}\s*=\s*:{key}\b", sql):
        raise GlobalQueryRefused(sql)
    return sql


def read_after(path, offset: int) -> list[str]:
    """Log lines written after ``offset`` (the window-start marker)."""
    try:
        size = os.stat(path).st_size
        if size < offset:
            raise EvidenceError("log shorter than marker (rotated or truncated)")
        with open(path, "rb") as f:
            f.seek(offset)
            return f.read().decode("utf-8", "replace").splitlines()
    except OSError as e:
        raise EvidenceError(f"log unreadable: {e.__class__.__name__}")


def marker(path) -> int:
    try:
        return os.stat(path).st_size
    except OSError as e:
        raise EvidenceError(f"log unreadable: {e.__class__.__name__}")


def count_lines(lines, needle) -> int:
    return sum(needle in line for line in lines)


def log_message(line: str) -> str:
    """The record's message: the ``message`` field under LOG_FORMAT=json, else the whole text line."""
    if line.lstrip().startswith("{"):
        with contextlib.suppress(ValueError):
            d = json.loads(line)
            if isinstance(d, dict) and isinstance(d.get("message"), str):
                return d["message"]
    return line


def registration_diff(lines, expected_ids):
    """(verdict, observed): the one registration line after the marker vs SCHEDULED_JOB_SPECS."""
    hits = [m.group(1) for line in lines for m in [re.search(r"Scheduled tasks initialized: (.*)$", log_message(line))] if m]
    if not expected_ids:
        raise EvidenceError("no expected ids")
    if not hits:
        return "FAIL", dict(registration_lines=0)
    if len(hits) > 1:
        return "FAIL", dict(registration_lines=len(hits))
    ids = [i.strip() for i in hits[0].split(",")]
    if not all(ids):
        raise EvidenceError("unparseable registration line")
    missing, extra = sorted(set(expected_ids) - set(ids)), sorted(set(ids) - set(expected_ids))
    ok = not missing and not extra and len(ids) == len(set(ids))
    return ("PASS" if ok else "FAIL"), dict(registration_lines=1, missing=missing, extra=extra, count=len(ids))


def count_changes(samples) -> int:
    """Number of times consecutive samples differ. A missing sample is ERR."""
    if len(samples) < 2 or any(s is None for s in samples):
        raise EvidenceError("heartbeat samples missing")
    return sum(a != b for a, b in zip(samples, samples[1:]))


def parse_lock_rows(out) -> tuple[int, int]:
    m = re.fullmatch(r"\s*(\d+) (\d+)\s*", out or "")
    if not m:
        raise EvidenceError("lock query output unparseable")
    return int(m.group(1)), int(m.group(2))


def error_lines(lines) -> int:
    return sum(bool(ERROR_RE.search(line)) for line in lines)


# ----------------------------- per-job definitions --------------------------

def _d(x):
    return Decimal(str(x))


# name -> (class key, queries, judge(before, after, rerun) -> bool, scope)
# Every query is keyed by :class_id (and :seat_id where it says seat).
LED_PEND = "select count(*) from ledger_transaction where class_id = :class_id and posted_at is null"
JOBS = {
    "close_prior_day_hall_pass_requests": dict(
        fn="close_prior_day_hall_pass_requests_job", key="duplicate_names", scope="class_id",
        q=dict(pending="select count(*) from pending_actions where class_id = :class_id "
                       "and authoritative_feat='FEAT-PROD-002'"),
        judge=lambda b, a, r: b["pending"] >= 1 and a["pending"] == 0 and r["pending"] == 0),
    "rent_reconciliation": dict(
        fn="run_rent_reconciliation_job", key="tz_pacific_p1", scope="class_id",
        q=dict(cycles="select count(*) from bill_cycles where class_id = :class_id"),
        judge=lambda b, a, r: a["cycles"] > b["cycles"] and r["cycles"] == a["cycles"]),
    "automatic_payroll": dict(
        fn="run_automatic_payroll_job", key="ap_csp_p3", scope="class_id",
        q=dict(completions="select count(*) from payroll_cycle_completion where class_id = :class_id",
               events="select count(*) from payroll_event where class_id = :class_id and mechanism='SYSTEM' "
                      "and payroll_event_type='payroll'"),
        judge=lambda b, a, r: (b["completions"], b["events"]) == (0, 0) and a["completions"] == 1
        and a["events"] >= 1 and r == a),
    "store_item_expiry": dict(
        fn="run_store_item_expiry_job", key="unicode", scope="class_id", pin_hours=100,
        q=dict(granted="select count(*) from entitlement_events where class_id = :class_id "
                       "and event_type='GRANTED' and entitlement_type='DELAYED_USE'",
               expired="select count(*) from entitlement_events where class_id = :class_id "
                       "and event_type='EXPIRED' and entitlement_type='DELAYED_USE'"),
        judge=lambda b, a, r: (b["granted"], b["expired"]) == (1, 0) and (a["granted"], a["expired"]) == (1, 1)
        and r == a),
    "insurance_expiry": dict(
        fn="run_insurance_expiry_job", key="chemistry_p1", scope="class_id",
        q=dict(expired="select count(*) from entitlement_events where class_id = :class_id "
                       "and event_type='EXPIRED' and entitlement_type='INSURANCE'"),
        judge=lambda b, a, r: b["expired"] == 0 and a["expired"] == 1 and r["expired"] == 1),
    "expired_teacher_signups": dict(
        fn="purge_expired_teacher_signups_job", key=None, scope="nonce_hash (pre-class staging row)",
        attr="nonce_hash",
        q=dict(present="select count(*) from teacher_signup_attempts where nonce_hash = :nonce_hash"),
        judge=lambda b, a, r: b["present"] == 1 and a["present"] == 0 and r["present"] == 0),
    # Settlement before interest: interest's own settle-first step would otherwise
    # consume this class's pending rows (it also settles the other classes' funding).
    "ledger_settlement": dict(
        fn="run_ledger_settlement_job", key="biology_block_a", scope="class_id+seat_id",
        q=dict(pending=LED_PEND,
               posted="select coalesce(sum(posted_balance_cents),0) from ledger_balance_snapshot where class_id = :class_id",
               seat_posted="select coalesce(sum(posted_balance_cents),0) from ledger_balance_snapshot "
                           "where class_id = :class_id and seat_id = :seat_id"),
        judge=lambda b, a, r: b["pending"] >= 4 and a["pending"] == 0 and r["pending"] == 0
        and a["posted"] - b["posted"] == 220000 and a["seat_posted"] - b["seat_posted"] == 110000),
    "savings_interest_payout": dict(
        fn="run_savings_interest_job", key="tz_tokyo_p1", scope="class_id+seat_id", pin="next_month",
        q=dict(savings_posted="select coalesce(sum(posted_balance_cents),0) from ledger_balance_snapshot "
                              "where class_id = :class_id and account_type='savings'",
               n="select count(*) from ledger_transaction where class_id = :class_id and type='Interest'",
               total="select coalesce(sum(amount),0) from ledger_transaction where class_id = :class_id and type='Interest'",
               seat_n="select count(*) from ledger_transaction where class_id = :class_id and seat_id = :seat_id "
                      "and type='Interest'"),
        judge=lambda b, a, r: b["savings_posted"] > 0 and b["n"] == 0 and a["n"] >= 1 and a["total"] > 0
        and b["seat_n"] == 0 and a["seat_n"] >= 1
        and all(r[k] == a[k] for k in ("n", "total", "seat_n"))),  # savings_posted legitimately grows (settle-first)
}
ORDER = list(JOBS)


def observe(execute, job, ids):
    spec = JOBS[job]
    key = spec.get("attr", "class_id")
    params = {key: ids[key]}
    if "seat_id" in ids:
        params["seat_id"] = ids["seat_id"]
    return {n: _d(execute(scoped(s, key), {k: v for k, v in params.items() if f":{k}" in s}))
            for n, s in spec["q"].items()}


def judge_job(job, before, after, rerun):
    return "PASS" if JOBS[job]["judge"](before, after, rerun) else "FAIL"


# ----------------------------- seeding --------------------------------------

def _seed_hall(app):
    from tests.helpers import temporal
    from tests.helpers.class_domain import enable_class_feature
    from tests.helpers.classroom_initializer import initialize
    from tests.helpers.hall_pass_requests import seed_pending_hall_pass_request
    c = initialize("duplicate_names", app)
    enable_class_feature(class_id=c.class_id, feature="hall_pass")  # VERIFY feature key
    seed_pending_hall_pass_request(class_id=c.class_id, seat_id=c.students[0].seat.id,
                                   requested_at_utc=temporal.shifted(temporal.now(), hours=-72))
    return dict(class_id=c.class_id)


def _seed_rent(app):
    from tests.helpers.class_domain import enable_class_feature
    from tests.helpers.classroom_initializer import initialize_as_teacher
    client = app.test_client()
    c = initialize_as_teacher("tz_pacific_p1", client, app)
    enable_class_feature(class_id=c.class_id, feature="rent")
    # A new class has no rent until its teacher saves some; the job has nothing to bill without it.
    _browser_csrf(client, "/admin/rent-settings")
    resp = client.post("/admin/rent-settings", data={"rent_amount": "50.00", "frequency_type": "weekly"})
    assert resp.status_code == 302, resp.status_code
    return dict(class_id=c.class_id)


def _seed_payroll(app):
    from app.extensions import db
    from app.feats.base import FEATContext
    from app.models import AttendanceSession
    from tests.helpers import temporal
    from tests.helpers.class_domain import enable_class_feature, put_payroll_setting_in_force
    from tests.helpers.classroom_initializer import initialize
    c = initialize("ap_csp_p3", app)
    cid, now = c.class_id, temporal.now()
    enable_class_feature(class_id=cid, feature="payroll")
    first_pay = temporal.class_day_bounds(cid, temporal.class_date_of(now, cid))[0]  # class-local midnight: due
    put_payroll_setting_in_force(cid, first_pay_date=first_pay, pay_schedule_type="biweekly")
    with FEATContext("FEAT-PROD-001", correlation_id=f"stg-att:{cid}", idempotency_key=f"stg-att:{cid}"):
        db.session.add(AttendanceSession(target_seat_id=c.students[0].seat.id, class_id=cid,
            actor_seat_id=c.teacher_seat_id, reason_code="start_work", timestamp=temporal.shifted(now, minutes=-30)))
        db.session.add(AttendanceSession(target_seat_id=c.students[0].seat.id, class_id=cid,
            actor_seat_id=c.teacher_seat_id, status="inactive", reason_code="done_for_day",
            timestamp=temporal.shifted(now, minutes=-10)))
        db.session.flush()
    return dict(class_id=cid, seat_id=c.students[0].seat.id)


def _fund(c, seat, account, amount):
    from decimal import Decimal as D
    from uuid import uuid4
    from app.feats.base import FEATContext
    from tests.helpers.ledger import create_ledger_idempotent_transaction
    key = f"stg-fund:{uuid4().hex}"
    with FEATContext("FEAT-TEST-SETUP", idempotency_key=key):
        create_ledger_idempotent_transaction(idempotency_key=key, seat_id=seat.id, class_id=c.class_id,
            amount=D(amount), account_type=account, type="payroll", description="Staging scheduler fixture")


def _browser_csrf(client, page="/student/dashboard"):
    """Send the session-bound CSRF token a browser reads from the page meta tag (app-core.js) or form field; CSRF stays on."""
    import re
    with client.application.app_context():  # own `g`: a GET sets g.read_only, which must not leak into seeding writes
        html = client.get(page).get_data(as_text=True)
    m = re.search(r'(?:<meta name="csrf-token" content|name="csrf_token" value)="([^"]+)"', html)
    assert m, f"no csrf-token meta on {page}"
    client.environ_base["HTTP_X_CSRFTOKEN"] = m.group(1)
    # Teacher pages also name the class they were rendered for; app-core.js sends it with each write.
    rendered = re.search(r'<meta name="rendered-class-id" content="([^"]+)"', html)
    if rendered:
        client.environ_base["HTTP_X_INTENDED_CLASS_ID"] = rendered.group(1)


def _seed_store(app):
    from app.feats.base import FEATContext
    from tests.dom.entitlement.helpers import purchase_entitlement_item
    from tests.helpers import temporal
    from tests.helpers.class_domain import enable_class_feature
    from tests.helpers.canonical_classroom import login_student
    from tests.helpers.classroom_initializer import initialize_as_student
    from tests.helpers.store_products import publish_store_product
    client = app.test_client()
    c, s = initialize_as_student("unicode", client, app)
    enable_class_feature(class_id=c.class_id, feature="store")
    _fund(c, s.seat, "checking", "100.00")
    with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"stg-publish:{c.class_id}"):
        p = publish_store_product(class_id=c.class_id, entitlement_type="DELAYED_USE",
            created_by_seat_id=c.teacher_seat_id, name="Expiring pass", price="5.00", auto_expiry_days=3)
    from app.extensions import db
    db.session.commit()
    with temporal.pinned_clock(temporal.shifted(temporal.now(), hours=1)):  # store feature effective_at is just ahead
        # A student session lasts SESSION_TIMEOUT_MINUTES, now checked against the clock: sign in again an hour on.
        login_student(client, s)
        _browser_csrf(client)
        r = purchase_entitlement_item(client, policy_uuid=p.policy_uuid, passphrase=s.passphrase)
    assert r.get_json()["status"] == "success"
    return dict(class_id=c.class_id, seat_id=s.seat_id)


def _seed_insurance(app):
    from app.extensions import db
    from app.feats.base import FEATContext
    from app.services import obligations_service
    from tests.helpers import temporal
    from tests.test_insurance_expiry_job import _buy, _cancel
    from tests.test_insurance_purchase_feat import _setup
    c, policy = _setup(app)  # provisions chemistry_p1
    _buy(c, policy)
    cancel = _cancel(c, policy)
    terminal = obligations_service.get_latest_bill_cycle(cancel.internal_ref)
    with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"stg-bound:{c.class_id}"):
        terminal.cycle_boundary_at = temporal.shifted(temporal.now(), hours=-24)
    db.session.commit()
    return dict(class_id=c.class_id, seat_id=c.students[0].seat.id)


def _seed_signup(app):
    from app.extensions import db
    from app.feats.base import FEATContext
    from app.feats.teacher_signup_feat import _digest, stage_signup
    from app.models import TeacherSignupAttempt
    from tests.helpers import temporal
    nonce = stage_signup(previous_nonce=None, correlation_id="stg-signup", idempotency_key="stg-signup:stage",
        metadata=dict(class_display_name="Staging scheduler fixture", section="P1",
                      class_timezone="America/Los_Angeles", teacher_first_name="Syn", teacher_last_name="Thetic"))
    digest = _digest(nonce)
    with FEATContext("FEAT-TEST-SETUP", idempotency_key="stg-signup:expire"):
        row = TeacherSignupAttempt.query.filter_by(nonce_hash=digest).one()
        row.expires_at = temporal.shifted(temporal.now(), hours=-24)
    db.session.commit()
    return dict(nonce_hash=digest)


def _seed_ledger(app):
    from tests.helpers.classroom_initializer import initialize
    c = initialize("biology_block_a", app)
    for s in c.students[:2]:
        _fund(c, s.seat, "savings", "1000.00")
        _fund(c, s.seat, "checking", "100.00")
    return dict(class_id=c.class_id, seat_id=c.students[0].seat.id)


def _seed_interest(app):
    from app.extensions import db
    from app.feats.base import FEATContext
    from tests.helpers.ledger import settle_ledger_balances
    from tests.helpers.class_domain import enable_class_feature
    from tests.helpers.classroom_initializer import initialize_as_teacher
    client = app.test_client()
    c = initialize_as_teacher("tz_tokyo_p1", client, app)
    enable_class_feature(class_id=c.class_id, feature="banking")
    _browser_csrf(client, "/admin/banking")
    resp = client.post("/admin/banking/settings", data={"interest_apy": "4.00",
        "interest_calculation_type": "compound", "compound_frequency": "daily",
        "interest_payout_frequency": "monthly"})
    assert resp.status_code == 302, resp.status_code
    from tests.helpers import temporal
    # Fund inside the window the tick will close (month +1), as the cadence tests do.
    with temporal.pinned_clock(temporal.class_wall_time(c.class_id, month_start_date(c.class_id, 1), 0, 30)):
        for s in c.students[:2]:
            _fund(c, s.seat, "savings", "1000.00")
            db.session.commit()
            with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"stg-settle:{s.seat.id}"):
                settle_ledger_balances(s.seat.id, c.class_id)  # posted at the window's time, as the cadence tests do
            db.session.commit()
    return dict(class_id=c.class_id, seat_id=c.students[0].seat.id)


SEEDERS = {"close_prior_day_hall_pass_requests": _seed_hall, "rent_reconciliation": _seed_rent,
           "automatic_payroll": _seed_payroll, "store_item_expiry": _seed_store,
           "insurance_expiry": _seed_insurance, "expired_teacher_signups": _seed_signup,
           "ledger_settlement": _seed_ledger, "savings_interest_payout": _seed_interest}


def seed(app, state_path, only=None):
    """Create one synthetic class per job; record the class_id -> job mapping."""
    from app.extensions import db
    if Path(state_path).exists():
        return [check("seed:state", "HARNESS", "FAIL", dict(reason="state file exists; refusing to reseed"))]
    out, state = [], {}
    with app.app_context():
        for job in only or ORDER:
            try:
                state[job] = SEEDERS[job](app)
                db.session.commit()
                verdict, observed = "PASS", dict(seeded=True)
            except Exception as e:  # fail closed: name only, never text
                db.session.rollback()
                verdict, observed = "ERR", dict(exception=e.__class__.__name__)
            out.append(check(f"seed:{job}", "HARNESS", verdict, observed, job=job,
                             class_id=state.get(job, {}).get("class_id"), scope=JOBS[job]["scope"]))
    ids = [v["class_id"] for v in state.values() if "class_id" in v]
    wanted = sum(1 for j in (only or ORDER) if JOBS[j]["key"])
    distinct = len(ids) == len(set(ids)) == wanted
    out.append(check("seed:distinct_classes", "HARNESS", "PASS" if distinct else "FAIL",
                     dict(mapping={j: v.get("class_id") for j, v in state.items()})))
    Path(state_path).write_text(json.dumps(state))
    return out


# ----------------------------- layer 1 --------------------------------------

def _execute(session):
    from sqlalchemy import text
    return lambda sql, params: session.execute(text(sql), params).scalar()


def lock_held_by_other(session):
    from app.scheduler_ownership import SCHEDULER_LOCK_KEY
    ex = _execute(session)
    count, pids = parse_lock_rows(ex(LOCK_SQL.format(key=int(SCHEDULER_LOCK_KEY)), {}))
    mine = int(ex(LOCK_SQL.format(key=int(SCHEDULER_LOCK_KEY)) + " and pid = pg_backend_pid()", {}).split()[0])
    # Only the rehearsal blocker counts: the live scheduler also holds this lock, and it runs jobs while it does.
    blocker = int(ex(LOCK_SQL.format(key=int(SCHEDULER_LOCK_KEY))
                     + " and pid in (select pid from pg_stat_activity where application_name = :app)", {"app": BLOCKER_APP}).split()[0])
    return (count, pids, blocker) == (1, 1, 1) and mine == 0, dict(holders=count, backends=pids, self_holds=mine, blocker_holds=blocker)


def month_start_date(class_id, months_ahead):
    """Class-local date of the 1st of the month ``months_ahead`` months on, by resolver calendar steps."""
    from tests.helpers import temporal
    instant = temporal.now()
    for _ in range(months_ahead):
        month = temporal.class_date_of(instant, class_id).month
        while temporal.class_date_of(instant, class_id).month == month:
            instant = temporal.calendar_days_later(instant, 1, class_id=class_id)
    month = temporal.class_date_of(instant, class_id).month
    while True:  # walk back to day 1 of that month
        earlier = temporal.calendar_days_later(instant, -1, class_id=class_id)
        if temporal.class_date_of(earlier, class_id).month != month:
            return temporal.class_date_of(instant, class_id)
        instant = earlier


def next_month_pin(class_id):
    """The tick: class-local 02:00 on the 1st, two months on, after the funded window (month +1) has closed."""
    from tests.helpers import temporal
    return temporal.class_wall_time(class_id, month_start_date(class_id, 2), 2)


def layer1(app, state, *, log_path=None, only=None, smoke=True):
    from app.extensions import db
    from tests.helpers import temporal
    import app.scheduled_tasks as st
    out, log_path = [], log_path or os.environ.get("LOG_FILE")
    with app.app_context():
        held, obs = lock_held_by_other(db.session)
        out.append(check("layer1:lock_held", "HARNESS", "PASS" if held else "FAIL", obs))
        if not held:
            return out  # fail closed: the live scheduler could race the fixtures
        ex = _execute(db.session)
        for job in [j for j in ORDER if j in (only or ORDER)]:
            spec, ids = JOBS[job], state.get(job)
            if not ids:  # a job never seeded must not vanish from the evidence
                out.append(check(f"layer1:{job}", "RECONSTRUCTED", "ERR", dict(reason="no seeded fixture in state"),
                                 job=job, scope=spec["scope"]))
                continue
            func = getattr(st, spec["fn"])
            pin = None
            if spec.get("pin") == "next_month":
                pin = next_month_pin(ids["class_id"])
            elif spec.get("pin_hours"):
                pin = temporal.shifted(temporal.now(), hours=spec["pin_hours"])
            try:
                off = marker(log_path) if log_path else None
                if off is None:
                    raise EvidenceError("LOG_FILE unset")
                before = observe(ex, job, ids)

                def run_once():
                    with (temporal.pinned_clock(pin) if pin else contextlib.nullcontext()):
                        func()
                    db.session.commit()

                run_once()
                after = observe(ex, job, ids)
                run_once()  # rerun: a second tick must change nothing
                rerun = observe(ex, job, ids)
                errs = error_lines(read_after(log_path, off))
                verdict = "FAIL" if errs else judge_job(job, before, after, rerun)
                observed = dict(before=before, after=after, rerun=rerun, log_errors=errs, pin=pin and pin.isoformat())
            except Exception as e:
                db.session.rollback()
                verdict, observed = "ERR", dict(exception=e.__class__.__name__)
            out.append(check(f"layer1:{job}", "RECONSTRUCTED", verdict, _jsonable(observed),
                             class_id=ids.get("class_id"), job=job, scope=spec["scope"]))
        if smoke:
            attributed = {JOBS[j]["fn"] for j in JOBS}
            for s in st.SCHEDULED_JOB_SPECS:
                if s.func.__name__ in attributed:
                    continue
                try:
                    off = marker(log_path)
                    s.func()
                    db.session.commit()
                    errs = error_lines(read_after(log_path, off))
                    verdict, observed = ("PASS" if not errs else "FAIL"), dict(returned=True, log_errors=errs)
                except Exception as e:
                    db.session.rollback()
                    verdict, observed = "ERR", dict(exception=e.__class__.__name__)
                out.append(check(f"layer1:smoke:{s.id}", "RECONSTRUCTED", verdict, observed, job=s.id,
                                 scope="execution_only (no attributed work)"))
        held2, obs2 = lock_held_by_other(db.session)
        out.append(check("layer1:lock_still_held", "HARNESS", "PASS" if held2 else "FAIL", obs2))
    return out


def _jsonable(o):
    return json.loads(json.dumps(o, default=str))


# ----------------------------- layer 2 --------------------------------------

def sh(argv, timeout=120):
    p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    return p.returncode, p.stdout


def psql_runner(db_name):
    def run(sql):
        rc, out = sh(["runuser", "-u", "postgres", "--", "psql", "-X", "-At", "-d", db_name, "-c", sql])
        if rc != 0 or not out.strip():
            raise EvidenceError("psql failed or returned nothing")
        return out
    return run


def lock_rows(run_sql):
    from app.scheduler_ownership import SCHEDULER_LOCK_KEY
    return parse_lock_rows(run_sql(LOCK_SQL.format(key=int(SCHEDULER_LOCK_KEY))))


def sample_mtimes(path, samples, interval, sleep=_time.sleep):
    out = []
    for i in range(samples):
        try:
            out.append(os.stat(path).st_mtime_ns)
        except OSError:
            out.append(None)
        if i + 1 < samples:
            sleep(interval)
    return out


def _guard(id, fn, **kw):
    """Run one check body; any evidence failure or crash is ERR, never PASS."""
    try:
        verdict, observed = fn()
    except Exception as e:
        verdict, observed = "ERR", dict(error=e.__class__.__name__, detail=str(e)[:120] if isinstance(e, EvidenceError) else "")
    return check(id, "ACTUAL", verdict, observed, scope="process", **kw)


def layer2(*, log_path, heartbeat=DEFAULT_HEARTBEAT, run_sql, expected_ids, second_cmd=None,
           samples=14, interval=5, settle=40, sleep=_time.sleep, run=sh, popen=subprocess.Popen,
           min_changes=2, service="classroom-economy"):
    out = []

    def heartbeat_check():
        n = count_changes(sample_mtimes(heartbeat, samples, interval, sleep))
        return ("PASS" if n >= min_changes else "FAIL"), dict(mtime_changes=n, window_s=(samples - 1) * interval)

    def holder_check():
        c, p = lock_rows(run_sql)
        return ("PASS" if (c, p) == (1, 1) else "FAIL"), dict(holders=c, backends=p)

    out.append(_guard("layer2:heartbeat_changes", heartbeat_check))
    out.append(_guard("layer2:single_lock_holder", holder_check))

    def second():
        if not second_cmd:
            raise EvidenceError("--second-cmd not given")
        m = marker(log_path)
        proc = popen(shlex.split(second_cmd), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            sleep(settle)
            lines = read_after(log_path, m)
            hb = count_changes(sample_mtimes(heartbeat, 12, interval, sleep))
            c, p = lock_rows(run_sql)
        finally:
            proc.terminate()
        notstarted, started = count_lines(lines, "Scheduler not started in pid"), count_lines(lines, "Scheduler started in pid")
        ok = notstarted >= 1 and started == 0 and (c, p) == (1, 1) and 1 <= hb <= 3
        return ("PASS" if ok else "FAIL"), dict(not_started=notstarted, started=started, holders=c, backends=p, heartbeat_changes_60s=hb)

    out.append(_guard("layer2:second_instance_no_scheduler", second))

    state = {}

    def restart():
        m = marker(log_path)
        rc, old = run(["systemctl", "show", "-p", "MainPID", "--value", service])
        rc2, _ = run(["systemctl", "restart", service])
        if rc or rc2 or not old.strip().isdigit():
            raise EvidenceError("systemctl failed")
        holders = []
        for _ in range(settle // 2):  # sample lock holders while the new process takes over
            sleep(2)
            try:
                holders.append(lock_rows(run_sql)[0])
            except EvidenceError:
                holders.append(None)
        rc3, new = run(["systemctl", "show", "-p", "MainPID", "--value", service])
        if rc3 or not new.strip().isdigit():
            raise EvidenceError("systemctl failed")
        state.update(lines=read_after(log_path, m), holders=holders)
        ok = new.strip() != old.strip() and int(new) > 0
        return ("PASS" if ok else "FAIL"), dict(new_pid_differs=ok)

    out.append(_guard("layer2:restart_new_pid", restart))
    if state:
        out.append(_guard("layer2:registration_matches_specs",
                          lambda: (lambda r: (r[0], dict(r[1], started=count_lines(state["lines"], "Scheduler started in pid"))))(
                              registration_diff(state["lines"], expected_ids))))
        out.append(_guard("layer2:restart_lock_holders", lambda: (
            ("PASS" if state["holders"] and None not in state["holders"] and max(state["holders"]) == 1 else "FAIL"),
            dict(samples=state["holders"]))))
        out.append(_guard("layer2:heartbeat_after_restart", heartbeat_check))
    return out


# ----------------------------- CLI ------------------------------------------

def _load_app():
    sys.path.insert(0, os.getcwd())
    from wsgi import app  # service working directory required (loads .env)
    return app


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("seed", "layer1"):
        p = sub.add_parser(name)
        p.add_argument("--state", default=DEFAULT_STATE)
        p.add_argument("--only", nargs="*")
        if name == "layer1":
            p.add_argument("--no-smoke", action="store_true")
            p.add_argument("--log", default=None)
    p = sub.add_parser("layer2")
    p.add_argument("--log", default=os.environ.get("LOG_FILE"))
    p.add_argument("--heartbeat", default=os.environ.get("SCHEDULER_HEALTH_PATH", DEFAULT_HEARTBEAT))
    p.add_argument("--db", default=os.environ.get("CTHDB"))
    p.add_argument("--second-cmd", default=None, help="command line of a second gunicorn on another port")
    a = ap.parse_args(argv)
    if a.cmd == "seed":
        results = seed(_load_app(), a.state, a.only)
    elif a.cmd == "layer1":
        try:
            state = json.loads(Path(a.state).read_text())
        except (OSError, ValueError):
            results = [check("layer1:state", "HARNESS", "ERR", dict(reason="state file missing or unparseable"))]
        else:
            results = layer1(_load_app(), state, log_path=a.log, only=a.only, smoke=not a.no_smoke)
    else:
        if not a.log or not a.db:
            results = [check("layer2:config", "ACTUAL", "ERR", dict(reason="--log and --db (or CTHDB) required"))]
        else:
            app = _load_app()
            from app.scheduled_tasks import SCHEDULED_JOB_SPECS
            results = layer2(log_path=a.log, heartbeat=a.heartbeat, run_sql=psql_runner(a.db),
                             expected_ids=[s.id for s in SCHEDULED_JOB_SPECS], second_cmd=a.second_cmd)
    for r in results:
        print(json.dumps(r, default=str))
    return 0 if all(r["verdict"] == "PASS" for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
