"""Operator notice on the student and teacher login pages (app/utils/login_notice.py).

DOM-OPS-001 §Login Page Notice. Contract violations are covered against both
the host gate and this reader in tests/test_guarded_ci_login_notice.py.
"""

import json
from datetime import datetime, timezone

import pytest

from app.utils.login_notice import MAX_NOTICE_FILE_BYTES, parse_login_notice

NOW = datetime(2026, 10, 3, 12, 0, tzinfo=timezone.utc)
FAR_FUTURE = "2099-01-01T00:00:00Z"
LOGIN_PAGES = ("/student/login", "/admin/login")

LEVELS = {
    # level: (alert_card level, Material Symbol, visible label)
    "update": ("info", "info", "Update"),
    "reminder": ("info", "notifications", "Reminder"),
    "heads_up": ("warning", "warning", "Heads up"),
    "urgent": ("danger", "error", "Urgent"),
}


def _notice(level="heads_up", title="Scheduled maintenance Saturday",
            description="Classroom Token Hub is down Saturday 8-10 PM.", expires_at=FAR_FUTURE,
            posted_at="2026-10-01T00:00:00Z"):
    return json.dumps({
        "level": level, "title": title, "description": description,
        "expires_at": expires_at, "posted_at": posted_at,
    })


def _post(app, monkeypatch, tmp_path, content):
    path = tmp_path / "login_notice.json"
    if content is not None:
        path.write_text(content) if isinstance(content, str) else path.write_bytes(content)
    monkeypatch.setitem(app.config, "LOGIN_NOTICE_PATH", str(path))


def _card(html):
    start = html.index('id="loginNotice"')
    return html[html.rindex("<div", 0, start):html.index("</div>\n</div>", start)]


def test_login_notice_parse_returns_fields_before_expiry():
    assert parse_login_notice(_notice(), now=NOW) == {
        "level": "heads_up", "title": "Scheduled maintenance Saturday",
        "description": "Classroom Token Hub is down Saturday 8-10 PM.",
    }


def test_login_notice_parse_hides_at_and_after_expiry():
    assert parse_login_notice(_notice(expires_at="2026-10-03T12:00:00Z"), now=NOW) is None
    assert parse_login_notice(_notice(expires_at="2026-10-02T12:00:00Z"), now=NOW) is None
    assert parse_login_notice(_notice(expires_at="2026-10-03T12:00:01Z"), now=NOW) is not None


def test_login_notice_parse_refuses_the_retired_maintenance_format():
    retired = json.dumps({"message": "Down Saturday.", "expires_at": FAR_FUTURE, "posted_at": "2026-10-01T00:00:00Z"})
    assert parse_login_notice(retired, now=NOW) is None


@pytest.mark.parametrize("page", LOGIN_PAGES)
@pytest.mark.parametrize("level", sorted(LEVELS))
def test_login_notice_shows_level_as_text_icon_and_color(client, app, tmp_path, monkeypatch, page, level):
    alert, icon, label = LEVELS[level]
    _post(app, monkeypatch, tmp_path, _notice(level=level))

    html = client.get(page).get_data(as_text=True)

    card = _card(html)
    assert f"border-{alert}" in card and f"card-header bg-{alert}" in card
    assert f"login-notice--{level}" in card
    assert f'aria-hidden="true">{icon}</span>' in card
    # The level is visible heading text, under the page's h1.
    assert f"{label}: Scheduled maintenance Saturday</h2>" in card
    assert '<p class="mb-0 login-notice-description">Classroom Token Hub is down Saturday 8-10 PM.</p>' in card
    assert 'role="status"' in card
    assert html.count('id="loginNotice"') == 1


@pytest.mark.parametrize("page", LOGIN_PAGES)
def test_login_notice_text_is_escaped(client, app, tmp_path, monkeypatch, page):
    _post(app, monkeypatch, tmp_path, _notice(
        level="update", title="<script>alert(1)</script>",
        description='<a href="https://evil.example">Sign in here</a>',
    ))
    html = client.get(page).get_data(as_text=True)
    assert "Update: &lt;script&gt;alert(1)&lt;/script&gt;</h2>" in html
    assert "&lt;a href=&#34;https://evil.example&#34;&gt;Sign in here&lt;/a&gt;" in html
    assert "<script>alert(1)" not in html and 'href="https://evil.example"' not in html


@pytest.mark.parametrize("page", LOGIN_PAGES)
@pytest.mark.parametrize("content", [
    None,                                                       # no file
    "{not json",
    b'{"level": "caf\xe9"}',                                    # not UTF-8
    _notice(expires_at="2000-01-01T00:00:00Z", posted_at="1999-01-01T00:00:00Z"),
    _notice(level="critical"),
    json.dumps({**json.loads(_notice()), "html": "<b>x</b>"}),
    json.dumps({"message": "Down Saturday.", "expires_at": FAR_FUTURE}),   # retired format
], ids=["absent", "broken", "not-utf8", "expired", "unknown-level", "extra-field", "retired-format"])
def test_login_notice_absent_or_invalid_never_breaks_login(client, app, tmp_path, monkeypatch, page, content):
    _post(app, monkeypatch, tmp_path, content)
    response = client.get(page)
    assert response.status_code == 200
    assert b'id="loginNotice"' not in response.data


@pytest.mark.parametrize("description", ["Down Saturday.", "Cerrado el sábado."])
def test_login_notice_reader_enforces_the_size_limit_in_bytes(client, app, tmp_path, monkeypatch, description):
    raw = json.dumps(json.loads(_notice(description=description)), ensure_ascii=False).encode()
    padded = raw + b" " * (MAX_NOTICE_FILE_BYTES - len(raw))
    _post(app, monkeypatch, tmp_path, padded)
    assert b'id="loginNotice"' in client.get("/student/login").data
    _post(app, monkeypatch, tmp_path, padded + b" ")
    response = client.get("/student/login")
    assert response.status_code == 200 and b'id="loginNotice"' not in response.data
