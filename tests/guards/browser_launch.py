"""Detection of browser launches that bypass the sandboxed launcher.

`tests/helpers/browser.py` is the one place tests start a browser: sandboxed and with a minimal
environment. Anywhere else in test code, any use of a browser type (`.chromium`, `.firefox`,
`.webkit`) is reported: a direct `.launch(...)`, and equally `browser_type = playwright.chromium`
followed by `browser_type.launch()`, would start one with Playwright's defaults, `--no-sandbox` and
the whole process environment.

`docs-generator-proof/browser_check.py` runs outside the test tree and launches its own browser;
`docs_launch_problems` holds it to the same two properties.

Factored out of the tests so they can be fed synthetic violations (SOP-TEST-003 §IX.A). Run as
`python3 tests/guards/browser_launch.py` it scans the repository with only the standard library.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

LAUNCHER = "tests/helpers/browser.py"
# The launcher, and the guard's own test, which reads the browser's executable path to inspect it.
EXEMPT = (LAUNCHER, "tests/test_browser_launch_guard.py")
_BROWSER_TYPE = re.compile(r"\.\s*(chromium|firefox|webkit)\b")

# The docs checker's env must be built from an explicit tuple of names, never from os.environ whole.
_DOCS_ENV = re.compile(
    r"^\s*env\s*=\s*\{\s*name\s*:\s*os\.environ\[name\]\s+for\s+name\s+in\s+\([^)]*\)"
    r"\s+if\s+name\s+in\s+os\.environ\s*\}\s*$", re.M)
_DOCS_LAUNCH = re.compile(r"\.chromium\.launch\(([^)]*)\)")


def unsafe_launches(path: str, text: str) -> list[int]:
    """Line numbers in `path` that use a browser type outside the launcher."""
    if path in EXEMPT or path.startswith("tests/guards/"):
        return []
    return [text.count("\n", 0, m.start()) + 1 for m in _BROWSER_TYPE.finditer(text)]


def docs_launch_problems(text: str) -> list[str]:
    """What keeps the docs checker's launch from being sandboxed with a minimal environment."""
    launches = _DOCS_LAUNCH.findall(text)
    if len(launches) != 1:
        return [f"expected one chromium.launch(...), found {len(launches)}"]
    args = {a.strip() for a in launches[0].split(",")}
    problems = []
    if "chromium_sandbox=True" not in args:
        problems.append("launch without chromium_sandbox=True")
    if "env=env" not in args:
        problems.append("launch without env=env")
    if not _DOCS_ENV.search(text):
        problems.append("env is not built from an explicit tuple of names")
    return problems


def scan(root: Path) -> dict[str, list]:
    found = {}
    for path in sorted((root / "tests").rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        if lines := unsafe_launches(rel, path.read_text(encoding="utf-8")):
            found[rel] = lines
    docs = "docs-generator-proof/browser_check.py"
    if problems := docs_launch_problems((root / docs).read_text(encoding="utf-8")):
        found[docs] = problems
    return found


if __name__ == "__main__":
    offenders = scan(Path(__file__).resolve().parents[2])
    for rel, where in offenders.items():
        print(f"{rel}: {where}")
    sys.exit(1 if offenders else 0)
