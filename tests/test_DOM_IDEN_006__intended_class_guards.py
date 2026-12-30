"""DOM-IDEN-006 §X.A: structural guards, each with a mutation proof (SOP-TEST-003 §IX.A)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from flask import Blueprint, Flask

from app.auth import admin_required, outside_class_scope
from tests.guards.class_assertion import (
    declarations,
    fetch_violations,
    form_violations,
    route_violations,
    teacher_templates,
)
from tests.helpers.browser import launch_chromium

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover - environment-dependent dependency
    sync_playwright = None

REPO = Path(__file__).resolve().parent.parent

#: Endpoints that accept a non-safe method from a caller who is not signed in. Pinned: add only a
#: route that carries no authority. A signed-in view is gated or declared, never listed here.
UNAUTHENTICATED = frozenset({
    "admin.confirm_reset", "admin.login", "admin.passkey_auth_finish",
    "admin.passkey_auth_start", "admin.recover", "admin.recovery_select_class",
    "admin.recovery_submit_class_code", "admin.reset_credentials", "admin.resume_credentials",
    "admin.save_recovery_progress", "admin.signup",
    "api.handle_tap", "main.verify_hall_pass", "recovery.account_lookup",
    "student.claim_account", "student.create_username", "student.login", "student.logout",
    "student.select_class_context", "student.setup_pin_passphrase", "student.verify_saved_username",
    "sysadmin.login", "sysadmin.logout", "sysadmin.passkey_auth_finish", "sysadmin.passkey_auth_start",
})

#: The only teacher views outside the requirement, and why.
DECLARED = {
    "admin.account_delete": "account",
    "admin.create_new_class": "class_creation",
    "admin.logout": "session",
    "admin.passkey_cancel": "account",
    "admin.passkey_delete": "account",
    "admin.passkey_register_finish": "account",
    "admin.passkey_register_start": "account",
    "admin.select_class_context": "class_selection",
    "admin.set_current_class": "class_selection",
    "admin.setup_recovery": "account",
    "admin.totp_replace_cancel": "account",
    "admin.totp_replace_challenge": "account",
    "admin.totp_replace_confirm": "account",
    "admin.totp_replace_start": "account",
    "api.rotate_hall_pass_verify_token": "account",
}

#: Account and sign-in requests only; no class-scoped caller.
FETCH_ALLOWED = {"static/js/passkey.js"}
#: The helper itself, which adds the header.
FETCH_IMPLEMENTATION = "static/js/app-core.js"


def _templates():
    root = REPO / "templates"
    return {p.relative_to(root).as_posix(): p.read_text(encoding="utf-8") for p in root.rglob("*.html")}


def test_DOM_IDEN_006__every_non_safe_route_has_one_authority(app):
    assert route_violations(app.url_map, app.view_functions, UNAUTHENTICATED) == []
    assert declarations(app.view_functions) == DECLARED


def test_DOM_IDEN_006__teacher_forms_render_the_assertion():
    sources = _templates()
    names = teacher_templates(sources)
    assert {"admin_banking.html", "components/unpaid_work_notice.html", "student_detail.html"} <= names
    exempt = set(DECLARED)
    found = {name: lines for name in names if (lines := form_violations(sources[name], exempt))}
    assert found == {}


def test_DOM_IDEN_006__teacher_scripts_send_through_csrfFetch():
    sources = _templates()
    checked = {f"templates/{name}": sources[name] for name in teacher_templates(sources)}
    for source in list(checked.values()):
        for script in re.findall(r"""(?:static_url\(\s*|filename\s*=\s*)['"](js/[^'"]+\.js)['"]""", source):
            checked[f"static/{script}"] = (REPO / "static" / script).read_text(encoding="utf-8")
    assert {"static/js/economy-balance.js", "static/js/attendance-correction.js"} <= set(checked)
    found = {
        path: lines
        for path, source in checked.items()
        if path not in FETCH_ALLOWED | {FETCH_IMPLEMENTATION} and (lines := fetch_violations(source))
    }
    assert found == {}


# ---------------------------------------------------------------------------
# Mutation proofs
# ---------------------------------------------------------------------------

def _app_with_new_blueprint():
    synthetic = Flask("synthetic")
    blueprint = Blueprint("newthing", __name__)

    def view():
        return ""

    def reversed_order():
        return ""

    blueprint.add_url_rule("/ungated", "ungated", view, methods=["POST"])
    # The route registered above the gate: what runs is the undecorated function.
    blueprint.add_url_rule("/reversed", "reversed", reversed_order, methods=["DELETE"])
    admin_required(reversed_order)
    blueprint.add_url_rule("/gated", "gated", admin_required(lambda: ""), methods=["PATCH"])
    blueprint.add_url_rule("/read", "read", lambda: "", methods=["GET"])
    synthetic.register_blueprint(blueprint)
    synthetic.add_url_rule("/bare", "bare", lambda: "", methods=["PUT"])
    return synthetic


def test_DOM_IDEN_006__guard_reports_ungated_and_ungated_order_routes_in_any_blueprint():
    synthetic = _app_with_new_blueprint()
    assert route_violations(synthetic.url_map, synthetic.view_functions, set()) == [
        "bare", "newthing.reversed", "newthing.ungated",
    ]


def test_DOM_IDEN_006__guard_takes_a_declaration_as_the_one_authority_of_an_ungated_view():
    from flask import Flask
    synthetic = Flask(__name__)
    synthetic.add_url_rule("/out", "out", outside_class_scope("session")(lambda: ""), methods=["POST"])
    assert route_violations(synthetic.url_map, synthetic.view_functions, set()) == []
    assert route_violations(synthetic.url_map, synthetic.view_functions, {"out"}) == ["out"]


def test_DOM_IDEN_006__guard_reports_an_added_declaration(app):
    extra = outside_class_scope("account")(admin_required(lambda: ""))
    assert declarations({**app.view_functions, "admin.new_thing": extra}) != DECLARED


FIELD = "{{ intended_class_input }}"


@pytest.mark.parametrize("source, lines", [
    ('<form method="post" action="{{ url_for(\'admin.x\') }}"></form>', [1]),
    ('<form method=POST action="">\n</form>', [1]),
    ('<form method="post">{# ' + FIELD + ' #}</form>', [1]),
    ('<form method="post"><!-- ' + FIELD + ' --></form>', [1]),
    # Only the neighbouring form carries it.
    ('<form method="post">\n</form>\n<form method="post">' + FIELD + "</form>", [1]),
    ('<form method="post" action="{{ url_for(\'admin.logout\') if a else url_for(\'admin.x\') }}"></form>', [1]),
    ('<form method="post" action="{{ url_for(\'admin.logout\') }}"></form>', []),
    ('<form method="post" data-x="{% if a > 1 %}y{% endif %}">' + FIELD + "</form>", []),
    ('<form method="get"></form>', []),
])
def test_DOM_IDEN_006__guard_reports_a_form_without_the_field(source, lines):
    assert form_violations(source, {"admin.logout"}) == lines


def test_DOM_IDEN_006__guard_follows_extends_and_include():
    sources = {
        "layout_admin.html": "", "mid.html": '{% extends "layout_admin.html" %}',
        "page.html": "{% extends 'mid.html' %}{% include 'part.html' %}", "part.html": "", "student.html": "",
    }
    assert teacher_templates(sources) == {"layout_admin.html", "mid.html", "page.html", "part.html"}


@pytest.mark.parametrize("source, lines", [
    # Carries its own CSRF header, which the CSRF guard accepts; it states no class.
    ("fetch('/a', {method: 'POST', headers: {'X-CSRFToken': t}})", [1]),
    ("window.fetch('/a', {method: 'delete'})", [1]),
    ("fetch(url, {method: verb})", [1]),
    ("fetch(url, {method})", [1]),
    ("fetch(url, {...options})", [1]),
    ("fetch(url, options)", [1]),
    ("navigator.sendBeacon('/a', body)", [1]),
    ("window.AppCore.csrfFetch('/a', {method: 'POST'})", []),
    ("fetch(`/a?${p.toString()}`)", []),
    ("fetch('/a', {headers: {method: 'GET'}, method: 'POST'})", [1]),
    ("fetch('/a', {method: 'GET', method: 'POST'})", [1]),
    ("fetch('/a', {headers: {method: 'GET'}})", [1]),
    ("fetch('/a', {method: 'GET', headers: {}})", []),
    ("fetch('/a', {headers: {'X-Requested-With': 'XMLHttpRequest'}})", []),
])
def test_DOM_IDEN_006__guard_reports_a_request_around_csrfFetch(source, lines):
    assert fetch_violations(source) == lines


@pytest.mark.skipif(sync_playwright is None, reason="Playwright Python package is unavailable")
def test_DOM_IDEN_006__csrfFetch_sends_the_rendered_class_on_non_safe_methods():
    """The real app-core: the header is the page's meta value, not one a caller supplies."""
    page_html = (
        '<!doctype html><html lang="en"><head><meta name="rendered-class-id" content="rendered">'
        '</head><body><script src="/static/js/app-core.js"></script></body></html>'
    )
    seen = []

    def record(route):
        seen.append((route.request.method, route.request.headers.get("x-intended-class-id")))
        route.fulfill(status=200, body="{}")

    with sync_playwright() as playwright:
        try:
            chromium = launch_chromium(playwright)
        except Exception as exc:  # pragma: no cover - browser installation varies
            pytest.skip(f"Chromium is unavailable: {exc}")
        with chromium:
            page = chromium.new_page()
            page.route("http://cth.test/page", lambda r: r.fulfill(status=200, content_type="text/html", body=page_html))
            page.route("http://cth.test/static/js/app-core.js", lambda r: r.fulfill(
                status=200, content_type="application/javascript",
                body=(REPO / FETCH_IMPLEMENTATION).read_bytes()))
            page.route("http://cth.test/x", record)
            page.goto("http://cth.test/page")
            page.evaluate("""async () => {
                await window.AppCore.csrfFetch('/x', {method: 'POST', headers: {'X-Intended-Class-Id': 'other'}});
                await window.AppCore.csrfFetch('/x', {method: 'delete'});
                await window.AppCore.csrfFetch('/x');
            }""")

    assert seen == [("POST", "rendered"), ("DELETE", "rendered"), ("GET", None)]
