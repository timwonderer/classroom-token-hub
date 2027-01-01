"""Rendered pages and proxy headers carry no ``users.id`` (DOM-OPS-001 §7, INV-ARC-019 §VI)."""

from __future__ import annotations

from app import app, db
from app.feats.base import FEATContext
from app.models import User
from app.services.classroom_setup import create_class
from app.services.context_resolver import PrincipalContext
from app.utils.join_code import generate_join_code
from tests.dom.operation.test_sysadmin_grafana_auth import _create_sysadmin_via_cli
from tests.helpers.classroom_initializer import initialize_as_teacher
from tests.helpers.operation_routes import (
    get_sysadmin_dashboard,
    get_sysadmin_grafana_auth_check,
    seed_sysadmin_session,
)

DISMISS_LITERAL = "'getting_started_dismissed'"


def _assert_no_part_of(user_id, body: str) -> None:
    text = str(user_id)
    assert text not in body
    assert text[:8] not in body and text[-12:] not in body


def _two_sysadmins_signed_in_as_second(client):
    first, _ = _create_sysadmin_via_cli("label_first")
    second, _ = _create_sysadmin_via_cli("label_second")
    first_id, second_id = first.id, second.id
    seed_sysadmin_session(client, user_id=second_id, username="label_second")
    return first_id, second_id


def test_sysadmin_dashboard_numbers_accounts_and_marks_the_signed_in_one(client):
    first_id, second_id = _two_sysadmins_signed_in_as_second(client)

    body = get_sysadmin_dashboard(client).get_data(as_text=True)

    _assert_no_part_of(first_id, body)
    _assert_no_part_of(second_id, body)
    assert "sysadmin_" not in body
    assert ">System administrator 1</span>" in body
    assert ">System administrator 2 (you)</span>" in body
    assert "label_second" in body  # the signed-in account's own header


def test_sysadmin_without_a_readable_name_is_labelled_by_number_and_refused_monitoring(
    client, monkeypatch
):
    first_id, second_id = _two_sysadmins_signed_in_as_second(client)
    with client.session_transaction() as sess:
        del sess["sysadmin_auth_username"]
    # Nothing listens here, so a proxy that fails to refuse cannot reach a real Grafana.
    monkeypatch.setenv("GRAFANA_URL", "http://127.0.0.1:9")

    body = get_sysadmin_dashboard(client).get_data(as_text=True)
    # Header and list row both.
    assert body.count("System administrator 2 (you)") == 2
    _assert_no_part_of(first_id, body)
    _assert_no_part_of(second_id, body)

    probe = get_sysadmin_grafana_auth_check(client)
    assert probe.status_code == 401
    assert "X-Auth-User" not in probe.headers
    assert client.get("/sysadmin/grafana/public/build/app.js").status_code == 401


def test_teacher_settings_page_has_no_user_id(client, app):
    classroom = initialize_as_teacher("chemistry_p1", client, app)

    body = client.get("/admin/customizations").get_data(as_text=True)

    _assert_no_part_of(classroom.teacher_user.id, body)
    # The settings page's restore button and the layout's widget share one key.
    assert body.count(DISMISS_LITERAL) == 2


def test_teacher_seat_with_no_profile_is_shown_as_teacher(client, app):
    classroom = initialize_as_teacher("chemistry_p1", client, app)
    user_id = classroom.teacher_user.id
    # Every page that creates a class requires a name; the class command does not.
    signed_in = PrincipalContext(
        user_id=user_id, actor_role="teacher",
        session_nonce=db.session.get(User, user_id).current_session_nonce,
    )
    with FEATContext("FEAT-CLASS-001", idempotency_key="label:nameless-class"):
        create_class(
            user_id, join_code=generate_join_code(),
            display_name="Nameless", class_timezone="Etc/UTC", principal=signed_in,
        )
    db.session.expire_all()

    body = client.get("/admin/customizations").get_data(as_text=True)

    assert "Currently displaying as: <strong>Teacher</strong>" in body
    _assert_no_part_of(user_id, body)
