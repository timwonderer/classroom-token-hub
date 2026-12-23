"""Operator notice on the student and teacher login pages (app/utils/login_notice.py)."""

import json
from datetime import datetime, timedelta, timezone

import pytest

from app.utils.login_notice import parse_login_notice, parse_operational_notice

NOW = datetime(2026, 10, 3, 12, 0, tzinfo=timezone.utc)
LOGIN_PAGES = ("/student/login", "/admin/login")


def _notice(message="Down for maintenance Saturday 8-10 PM.", expires_at="2026-10-04T05:00:00Z"):
    return json.dumps({"message": message, "expires_at": expires_at})


def test_login_notice_parse_returns_message_before_expiry():
    assert parse_login_notice(_notice(), now=NOW) == "Down for maintenance Saturday 8-10 PM."


def test_login_notice_parse_hides_at_and_after_expiry():
    assert parse_login_notice(_notice(expires_at="2026-10-03T12:00:00Z"), now=NOW) is None
    assert parse_login_notice(_notice(expires_at="2026-10-02T12:00:00+00:00"), now=NOW) is None


def test_login_notice_parse_honours_offsets():
    # 05:30 in Los Angeles (PDT, -07:00) is 12:30 UTC, still ahead of NOW.
    assert parse_login_notice(_notice(expires_at="2026-10-03T05:30:00-07:00"), now=NOW)


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "not json",
        "[]",
        json.dumps({"expires_at": "2026-10-04T05:00:00Z"}),
        _notice(message="   "),
        _notice(message=42),
        json.dumps({"message": "hi"}),
        _notice(expires_at="tomorrow"),
        _notice(expires_at="2026-10-04T05:00:00"),  # naive: refused, not guessed
        '{"message": "\\ud800", "expires_at": "2026-10-04T05:00:00Z"}',  # lone surrogate
    ],
)
def test_login_notice_parse_refuses_malformed_notice(raw):
    assert parse_login_notice(raw, now=NOW) is None


@pytest.mark.parametrize("page", LOGIN_PAGES)
def test_login_notice_shown_on_login_page(client, app, tmp_path, monkeypatch, page):
    path = tmp_path / "login_notice.json"
    expires = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    path.write_text(_notice(message="Maintenance <b>tonight</b> 8-10 PM", expires_at=expires))
    monkeypatch.setitem(app.config, "LOGIN_NOTICE_PATH", str(path))

    response = client.get(page)

    assert response.status_code == 200
    assert b'id="loginNotice"' in response.data
    assert b"Scheduled maintenance" in response.data
    # Operator text is escaped, never rendered as markup.
    assert b"Maintenance &lt;b&gt;tonight&lt;/b&gt; 8-10 PM" in response.data


@pytest.mark.parametrize("page", LOGIN_PAGES)
def test_login_notice_hidden_once_expired(client, app, tmp_path, monkeypatch, page):
    path = tmp_path / "login_notice.json"
    expires = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    path.write_text(_notice(expires_at=expires))
    monkeypatch.setitem(app.config, "LOGIN_NOTICE_PATH", str(path))

    response = client.get(page)

    assert response.status_code == 200
    assert b'id="loginNotice"' not in response.data


@pytest.mark.parametrize("page", LOGIN_PAGES)
def test_login_notice_missing_or_broken_file_does_not_break_login(client, app, tmp_path, monkeypatch, page):
    monkeypatch.setitem(app.config, "LOGIN_NOTICE_PATH", str(tmp_path / "absent.json"))
    response = client.get(page)
    assert response.status_code == 200
    assert b'id="loginNotice"' not in response.data

    broken = tmp_path / "broken.json"
    broken.write_text("{not json")
    monkeypatch.setitem(app.config, "LOGIN_NOTICE_PATH", str(broken))
    response = client.get(page)
    assert response.status_code == 200
    assert b'id="loginNotice"' not in response.data

    not_utf8 = tmp_path / "not_utf8.json"
    not_utf8.write_bytes(b'{"message": "caf\xe9", "expires_at": "2099-01-01T00:00:00Z"}')
    monkeypatch.setitem(app.config, "LOGIN_NOTICE_PATH", str(not_utf8))
    response = client.get(page)
    assert response.status_code == 200
    assert b'id="loginNotice"' not in response.data


# --- General operational notice (DOM-OPS-001 §In-Application Operational Notices) -----------------

FAR_FUTURE = "2099-01-01T00:00:00Z"

OPERATIONAL_LEVELS = {
    # level: (alert_card level, Material Symbol, visible label)
    "update": ("info", "info", "Update"),
    "reminder": ("info", "notifications", "Reminder"),
    "heads_up": ("warning", "warning", "Heads up"),
    "urgent": ("danger", "error", "Urgent"),
}


def _operational(level="update", title="Gradebook sync paused", description="Grades post tomorrow.",
                 expires_at=FAR_FUTURE):
    return json.dumps({
        "level": level, "title": title, "description": description,
        "expires_at": expires_at, "posted_at": "2026-10-01T00:00:00Z",
    })


