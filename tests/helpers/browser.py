"""The one way tests launch Chromium: sandboxed, with a minimal environment.

Playwright adds `--no-sandbox` unless `chromium_sandbox=True`, and by default hands the browser the
whole process environment: on a developer's computer that includes the SSH agent socket, `gh`
login and anything `.env` loaded. Pages under test pull scripts from third-party CDNs, so a
renderer exploit must meet the sandbox and find no credentials in its environment.
`tests/test_browser_launch_guard.py` holds every launch to this function.
"""

from __future__ import annotations

import os

# Locale, time zone, temp space and the display plumbing Chromium needs; never credentials.
_PASSED_THROUGH = ("PATH", "HOME", "TMPDIR", "TMP", "TEMP", "LANG", "LC_ALL", "TZ",
                   "DISPLAY", "XDG_RUNTIME_DIR", "FONTCONFIG_PATH", "FONTCONFIG_FILE")


def browser_env(environ=os.environ) -> dict[str, str]:
    return {name: environ[name] for name in _PASSED_THROUGH if name in environ}


def launch_chromium(playwright, **options):
    return playwright.chromium.launch(headless=True, chromium_sandbox=True, env=browser_env(), **options)
