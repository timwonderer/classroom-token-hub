"""The live CWI warning obeys the "Bypass CWI Warnings" checkbox, in a real browser.

The rent page passed the checkbox to ``static/js/economy-balance.js``, which never
read it, so the warning the page promised to suppress still appeared. The rent and
Store forms share this script and the checkbox id. Playwright and Chromium are
environment-dependent, so their absence skips rather than fails.
"""

from pathlib import Path

import pytest

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover - environment-dependent dependency
    sync_playwright = None

from tests.helpers.browser import launch_chromium

pytestmark = pytest.mark.skipif(sync_playwright is None, reason="Playwright Python package is unavailable")

SCRIPT = (Path(__file__).resolve().parent.parent / "static" / "js" / "economy-balance.js").read_text(encoding="utf-8")


@pytest.fixture
def page():
    with sync_playwright() as playwright:
        try:
            browser = launch_chromium(playwright)
        except Exception as exc:  # pragma: no cover - browser installation varies
            pytest.skip(f"Chromium is unavailable: {exc}")
        with browser:
            page = browser.new_page()
            page.set_content(
                '<input id="price" data-economy-validate="store_item">'
                '<input type="checkbox" id="bypass_cwi_warnings"><div id="economy-warnings"></div>'
                "<script>window.fetch = async (url, options) => ({ json: async () => {"
                "  const high = JSON.parse(options.body).value > 100;"
                "  return { status: high ? 'warning' : 'success', recommendations: {}, warnings: ["
                "    { level: high ? 'warning' : 'success', message: high ? 'Too high' : 'In range' }] }; } });"
                # The script sends through AppCore.csrfFetch; here that is whatever fetch the test set.
                "window.AppCore = { csrfFetch: (...args) => window.fetch(...args) };"
                f"</script><script>{SCRIPT}</script><script>new EconomyBalanceChecker({{debounceDelay: 0}});</script>"
            )
            yield page


def test_the_opt_out_hides_and_restores_the_live_warning(page):
    warnings = page.locator("#economy-warnings")
    page.fill("#price", "500")
    warnings.get_by_text("Too high").wait_for()

    page.check("#bypass_cwi_warnings")
    warnings.get_by_text("Too high").wait_for(state="detached")
    assert "is-warning" not in (page.get_attribute("#price", "class") or "")

    page.uncheck("#bypass_cwi_warnings")
    warnings.get_by_text("Too high").wait_for()


def test_the_opt_out_keeps_in_range_feedback(page):
    page.check("#bypass_cwi_warnings")
    page.fill("#price", "50")
    page.locator("#economy-warnings").get_by_text("In range").wait_for()


def test_the_opt_out_hides_the_warning_when_the_next_request_fails(page):
    warnings = page.locator("#economy-warnings")
    page.fill("#price", "500")
    warnings.get_by_text("Too high").wait_for()
    page.evaluate("() => { window.fetch = async () => { throw new Error('offline'); }; }")

    page.check("#bypass_cwi_warnings")
    warnings.get_by_text("Too high").wait_for(state="detached", timeout=3000)
    assert "is-warning" not in (page.get_attribute("#price", "class") or "")

    # The value could not be checked again, so the earlier verdict is not shown as current.
    page.uncheck("#bypass_cwi_warnings")
    warnings.get_by_text("This value was not checked").wait_for(timeout=3000)
    assert warnings.get_by_text("Too high").count() == 0
