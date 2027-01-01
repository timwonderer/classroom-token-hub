"""#1939: obligation output computed while obligation reads were unscoped is withheld, not corrected.

From the v2.4.5 release run until the v2.7.3 restart, obligation reads lacked their class_id
condition (#1752, fixed by #1936). Interpretation records computed in that window are kept as
stored (DOM-ITR-001 §IX); the page withholds Q3-C1/C2/C3 and the obligation_outcomes and
teacher_support signals of Q9-C1, with a notice, and presents everything else unchanged. The guard
decides by the record's own computed_at, never by reading another class (INV-ARC-004).
"""

from __future__ import annotations

import copy
from datetime import datetime

import pytest
from bs4 import BeautifulSoup

from app.extensions import db
from app.feats.base import FEATContext
from app.models import InterpretationCycleRecord
from app.services.interpretation.presentation import (
    WITHHELD_NOTICE,
    InterpretationCycleSummary,
    build_cycle_view,
)
from tests.helpers.classroom_initializer import initialize_as_teacher

V245_RELEASE_RUN = datetime.fromisoformat("2026-11-14T07:13:58+00:00")
V273_RESTART = datetime.fromisoformat("2026-12-11T12:58:34+00:00")
IN_WINDOW = datetime.fromisoformat("2026-12-04T20:00:00+00:00")
BEFORE = datetime.fromisoformat("2026-11-14T07:13:57+00:00")
AFTER = datetime.fromisoformat("2026-12-18T20:00:00+00:00")
OBLIGATION_CANDIDATES = {"Q3-C1", "Q3-C2", "Q3-C3"}


def _observations():
    return [
        {"candidate_id": "Q1b-C1", "applicability": "computed",
         "value": {"kind": "fraction", "numerator": 3, "denominator": 4, "value": "0.7500"}},
        {"candidate_id": "Q2-C2", "applicability": "computed",
         "value": {"kind": "amount", "value": "10.00", "unit": "tokens"}},
        {"candidate_id": "Q3-C1", "applicability": "computed",
         "value": {"kind": "category_fractions_by_type", "obligation_types": {
             "RENT": {"kind": "category_fractions", "categories": [
                 {"category": "1_satisfied_payment_only", "numerator": 2, "denominator": 5,
                  "value": "0.4000"}]}}}},
        {"candidate_id": "Q3-C2", "applicability": "computed",
         "value": {"kind": "coverage_by_type", "obligation_types": {
             "RENT": {"assessed_cents": 5000, "student_paid_cents": 1400,
                      "waived_cents": 1600, "unmet_cents": 2000}}}},
        {"candidate_id": "Q3-C3", "applicability": "computed",
         "value": {"kind": "counts", "items": [{"label": "RENT:payment", "count": 3}], "total": 3}},
        {"candidate_id": "Q9-C1", "applicability": "computed", "value": {"kind": "signal_set", "signals": [
            {"signal_id": "labor_participation", "applicability": "computed",
             "value": {"kind": "distribution", "count": 4, "p10": "0", "p25": "0", "p50": "1",
                       "p75": "1", "p90": "1", "iqr": "1"}},
            {"signal_id": "obligation_outcomes", "applicability": "computed",
             "value": {"kind": "counts", "items": [{"label": "unsatisfied", "count": 7}], "total": 7}},
            {"signal_id": "teacher_support", "applicability": "computed",
             # The shape stored before the waiver total was removed; it must still render.
             "value": {"kind": "counts", "items": [{"label": "teacher_inflows", "count": 2},
                                                   {"label": "waived_events", "count": 5}], "total": 7}},
            {"signal_id": "persistence", "applicability": "not_applicable", "value": None}]}},
    ]


def _view(computed_at, observations=None):
    summary = InterpretationCycleSummary("cycle-1", computed_at, computed_at, computed_at)
    view = build_cycle_view(summary, {"schema_version": 1, "observations": observations or _observations()})
    return {o.candidate_id: o for section in view.sections for o in section.observations}


@pytest.mark.parametrize("computed_at", [V245_RELEASE_RUN, IN_WINDOW])
def test_obligation_candidates_are_withheld_in_the_window(computed_at):
    obs = _view(computed_at)
    for cid in OBLIGATION_CANDIDATES:
        assert obs[cid].applicability == "withheld"
        assert obs[cid].value is None
        assert obs[cid].withheld_notice == WITHHELD_NOTICE


@pytest.mark.parametrize("computed_at", [BEFORE, V273_RESTART, AFTER])
def test_obligation_candidates_are_shown_outside_the_window(computed_at):
    obs = _view(computed_at)
    for cid in OBLIGATION_CANDIDATES:
        assert obs[cid].applicability == "computed"
        assert obs[cid].withheld_notice is None
    assert any("$50.00 owed" in line for line in obs["Q3-C2"].value.supporting)


def test_only_the_obligation_signals_of_q9_are_withheld():
    lines = _view(IN_WINDOW)["Q9-C1"].value.supporting
    assert "Obligation outcomes: not shown for this cycle (see the obligations notice)." in lines
    assert "Teacher support: not shown for this cycle (see the obligations notice)." in lines
    assert not any("7 unpaid" in line or "5 waivers granted" in line for line in lines)
    assert any(line.startswith("Attendance per student: about") for line in lines)
    assert any(line.startswith("Persistence across cycles: not available yet") for line in lines)
    shown = _view(AFTER)["Q9-C1"].value.supporting
    assert "Obligation outcomes: 7 unpaid." in shown
    assert "Teacher support: 2 teacher credits, 5 waivers granted." in shown


def test_other_candidates_present_the_same_in_and_out_of_the_window():
    inside, outside = _view(IN_WINDOW), _view(AFTER)
    for cid in ("Q1b-C1", "Q2-C2"):
        assert inside[cid] == outside[cid]
    assert inside["Q1b-C1"].value.display == "3 of 4 students (75.00%)"


def test_the_stored_payload_is_not_modified():
    observations = _observations()
    before = copy.deepcopy(observations)
    _view(IN_WINDOW, observations)
    assert observations == before


def test_the_page_shows_the_notice_instead_of_the_stored_obligation_values(client, app):
    classroom = initialize_as_teacher("chemistry_p1", client, app)
    with app.app_context():
        with FEATContext("FEAT-PROD-004", idempotency_key="rec:withheld"):
            db.session.add(InterpretationCycleRecord(
                class_id=classroom.class_id, payroll_cycle_id="cycle-withheld",
                cycle_started_at=IN_WINDOW, cycle_completed_at=IN_WINDOW, computed_at=IN_WINDOW,
                reference_configuration={"schema_version": 1, "economic_engine": {}, "policy": {}},
                observations_json={"schema_version": 1, "observations": _observations()}))
            db.session.flush()
        db.session.commit()

    response = client.get("/admin/interpretation/?cycle=cycle-withheld")
    assert response.status_code == 200
    text = BeautifulSoup(response.data, "html.parser").get_text(" ", strip=True)
    assert text.count(WITHHELD_NOTICE) == 3
    assert "$50.00 owed" not in text and "3 obligation events recorded" not in text
    assert "3 of 4 students (75.00%)" in text
    with app.app_context():
        stored = db.session.get(InterpretationCycleRecord, InterpretationCycleRecord.query.filter_by(
            payroll_cycle_id="cycle-withheld").one().id)
        assert stored.observations_json["observations"] == _observations()
