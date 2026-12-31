"""Logs carry public seat and class ids, never a student's name (INV-ARC-005 §V).

On 2026-10-02 the production journal showed one line per student for every
bulk hall-pass adjustment, each carrying the student's full name — decrypted
from ``identity_profiles``, whose names are stored with ``PIIEncryptedType``
precisely so they never sit in plaintext (INV-ARC-018). The route now names the
seat by ``seats.public_id`` alone: the internal ids stay inside the database
(DOM-OPS-001 §7), and the line prefix already carries the class's public id.

Two layers: a behavioural regression on the route that shipped the defect, and
a structural guard over ``app/`` so the next logger call cannot read a name off
the profile either.
"""

from __future__ import annotations

import logging
from pathlib import Path

from tests.guards.pii_in_log_calls import count_logger_calls, find_pii_in_log_calls
from tests.helpers.classroom_initializer import initialize_as_teacher
from tests.helpers.class_request import class_request

REPO_ROOT = Path(__file__).resolve().parents[1]
APP_ROOT = REPO_ROOT / "app"


# --------------------------------------------------------------------------
# Behavioural regression — the route that shipped the defect
# --------------------------------------------------------------------------

def test_bulk_hall_pass_adjustment_logs_seat_and_class_not_name(client, app, caplog):
    classroom = initialize_as_teacher("chemistry_p1", client, app)
    student = classroom.students[0]

    with caplog.at_level(logging.INFO):
        response = class_request(client, classroom.class_id).post(
            "/admin/students/bulk-adjust-hall-pass-entitlements",
            json={"student_ids": [student.seat_id], "update_type": "add", "value": 2, "request_id": "pii-check"},
        )

    assert response.status_code == 200, response.get_data(as_text=True)
    assert response.get_json()["status"] == "success"

    lines = [r.getMessage() for r in caplog.records if "hall pass entitlements" in r.getMessage()]
    assert len(lines) == 1, lines
    line = lines[0]
    assert f"seat={student.seat.public_id}" in line
    assert f"seat_id={student.seat_id}" not in line
    assert classroom.class_id not in line

    every_message = "\n".join(r.getMessage() for r in caplog.records)
    assert student.first_name not in every_message
    assert student.last_name not in every_message


# --------------------------------------------------------------------------
# Structural guard
# --------------------------------------------------------------------------

def _app_sources() -> list[Path]:
    return sorted(APP_ROOT.rglob("*.py"))


def test_no_logger_call_in_app_reads_a_name():
    violations = []
    for path in _app_sources():
        violations += find_pii_in_log_calls(
            path.read_text(encoding="utf-8"), str(path.relative_to(REPO_ROOT))
        )

    assert not violations, (
        "logger calls that read a student's name — logs must carry no PII "
        "(INV-ARC-005 §V). Log seat_id and class_id instead:\n  "
        + "\n  ".join(str(v) for v in violations)
    )


def test_guard_still_recognises_the_app_logger_calls():
    """SOP-TEST-003 §IX.A(4): a rename of the logger must not turn the guard off."""
    total = sum(count_logger_calls(p.read_text(encoding="utf-8")) for p in _app_sources())
    assert total > 200, f"guard recognised only {total} logger calls in app/"

    admin = (APP_ROOT / "routes" / "admin.py").read_text(encoding="utf-8")
    assert count_logger_calls(admin) > 0


# --------------------------------------------------------------------------
# Mutation proofs — SOP-TEST-003 §IX.A
# --------------------------------------------------------------------------

def test_detector_reports_the_shipped_hall_pass_line_verbatim():
    shipped = '''
def bulk():
    current_app.logger.info(
        f"Admin adjusted hall pass entitlements for student {student.id} ({student.identity_profile.full_name if student.identity_profile else 'unknown'}): {update_type} {value}, new value: {new_value}"
    )
'''
    violations = find_pii_in_log_calls(shipped)
    assert len(violations) == 1
    assert violations[0].line == 3