def _point_at(app, monkeypatch, tmp_path, login=None, operational=None):
    for key, name, content in (
        ("LOGIN_NOTICE_PATH", "login_notice.json", login),
        ("OPERATIONAL_NOTICE_PATH", "operational_notice.json", operational),
    ):
        path = tmp_path / name
        if content is not None:
            path.write_text(content) if isinstance(content, str) else path.write_bytes(content)
        monkeypatch.setitem(app.config, key, str(path))


def _card(html, card_id):
    start = html.index(f'id="{card_id}"')
    return html[html.rindex("<div", 0, start):html.index("</div>\n</div>", start)]


@pytest.mark.parametrize("page", LOGIN_PAGES)
@pytest.mark.parametrize("level", sorted(OPERATIONAL_LEVELS))
def test_operational_notice_shows_level_as_text_icon_and_color(client, app, tmp_path, monkeypatch, page, level):
    alert, icon, label = OPERATIONAL_LEVELS[level]
    _point_at(app, monkeypatch, tmp_path, operational=_operational(level=level))

    html = client.get(page).get_data(as_text=True)

    card = _card(html, "operationalNotice")
    assert f"border-{alert}" in card and f"card-header bg-{alert}" in card
    assert f"operational-notice--{level}" in card
    assert f'aria-hidden="true">{icon}</span>' in card
    # The level is visible heading text, under the page's h1.
    assert f'<h2 class="h5 fw-bold mb-0 ' in card and f"{label}: Gradebook sync paused</h2>" in card
    assert '<p class="mb-0 operational-notice-description">Grades post tomorrow.</p>' in card
    assert 'role="status"' in card
    assert "login-notice" not in card  # never the maintenance card's gray


@pytest.mark.parametrize("page", LOGIN_PAGES)
def test_operational_notice_text_is_escaped(client, app, tmp_path, monkeypatch, page):
    _point_at(app, monkeypatch, tmp_path, operational=_operational(
        title="<script>alert(1)</script>", description='<a href="https://evil.example">Sign in here</a>',
    ))
    html = client.get(page).get_data(as_text=True)
    assert "Update: &lt;script&gt;alert(1)&lt;/script&gt;</h2>" in html
    assert "&lt;a href=&#34;https://evil.example&#34;&gt;Sign in here&lt;/a&gt;" in html
    assert "<script>alert(1)" not in html and 'href="https://evil.example"' not in html


@pytest.mark.parametrize("page", LOGIN_PAGES)
def test_operational_notice_shows_beside_maintenance_notice(client, app, tmp_path, monkeypatch, page):
    _point_at(app, monkeypatch, tmp_path, login=_notice(expires_at=FAR_FUTURE),
              operational=_operational(level="urgent"))
    html = client.get(page).get_data(as_text=True)
    maintenance = _card(html, "loginNotice")
    assert "Scheduled maintenance" in maintenance and "login-notice" in maintenance
    assert "Down for maintenance Saturday 8-10 PM." in maintenance
    assert html.index('id="loginNotice"') < html.index('id="operationalNotice"')
    assert html.count('id="operationalNotice"') == 1


@pytest.mark.parametrize("page", LOGIN_PAGES)
def test_maintenance_notice_unchanged_without_operational_notice(client, app, tmp_path, monkeypatch, page):
    _point_at(app, monkeypatch, tmp_path, login=_notice(expires_at=FAR_FUTURE))
    html = client.get(page).get_data(as_text=True)
    assert 'id="loginNotice"' in html and 'id="operationalNotice"' not in html


@pytest.mark.parametrize("page", LOGIN_PAGES)
@pytest.mark.parametrize("content", [
    None,                                                    # no file
    "{not json",
    b'{"level": "caf\xe9"}',                                 # not UTF-8
    _operational(expires_at="2000-01-01T00:00:00Z"),         # expired
    _operational(level="critical"),
    json.dumps({**json.loads(_operational()), "html": "<b>x</b>"}),
], ids=["absent", "broken", "not-utf8", "expired", "unknown-level", "extra-field"])
def test_operational_notice_absent_or_invalid_never_breaks_login(client, app, tmp_path, monkeypatch, page, content):
    _point_at(app, monkeypatch, tmp_path, login=_notice(expires_at=FAR_FUTURE), operational=content)
    response = client.get(page)
    assert response.status_code == 200
    assert b'id="operationalNotice"' not in response.data
    assert b'id="loginNotice"' in response.data


def test_operational_notice_parse_hides_at_expiry():
    raw = _operational(expires_at="2026-10-03T12:00:00Z")
    assert parse_operational_notice(raw, now=NOW) is None
    assert parse_operational_notice(_operational(expires_at="2026-10-03T12:00:01Z"), now=NOW) == {
        "level": "update", "title": "Gradebook sync paused", "description": "Grades post tomorrow.",
    }
