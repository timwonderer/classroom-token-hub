"""Browser tests run Chromium sandboxed and without the developer's credentials in its environment.

Playwright adds `--no-sandbox` unless asked not to, and passes the whole process environment to the
browser. Every launch goes through `tests/helpers/browser.py`; this file holds that, proves the
guard against near misses (SOP-TEST-003 §IX.A), and, where Chromium is installed, checks the
processes that actually start.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.guards.browser_launch import docs_launch_problems, scan, unsafe_launches
from tests.helpers.browser import browser_env, launch_chromium

ROOT = Path(__file__).resolve().parent.parent

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover - environment without Playwright
    sync_playwright = None


def test_every_test_browser_goes_through_the_sandboxed_launcher():
    # Also covers docs-generator-proof/browser_check.py; Architecture rules runs the same scan on every PR.
    assert scan(ROOT) == {}


@pytest.mark.parametrize("source", [
    "browser = playwright.chromium.launch(headless=True)",
    "browser = p.chromium.launch()",
    "ctx = playwright.chromium.launch_persistent_context(tmp)",
    "browser = playwright.firefox.launch(headless=True)",
    "browser = playwright.chromium.connect_over_cdp(url)",
    "browser = playwright.chromium .launch(headless=True, chromium_sandbox=True)",
    "browser_type = playwright.chromium",
    "browser_type = getattr(playwright, 'x') or playwright. webkit",
])
def test_guard_reports_a_direct_launch(source):
    assert unsafe_launches("tests/test_example.py", f"import x\n{source}\n") == [2]


def test_guard_reports_a_launch_through_an_alias():
    source = "browser_type = playwright.chromium\nbrowser = browser_type.launch(headless=True)\n"
    assert unsafe_launches("tests/test_example.py", source) == [1]


def test_guard_allows_the_launcher_itself():
    assert unsafe_launches("tests/helpers/browser.py", "playwright.chromium.launch(headless=True)") == []


_DOCS_SAFE = (
    "        env = {name: os.environ[name] for name in ('PATH', 'HOME') if name in os.environ}\n"
    "        browser = playwright.chromium.launch(chromium_sandbox=True, env=env)\n"
)


def test_docs_guard_accepts_the_sandboxed_launch():
    assert docs_launch_problems(_DOCS_SAFE) == []


@pytest.mark.parametrize("old, new", [
    ("{name: os.environ[name] for name in ('PATH', 'HOME') if name in os.environ}", "os.environ"),
    ("{name: os.environ[name] for name in ('PATH', 'HOME') if name in os.environ}", "dict(os.environ)"),
    ("chromium_sandbox=True, ", ""),
    ("chromium_sandbox=True", "chromium_sandbox=False"),
    (", env=env", ""),
])
def test_docs_guard_reports_a_near_miss(old, new):
    assert docs_launch_problems(_DOCS_SAFE.replace(old, new))


def test_docs_guard_reports_a_second_launch():
    assert docs_launch_problems(_DOCS_SAFE + "        other = playwright.chromium.launch()\n")


def test_browser_env_passes_locale_and_paths_but_no_credentials():
    environ = {"PATH": "/usr/bin", "HOME": "/home/x", "LANG": "en_US.UTF-8", "TZ": "UTC",
               "SSH_AUTH_SOCK": "/tmp/agent", "GH_TOKEN": "t", "AWS_SECRET_ACCESS_KEY": "s",
               "DATABASE_URL": "postgresql://u:p@h/db", "ENCRYPTION_KEY": "k"}
    assert browser_env(environ) == {"PATH": "/usr/bin", "HOME": "/home/x", "LANG": "en_US.UTF-8", "TZ": "UTC"}


def _chromium_processes(browsers_root):
    if sys.platform.startswith("linux"):
        found = []
        for pid in filter(str.isdigit, os.listdir("/proc")):
            try:
                cmd = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace")
                env = Path(f"/proc/{pid}/environ").read_bytes().decode(errors="replace")
            except OSError:
                continue
            if cmd.startswith(browsers_root):
                found.append((cmd, env))
        return found
    out = subprocess.run(["ps", "-axEww", "-o", "command="], capture_output=True, text=True).stdout
    # `ps -E` appends the environment, so match on the executable, which starts the line.
    return [(line, line) for line in (l.lstrip() for l in out.splitlines()) if line.startswith(browsers_root)]


@pytest.mark.skipif(sync_playwright is None, reason="Playwright Python package is unavailable")
def test_launched_chromium_is_sandboxed_and_cannot_see_planted_secrets(monkeypatch):
    monkeypatch.setenv("CTH_BROWSER_ENV_PROBE", "must-not-reach-the-browser")
    with sync_playwright() as playwright:
        try:
            browser = launch_chromium(playwright)
        except Exception as exc:  # noqa: BLE001 - a missing browser binary is a skip, not a failure
            if "Executable doesn't exist" in str(exc):
                pytest.skip("Chromium is not installed for this Playwright version")
            raise
        try:
            browser.new_page().set_content("<p>sandbox</p>")
            # The browsers folder holds both the full and the headless build; headless runs use the latter.
            exe = Path(playwright.chromium.executable_path)
            root = str(next(p.parent for p in exe.parents if p.name.startswith("chromium")))
            processes = _chromium_processes(root)
        finally:
            browser.close()
    assert processes, "no Chromium process found to inspect"
    assert not [cmd for cmd, _ in processes if "--no-sandbox" in cmd]
    assert not [env for _, env in processes if "CTH_BROWSER_ENV_PROBE" in env]
