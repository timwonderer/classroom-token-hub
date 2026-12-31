"""Teacher notices stay readable, and only success notices close themselves."""

from __future__ import annotations

import re
from contextlib import contextmanager

import pytest

from tests.helpers.browser import launch_chromium
from tests.helpers.class_domain import enable_class_feature
from tests.helpers.classroom_initializer import initialize_as_teacher

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover
    sync_playwright = None

MESSAGE = (
    "This page is for a different class than the one now active. Switch back to the class "
    "the page was opened for, then reload. Nothing was changed."
)
ORIGIN = "http://cth.test"

# Every corner and the middle of the toast text is hit by the toast itself, on screen.
UNCOVERED = """() => {
    const body = document.querySelector('#flashToastContainer .toast-body');
    const r = body.getBoundingClientRect();
    const points = [[r.left + 2, r.top + 2], [r.right - 2, r.top + 2], [r.left + 2, r.bottom - 2],
                    [r.right - 2, r.bottom - 2], [r.left + r.width / 2, r.top + r.height / 2]];
    return points.every(([x, y]) => body.contains(document.elementFromPoint(x, y)));
}"""


@contextmanager
def _page(client, html, width=1280):
    """``html`` loaded in Chromium, with static files served by the app."""
    def serve(route):
        path = route.request.url.removeprefix(ORIGIN).split("?")[0]
        if path == "/page":
            route.fulfill(status=200, content_type="text/html", body=html)
        elif path.startswith("/static/"):
            response = client.get(path)
            route.fulfill(status=response.status_code, content_type=response.content_type, body=response.data)
        else:
            route.abort()

    with sync_playwright() as playwright:
        try:
            chromium = launch_chromium(playwright)
        except Exception as exc:  # pragma: no cover - browser installation varies
            pytest.skip(f"Chromium is unavailable: {exc}")
        with chromium:
            page = chromium.new_page(viewport={"width": width, "height": 640})
            page.route("**/*", serve)
            page.goto(f"{ORIGIN}/page")
            yield page


@pytest.mark.skipif(sync_playwright is None, reason="Playwright Python package is unavailable")
@pytest.mark.parametrize("width", [320, 600, 1280])
def test_teacher_notice_is_not_covered_and_stays_announced(client, app, width):
    initialize_as_teacher("chemistry_p1", client, app)
    with client.session_transaction() as sess:
        sess["_flashes"] = [("error", MESSAGE)]
    html = client.get("/admin/students").get_data(as_text=True)

    with _page(client, html, width) as page:
            toast = page.locator("#flashToastContainer .toast.show:not(.showing)")
            toast.wait_for()
            toast.hover()  # holds the toast open while it is measured
            page.evaluate("() => document.getElementById('gettingStartedWidget').hidden = false")
            assert toast.get_attribute("role") == "alert"
            assert toast.get_attribute("aria-live") == "assertive"
            assert page.locator("#gsBubble").is_visible()
            assert page.evaluate(UNCOVERED)
            box = toast.bounding_box()
            assert box["x"] >= 0 and box["x"] + box["width"] <= width
            assert abs(box["x"] + box["width"] / 2 - width / 2) < 2


# Server flashes, the shared AJAX toast, and the two page-local toast helpers.
PATHS = {
    "flash": ("/admin/students", None),
    "app_core": ("/admin/students", "() => { AppCore.toast('ok-note', 'success'); "
                 "AppCore.toast('bad-note', 'error'); AppCore.toast('warn-note', 'warning'); }"),
    "store": ("/admin/store", "() => { showToast('ok-note', 'success'); "
              "showToast('bad-note', 'danger'); showToast('warn-note', 'warning'); }"),
    "student_detail": (None, "() => { showToast('ok-note'); showToast('bad-note', true); }"),
}


@pytest.mark.skipif(sync_playwright is None, reason="Playwright Python package is unavailable")
@pytest.mark.parametrize("path", PATHS)
def test_only_success_notices_close_themselves(client, app, path):
    classroom = initialize_as_teacher("chemistry_p1", client, app)
    url, script = PATHS[path]
    if url is None:  # the roster issues the signed link Student Detail requires
        public_id = classroom.students[0].seat.public_id
        roster = client.get("/admin/students").get_data(as_text=True)
        url = re.search(rf'href="(/admin/students/{re.escape(public_id)}\?nav=[^"]+)"', roster).group(1)
    enable_class_feature(class_id=classroom.class_id, feature="store")
    if script is None:
        with client.session_transaction() as sess:
            sess["_flashes"] = [("success", "ok-note"), ("error", "bad-note"), ("warning", "warn-note")]
    response = client.get(url)
    assert response.status_code == 200

    with _page(client, response.get_data(as_text=True)) as page:
        page.wait_for_load_state("load")
        if script:
            page.evaluate(script)
        toasts = page.locator(".toast")
        success = toasts.filter(has_text="ok-note")
        success.wait_for()
        success.wait_for(state="hidden", timeout=8000)  # longer than the longest delay, 5s
        refusals = [n for n in ("bad-note", "warn-note") if toasts.filter(has_text=n).count()]
        assert "bad-note" in refusals
        for note in refusals:
            toast = toasts.filter(has_text=note)
            assert toast.is_visible()
            close = toast.get_by_role("button", name="Close")
            if note == "warn-note":  # a white cross cannot be seen on yellow
                assert "btn-close-white" not in close.get_attribute("class")
            close.focus()
            page.keyboard.press("Enter")
            toast.wait_for(state="hidden")
