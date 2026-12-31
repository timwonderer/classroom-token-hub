"""A teacher notice stays readable beside the Getting Started button, at narrow and wide widths."""

from __future__ import annotations

import pytest

from tests.helpers.browser import launch_chromium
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


@pytest.mark.skipif(sync_playwright is None, reason="Playwright Python package is unavailable")
@pytest.mark.parametrize("width", [320, 600, 1280])
def test_teacher_notice_is_not_covered_and_stays_announced(client, app, width):
    initialize_as_teacher("chemistry_p1", client, app)
    with client.session_transaction() as sess:
        sess["_flashes"] = [("error", MESSAGE)]
    html = client.get("/admin/students").get_data(as_text=True)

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