def test_detector_reports_percent_style_args():
    """The lazy-format spelling, which a check of f-strings alone would miss."""
    source = 'logger.info("seat %s (%s)", seat.id, profile.first_name)\n'
    assert [v.field for v in find_pii_in_log_calls(source)] == ["first_name"]


def test_detector_reports_names_passed_through_extra():
    source = 'app.logger.warning("claim failed", extra={"who": seat.identity_profile.last_name})\n'
    assert len(find_pii_in_log_calls(source)) == 1


def test_detector_reports_a_name_held_in_a_local():
    source = 'full_name = profile.full_name\nlogger.error("adjusted %s", full_name)\n'
    violations = find_pii_in_log_calls(source)
    assert [v.line for v in violations] == [2]


def test_detector_reports_any_receiver_name():
    """Shape, not variable names: ``_probe.first_name`` is caught like ``profile.first_name``."""
    source = 'logging.getLogger(__name__).info(f"{_probe_profile.first_name}")\n'
    assert len(find_pii_in_log_calls(source)) == 1


def test_detector_reports_format_calls_and_last_initial():
    source = 'self._log.debug("{} {}".format(seat.id, p.last_initial))\n'
    assert len(find_pii_in_log_calls(source)) == 1


def test_detector_reports_a_name_held_in_a_local_of_any_spelling():
    """Taint follows the assignment, not the variable's name — including a chain."""
    source = (
        "who = student.identity_profile.full_name\n"
        "label = f'{who} ({seat.id})'\n"
        "logger.info('adjusted %s', label)\n"
    )
    violations = find_pii_in_log_calls(source)
    assert [(v.line, v.field) for v in violations] == [(3, "label")]


def test_detector_reports_a_logger_bound_to_an_arbitrary_name():
    source = (
        "import logging\n"
        "audit = logging.getLogger('cth.audit')\n"
        "def f(seat):\n"
        "    audit.info('seat %s %s', seat.id, seat.identity_profile.first_name)\n"
    )
    assert [v.line for v in find_pii_in_log_calls(source)] == [4]


def test_detector_reports_a_logger_method_bound_to_a_name():
    """The shape app/services/operational_event_service.py really uses."""
    source = (
        "log_fn = current_app.logger.warning if severe else current_app.logger.info\n"
        "log_fn('OPERATIONAL_EVENT %s', profile.last_name)\n"
    )
    assert [v.line for v in find_pii_in_log_calls(source)] == [2]


def test_detector_resolves_the_real_logger_method_alias():
    """SOP-TEST-003 §IX.A(4): the alias in app/ is still resolved, so a name
    injected into the real ``log_fn(...)`` call is reported."""
    path = APP_ROOT / "services" / "operational_event_service.py"
    source = path.read_text(encoding="utf-8")
    real_call = 'log_fn("OPERATIONAL_EVENT %s", log_payload)'
    assert real_call in source, "the alias this proof mutates has moved; update the proof"
    assert find_pii_in_log_calls(source) == []

    mutated = source.replace(
        real_call, 'log_fn("OPERATIONAL_EVENT %s %s", log_payload, seat.identity_profile.full_name)'
    )
    assert len(find_pii_in_log_calls(mutated)) == 1


def test_detector_is_quiet_on_lawful_log_lines():
    source = '''
current_app.logger.info(
    "Admin adjusted hall pass entitlements seat=%s: %s %s, new value: %s",
    student.public_id, update_type, value, new_value,
)
logger.info("class %s renamed", class_row.display_name)
logger.exception("Unhandled exception", extra={"route": request.path})
updated.append(student.identity_profile.full_name)
flash(f"Updated {profile.full_name}")
audit = logging.getLogger("cth.audit")
audit.info("seat %s class %s", seat.id, class_id)
'''
    assert find_pii_in_log_calls(source) == []
