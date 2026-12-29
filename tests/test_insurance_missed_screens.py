"""Screens for missed insurance billing periods (#2048, plan v5 step 6)."""
from contextlib import contextmanager
from uuid import uuid4

from sqlalchemy import event

from app.extensions import db
from app.feats.insurance_coverage_renewal_feat import RETRY, SKIP
from app.models import InsuranceClaim, ObligationAssessment
from app.scheduled_tasks import run_insurance_expiry_job
from tests.helpers import temporal
from tests.helpers.canonical_classroom import login_student, login_teacher
from tests.helpers.classroom_initializer import initialize
from tests.test_insurance_missed_claims import _file, _loss
from tests.test_insurance_missed_decisions import World

POST_URL = "/admin/insurance/missed-premiums"


def _world(app, **terms):
    return World(initialize("chemistry_p1", app), **terms)


def _outage(app, **terms):
    w = _world(app, **terms)
    w.run_job(w.at(26, 9))
    return w


@contextmanager
def _writes():
    seen = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().split(None, 1)[0].upper() in ("INSERT", "UPDATE", "DELETE"):
            seen.append(statement)

    event.listen(db.engine, "before_cursor_execute", capture)
    try:
        yield seen
    finally:
        event.remove(db.engine, "before_cursor_execute", capture)


def _get(client, when, url):
    with temporal.pinned_clock(when):
        with _writes() as writes:
            response = client.get(url)
    assert response.status_code == 200, (url, response.status_code)
    # Sign-in bookkeeping is not a domain write; no insurance or ledger row moves.
    assert not [s for s in writes if any(t in s for t in (
        "bill_cycles", "assessment_events", "entitlement_events", "insurance_claim", "ledger_",
    ))]
    return " ".join(response.get_data(as_text=True).split())


def _as_teacher(w, client, when):
    with temporal.pinned_clock(when):
        login_teacher(client, w.classroom)


def _as_student(w, client, when):
    with temporal.pinned_clock(when):
        login_student(client, w.students[0])


def _assessments(w):
    db.session.expire_all()
    return ObligationAssessment.query.filter_by(class_id=w.class_id).count()


def _post(client, w, when, offering, choice, as_student=False, **extra):
    # Teacher sessions are a fixed window, so sign in at the instant of the request.
    (_as_student if as_student else _as_teacher)(w, client, when)
    with temporal.pinned_clock(when):
        response = client.post(POST_URL, data={
            "offering_id": offering.offering_id, "choice": choice,
            "cycle_id": offering.cycle_ids, **extra,
        }, follow_redirects=True)
    return response, " ".join(response.get_data(as_text=True).split())


def test_the_dashboard_shows_what_was_not_billed_and_records_a_skip(app, client):
    w = _outage(app)
    _as_teacher(w, client, w.at(26, 10))

    page = _get(client, w.at(26, 10), "/admin/")

    [offering] = w.shown(w.at(26, 10))
    assert "Missed insurance billing: Cover" in page
    assert "Retry billing" in page and "Skip these periods" in page
    response, after = _post(client, w, w.at(26, 11), offering, SKIP)
    assert response.status_code == 200
    assert "Nothing is owed for those periods" in after
    assert "Missed insurance billing" not in _get(client, w.at(26, 11), "/admin/")


def test_a_stale_and_an_unrecorded_decision_each_say_why(app, client):
    w = _outage(app)
    [offering] = w.shown(w.at(26, 10))

    pending = _post(client, w, w.at(33, 9), offering, RETRY)[1]
    assert "has not finished recording" in pending
    w.run_job(w.at(33, 10))
    before = _assessments(w)
    stale = _post(client, w, w.at(33, 11), offering, RETRY)[1]

    assert "changed since this page was loaded" in stale
    assert _assessments(w) == before


def test_the_decision_refuses_a_missing_csrf_token_and_a_student(app, client):
    w = _outage(app)
    [offering] = w.shown(w.at(26, 10))
    before = _assessments(w)
    assert _post(client, w, w.at(26, 10), offering, SKIP, as_student=True)[0].request.path != "/admin/"
    app.config["WTF_CSRF_ENABLED"] = True
    try:
        assert _post(client, w, w.at(26, 11), offering, SKIP)[0].status_code == 400
    finally:
        app.config["WTF_CSRF_ENABLED"] = False

    assert _assessments(w) == before


def test_the_review_page_states_the_interruption_without_extending_the_window(app, client):
    w = _outage(app)
    claim_id = _file(w, w.at(26, 10), _loss(w, w.at(18, 9))).claim_id  # D+7 was Jan 25
    _as_teacher(w, client, w.at(26, 11))

    page = _get(client, w.at(26, 11), f"/admin/insurance/claim/{claim_id}")

    assert "Filing was interrupted" in page
    assert "No coverage period was recorded from" in page
    assert "Filed after the 7-day window closed" in page


def test_a_recorded_unbilled_period_shows_nothing_about_filing(app, client):
    w = _outage(app)
    w.run_job(w.at(33, 9))  # period 4 recorded on time, unbilled while undecided
    claim_id = _file(w, w.at(34, 10), _loss(w, w.at(25, 9))).claim_id  # D+7 was Feb 1
    _as_teacher(w, client, w.at(34, 11))

    page = _get(client, w.at(34, 11), f"/admin/insurance/claim/{claim_id}")

    assert "Filing was interrupted" not in page


def test_skipped_periods_read_as_nothing_owed(app, client):
    w = _outage(app)
    assert w.decide(w.at(26, 10), SKIP).success
    _as_student(w, client, w.at(26, 11))

    page = _get(client, w.at(26, 11), f"/student/insurance/policy/{w.policy}")

    assert "Nothing owed (waived)" in page


def test_pending_reconciliation_is_shown_before_the_student_files(app, client):
    w = _world(app)
    _as_student(w, client, w.at(26, 9))

    page = _get(client, w.at(26, 9), f"/student/insurance/claim/{w.policy}")
    market = _get(client, w.at(26, 9), "/student/insurance")

    assert "has not been rejected" in page and 'name="claim_nonce"' not in page
    assert "reconciliation is pending" in market


def test_ended_coverage_with_missed_billing_can_be_claimed_by_entitlement(app, client):
    w = _outage(app)
    loss = _loss(w, w.at(19, 9))
    assert w.cancel(w.at(26, 10)).success
    with temporal.pinned_clock(w.at(32, 9)):
        run_insurance_expiry_job()
    [entitlement] = w.entitlements()
    url = f"/student/insurance/claim/{w.policy}?entitlement={entitlement}"
    _as_student(w, client, w.at(32, 10))

    assert "Ended coverage you can still claim on" in _get(client, w.at(32, 10), "/student/insurance")
    assert "entitlement=" in _get(client, w.at(32, 10), url)
    with temporal.pinned_clock(w.at(32, 10)):
        response = client.post(url, data={"transaction_id": str(loss), "claim_nonce": uuid4().hex})

    assert response.status_code == 302
    db.session.expire_all()
    assert InsuranceClaim.query.filter_by(class_id=w.class_id).count() == 1
